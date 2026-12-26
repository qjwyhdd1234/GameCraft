"""Phase 3 U0/U1/U2 runtime gate tests: G04, G08-G10, G14-G15, G20-G24, and mesh tool wiring."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from gas.agent.creator_workbench_tools import AssetWorkbenchManager, workbench_service
from gas.agent.runtime import authz, contracts, scene, tools as rtools
from gas.agent.runtime.g0_contracts import normalize_engine_kind, resolve_engine_feature_flags
from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB


class TestU0U1RuntimeGates(unittest.TestCase):
    def test_g04_scene_resolve_draft_rejects_unowned_draft(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            store = workbench_service(AssetWorkbenchManager, data)
            unowned = store.create_asset_draft(
                project_id=None,
                name="LegacyUnowned",
                dimensions=[2, 2, 2],
                parts=[{"name": "P0", "shape": "block", "color": "#334455", "pos": [0, 1, 0], "size": [1, 1, 1]}],
            )
            own = store.create_asset_draft(
                project_id="proj_a",
                name="OwnA",
                dimensions=[2, 2, 2],
                parts=[{"name": "P0", "shape": "block", "color": "#334455", "pos": [0, 1, 0], "size": [1, 1, 1]}],
            )
            ctx = {"projectId": "proj_a", "dataDir": data}
            with self.assertRaisesRegex(ValueError, "UNOWNED_DRAFT"):
                scene._resolve_draft_placement(ctx, {"draftId": unowned["draftId"], "versionId": unowned["versionId"]})

            resolved_draft, _, _ = scene._resolve_draft_placement(ctx, {"draftId": own["draftId"], "versionId": own["versionId"]})
            self.assertEqual(resolved_draft["draftId"], own["draftId"])

    def test_g08_g09_four_platforms_expose_local_editors_without_cross_engine_leaks(self) -> None:
        self.assertEqual(rtools.READS, authz.READS)
        for ek in ("roblox", "web", "mini_wx", "mini_tt"):
            ctx = {
                "projectId": f"p_{ek}",
                "engineKind": ek,
                "mode": "agent",
                "allowStudio": True,
                "studioId": "stu_1",
                "studioMode": "Edit",
                "memoryEnabled": True,
            }
            reg = set(rtools.registry(ctx).keys())
            pub = {t["name"] for t in rtools.runtime_capabilities_snapshot(ctx)["tools"] if t["available"]}
            self.assertEqual(reg, pub)
            for local_tool in ("model.create", "model.patch", "model.list", "model.inspect", "model.reopen", "stage.read", "stage.edit"):
                self.assertIn(local_tool, reg, f"{ek} missing {local_tool}")
            if ek == "roblox":
                self.assertFalse(any(t.startswith(("web.", "mini.")) for t in reg))
            else:
                self.assertFalse(any(t.startswith(("scene.", "script.", "playtest.", "vfx.", "entity.")) for t in reg))

    def test_g10_explicit_unknown_engine_never_falls_back_to_roblox(self) -> None:
        self.assertEqual(normalize_engine_kind(""), "roblox")
        self.assertEqual(normalize_engine_kind(None), "roblox")
        self.assertEqual(normalize_engine_kind("unregistered_test_only"), "unsupported")
        flags = resolve_engine_feature_flags("unregistered_test_only", {"webEnabled": True, "miniEnabled": True})
        self.assertFalse(flags["webEnabled"])
        self.assertFalse(flags["miniEnabled"])
        self.assertFalse(flags["miniExportEnabled"])

        ctx = {
            "projectId": "sim",
            "engineKind": "unregistered_test_only",
            "mode": "agent",
            "studioId": "fixture",
            "allowStudio": True,
            "studioMode": "Edit",
        }
        reg = set(rtools.registry(ctx).keys())
        self.assertFalse(any(n.startswith(("scene.", "script.", "playtest.", "vfx.", "entity.", "web.", "mini.")) for n in reg))
        self.assertFalse(authz.authorize_operation(ctx, "scene.patch", {})["allowed"])
        self.assertEqual(authz.authorize_operation(ctx, "scene.patch", {})["code"], "engine_mismatch")

    def test_g14_g15_http_capabilities_sync_single_play_instance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            data_dir = base / "data"
            proj_dir = base / "rbx"
            data_dir.mkdir()
            proj_dir.mkdir()
            cfg = ConfigStore(data_dir / "config.json")
            pid = cfg.add_project(str(proj_dir), "RbxPlay", "roblox")["activeProjectId"]
            db = StudioDB(data_dir / "studio.db")
            app = create_app(config_store=cfg, db=db)
            client = TestClient(app)

            play_binding = {
                "studioBound": False,
                "studioId": "",
                "studioCount": 1,
                "liveCount": 1,
                "liveStudio": {"id": "pqa", "mode": "Play", "name": "qa.rbxlx"},
                "reason": "studio_not_in_edit_mode",
            }
            with (
                patch("gas.agent.runtime.scene.resolve_studio_binding", return_value=play_binding),
                patch.object(app.state, "bridge", create=True),
                patch("gas.engines.studio_bridge.StudioBridge.get_studio_state", new=AsyncMock(return_value={"mode": "Play", "isEditMode": False, "isPlaying": True})),
            ):
                resp = client.get("/api/agent/runtime/capabilities", params={"project_id": pid, "allow_studio": "true"})
                self.assertEqual(resp.status_code, 200)
                avail = {t["name"] for t in resp.json()["tools"] if t["available"]}
                self.assertIn("playtest.control", avail)
                self.assertIn("playtest.output", avail)
                self.assertNotIn("scene.patch", avail)
                self.assertNotIn("script.sync", avail)
                self.assertNotIn("scene.place_model", avail)

    def test_g20_g21_g22_http_web_default_project_and_engine_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            data_dir = base / "data"
            rbx_dir = base / "rbx"
            web_dir = base / "web"
            for d in (data_dir, rbx_dir, web_dir):
                d.mkdir()
            (rbx_dir / "index.html").write_text("<html><body>not web</body></html>", encoding="utf-8")
            (web_dir / "index.html").write_text("<html><body>web</body></html>", encoding="utf-8")
            cfg = ConfigStore(data_dir / "config.json")
            pid_rbx = cfg.add_project(str(rbx_dir), "Rbx", "roblox")["activeProjectId"]
            client = TestClient(create_app(config_store=cfg, db=StudioDB(data_dir / "studio.db")))

            before = {str(p.relative_to(rbx_dir)) for p in rbx_dir.rglob("*")}
            bad = client.post("/api/web/build", json={"projectId": pid_rbx})
            after = {str(p.relative_to(rbx_dir)) for p in rbx_dir.rglob("*")}
            self.assertEqual(bad.status_code, 403)
            self.assertEqual(before, after)

            pid_web = cfg.add_project(str(web_dir), "Web", "web")["activeProjectId"]
            st_imp = client.get("/api/web/state")
            st_exp = client.get("/api/web/state", params={"projectId": pid_web})
            self.assertEqual(st_imp.status_code, 200)
            self.assertEqual(st_exp.status_code, 200)
            self.assertEqual(st_imp.json()["projectId"], pid_web)
            self.assertEqual(st_exp.json()["projectId"], pid_web)

            good = client.post("/api/web/build", json={"projectId": pid_web})
            self.assertEqual(good.status_code, 200)
            self.assertTrue(good.json()["ok"])
            self.assertEqual(good.json()["build"]["projectId"], pid_web)

    def test_mesh_effects_and_readonly_parity(self) -> None:
        expected = {
            "mesh.capabilities": "read",
            "mesh.inspect_glb": "read",
            "mesh.generate": "create",
            "material.inspect": "read",
            "material.patch": "modify",
        }
        for name, eff in expected.items():
            self.assertEqual(authz.operation_effect(name), eff)
            self.assertEqual(contracts.infer_operation_effect(name), eff)
            if eff == "read":
                self.assertIn(name, rtools.READS)
                self.assertIn(name, authz.READS)
            else:
                self.assertNotIn(name, rtools.READS)
                self.assertNotIn(name, authz.READS)


if __name__ == "__main__":
    unittest.main()
