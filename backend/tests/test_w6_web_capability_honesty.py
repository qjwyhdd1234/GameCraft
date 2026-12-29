"""G4-W6 regression: Web capability manifest must reflect live non-blocking preview & revision-matched verification honestly."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from gas.agent.runtime.tools import runtime_capabilities_snapshot
from gas.agent.runtime.web import get_preview_manager
from gas.app import create_app
from gas.engines.adapters.capability_manifest import build_engine_capability_manifest
from gas.engines.web.builder import build_web_project, _compute_source_revision


class TestG4W6WebCapabilityHonesty(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.proj_dir = self.root / "web_w6"
        self.proj_dir.mkdir()
        (self.proj_dir / "index.html").write_text(
            "<!doctype html><html><body><div id='x'>0</div></body></html>",
            encoding="utf-8",
        )
        self.pid = f"proj_w6_{id(self)}"
        self.mgr = get_preview_manager()

    def tearDown(self) -> None:
        try:
            self.mgr.stop(project_id=self.pid)
        except Exception:
            pass
        self._tmp.cleanup()

    def test_01_starting_preview_server_alone_does_not_claim_browser_loaded(self) -> None:
        m = build_engine_capability_manifest(
            "web",
            project_root=self.proj_dir,
            web_preview_running=True,
        )
        self.assertEqual(m["verificationLevel"], "none")
        self.assertEqual(m["capabilities"]["interactionVerify"], "partial")
        self.assertFalse(m["liveEngineVerified"])

    def test_02_verified_level_tracks_current_source_revision_and_invalidates_on_edit(self) -> None:
        built = build_web_project(self.proj_dir, project_id=self.pid)
        self.assertTrue(built["ok"], built)
        rev1 = str(built["sourceRevision"])
        art_id = str(built["artifactId"])
        art_dig = str(built["artifactDigest"])

        self.mgr.record_build(project_id=self.pid, build_result=built, build_seq=1)
        self.mgr.start(
            project_id=self.pid,
            serve_dir=Path(built["snapshotDir"]),
            artifact_id=art_id,
            source_revision=rev1,
            artifact_digest=art_dig,
            build_seq=1,
        )

        # Preview HTTP server started, NO browser client connected & NO verify receipt -> MUST NOT claim browser_loaded!
        ctx1 = {
            "mode": "agent",
            "projectId": self.pid,
            "projectRoot": str(self.proj_dir),
            "engineKind": "web",
            "webEnabled": True,
            "sourceRevision": rev1,
        }
        snap1 = runtime_capabilities_snapshot(ctx1, include_unavailable=True)
        m1 = snap1["engineManifest"]
        self.assertEqual(m1["engineId"], "web")
        self.assertTrue(m1["connected"])
        self.assertEqual(m1["mode"], "Preview")
        self.assertEqual(m1["verificationLevel"], "none")
        self.assertEqual(m1["capabilities"]["interactionVerify"], "partial")
        self.assertFalse(m1["liveEngineVerified"])

        # After real interaction_verified receipt for rev1 -> manifest honestly promotes to supported + liveEngineVerified
        self.mgr.record_verification(
            project_id=self.pid,
            source_revision=rev1,
            artifact_id=art_id,
            artifact_digest=art_dig,
            verified_level="interaction_verified",
            ok=True,
        )
        snap2 = runtime_capabilities_snapshot(ctx1, include_unavailable=True)
        m2 = snap2["engineManifest"]
        self.assertEqual(m2["verificationLevel"], "interaction_verified")
        self.assertEqual(m2["capabilities"]["interactionVerify"], "supported")
        self.assertTrue(m2["liveEngineVerified"])

        # After user edits source on disk -> rev2 != rev1 -> old verification MUST NOT transfer to new version!
        (self.proj_dir / "index.html").write_text(
            "<!doctype html><html><body><div id='x'>1</div></body></html>",
            encoding="utf-8",
        )
        rev2 = _compute_source_revision(self.proj_dir)
        self.assertNotEqual(rev2, rev1)
        ctx2 = {**ctx1, "sourceRevision": rev2}
        snap3 = runtime_capabilities_snapshot(ctx2, include_unavailable=True)
        m3 = snap3["engineManifest"]
        self.assertNotEqual(m3["verificationLevel"], "interaction_verified")
        self.assertEqual(m3["capabilities"]["interactionVerify"], "partial")
        self.assertFalse(m3["liveEngineVerified"])

    def test_03_http_runtime_capabilities_endpoint_surfaces_live_web_verification_and_invalidation(self) -> None:
        app = create_app()
        client = TestClient(app)
        add_r = client.post("/api/projects", json={"root": str(self.proj_dir), "name": "W6Http", "kind": "web"})
        self.assertEqual(add_r.status_code, 200, add_r.text)
        pid = add_r.json()["activeProjectId"]
        try:
            built = build_web_project(self.proj_dir, project_id=pid)
            rev1 = str(built["sourceRevision"])
            self.mgr.record_build(project_id=pid, build_result=built, build_seq=1)
            self.mgr.record_verification(
                project_id=pid,
                source_revision=rev1,
                artifact_id=str(built["artifactId"]),
                artifact_digest=str(built["artifactDigest"]),
                verified_level="interaction_verified",
                ok=True,
            )
            r_ok = client.get(f"/api/agent/runtime/capabilities?project_id={pid}&mode=agent")
            self.assertEqual(r_ok.status_code, 200)
            em_ok = r_ok.json()["engineManifest"]
            self.assertEqual(em_ok["verificationLevel"], "interaction_verified")
            self.assertEqual(em_ok["capabilities"]["interactionVerify"], "supported")
            self.assertTrue(em_ok["liveEngineVerified"])

            # Edit source on disk -> HTTP endpoint MUST drop stale verification immediately
            (self.proj_dir / "index.html").write_text(
                "<!doctype html><html><body><div id='x'>edited</div></body></html>",
                encoding="utf-8",
            )
            r_stale = client.get(f"/api/agent/runtime/capabilities?project_id={pid}&mode=agent")
            self.assertEqual(r_stale.status_code, 200)
            em_stale = r_stale.json()["engineManifest"]
            self.assertNotEqual(em_stale["verificationLevel"], "interaction_verified")
            self.assertEqual(em_stale["capabilities"]["interactionVerify"], "partial")
            self.assertFalse(em_stale["liveEngineVerified"])
        finally:
            self.mgr.stop(project_id=pid)


if __name__ == "__main__":
    unittest.main()
