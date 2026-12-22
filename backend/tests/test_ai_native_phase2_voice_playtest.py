"""Phase 2 Batch 2 tests: app.py auth/wiring, studio_verify_gameplay recovery guard, Voice backend-direct parity."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from gas.agent.tools import LocalToolExecutor, build_capability_manifest
from gas.app import create_app
from gas.config import ConfigStore, get_local_auth_token
from gas.db import StudioDB
from gas.engines.studio_bridge import StudioBridge
from gas.engines.voice_adapter import VoiceAdapterEngine


class _OfflineBridge(StudioBridge):
    async def list_studios(self, *args, **kwargs):
        return []


class _MockPlaytestBridge(StudioBridge):
    def __init__(self, *, stuck_in_play: bool = True, leftover_marker: str = "__GC_PLAYTEST_TMP_1") -> None:
        self.stuck_in_play = stuck_in_play
        self.leftover_marker = leftover_marker
        self.stop_calls = 0
        self.cleanup_calls = 0

    async def list_studios(self, *args, **kwargs):
        return [{"studioId": "st_1", "name": "TestPlace", "placeId": 1}]

    async def get_studio_state(self, studio_id=None):
        if self.stuck_in_play:
            return {"mode": "play", "state": "Client+Server"}
        return {"mode": "edit", "state": "Edit"}

    async def start_stop_play(self, start: bool, studio_id=None):
        if not start:
            self.stop_calls += 1
            self.stuck_in_play = False
        return {"ok": True}

    async def execute_luau(self, script: str, **kwargs):
        if "__GC_PLAYTEST_TMP_" in script:
            self.cleanup_calls += 1
            m = self.leftover_marker
            self.leftover_marker = ""
            return {"ok": True, "output": m}
        return {"ok": True, "output": ""}


class TestPhase2Batch2VoicePlaytestAndRoutes(unittest.TestCase):
    def test_app_batch2_routes_auth_and_capabilities(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "config.json")
            cfg.save(
                {
                    "activeProjectId": "p1",
                    "projects": [{"id": "p1", "name": "P1", "root": td, "kind": "roblox"}],
                    "engine": {"provider": "cli_agy"},
                    "ui": {"theme": "dark", "splitRatio": 0.34},
                }
            )
            db = StudioDB(Path(td) / "studio.db")
            app = create_app(config_store=cfg, db=db, studio_bridge=_OfflineBridge())
            client = TestClient(app, client=("127.0.0.1", 50000))
            hdr_host = {"Host": "127.0.0.1:47890"}
            hdr_auth = {"Host": "127.0.0.1:47890", "X-GameCraft-Token": get_local_auth_token()}

            # Auth guards (403 unauthenticated)
            self.assertEqual(client.post("/api/map-editor/spatial/probe", headers=hdr_host, json={}).status_code, 403)
            self.assertEqual(client.post("/api/playable/sess_x/recover", headers=hdr_host).status_code, 403)

            # Authenticated calls
            r_cap = client.get("/api/capabilities", headers=hdr_auth, params={"query": "spatial"})
            self.assertEqual(r_cap.status_code, 200)
            caps = r_cap.json()["engineCapabilities"]
            self.assertIn("spatial_probe", caps)
            self.assertIn("playtest_recovery", caps)
            self.assertEqual(caps["spatial_probe"]["status"], "requires_studio_connection")
            self.assertEqual(caps["playtest_recovery"]["status"], "supported")

            r_fb = client.post(
                "/api/map-editor/spatial/find-buildable",
                headers=hdr_auth,
                json={"center": [0, 0, 0], "searchRadius": 32},
            )
            self.assertEqual(r_fb.status_code, 200)
            self.assertFalse(r_fb.json()["slopeVerified"])

            r_probe = client.post(
                "/api/map-editor/spatial/probe",
                headers=hdr_auth,
                json={"points": [[0, 0]]},
            )
            self.assertEqual(r_probe.status_code, 200)

            r_rec = client.post("/api/playable/sess_missing/recover", headers=hdr_auth)
            self.assertEqual(r_rec.status_code, 200)

            # Manifest reflects online spatial_probe
            m_on = build_capability_manifest(engine="roblox", studio_connected=True)
            self.assertEqual(m_on["engineCapabilities"]["spatial_probe"]["status"], "supported")

    def test_studio_verify_gameplay_recovery_guard_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # Start in edit mode, simulate crash inside verify_studio_gameplay leaving Studio in play mode + temp marker
            bridge = _MockPlaytestBridge(stuck_in_play=False, leftover_marker="__GC_PLAYTEST_TMP_9")

            async def _boom(*_a, **_kw):
                bridge.stuck_in_play = True
                raise RuntimeError("simulated_playtest_timeout")

            ex = LocalToolExecutor(project_id="p1", project_root=Path(td), studio_bridge=bridge)
            with patch("gas.agent.tools.verify_studio_gameplay", side_effect=_boom):
                res = asyncio.run(ex.execute("studio_verify_gameplay", {"test_goal": "jump test", "stop_after": True}))

            self.assertFalse(res["ok"])
            self.assertEqual(res["error"], "simulated_playtest_timeout")
            rec = res["recovery"]
            self.assertEqual(rec["status"], "recovered")
            self.assertEqual(rec["preMode"], "edit")
            self.assertEqual(rec["restoredMode"], "edit")
            self.assertEqual(rec["cleanedArtifacts"], ["__GC_PLAYTEST_TMP_9"])
            self.assertTrue(rec["verified"])
            self.assertEqual(bridge.stop_calls, 1)
            self.assertEqual(bridge.cleanup_calls, 1)

    def test_voice_backend_direct_parity_without_ui_mounted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "config.json")
            cfg.save(
                {
                    "activeProjectId": "p1",
                    "projects": [{"id": "p1", "name": "P1", "root": td, "kind": "roblox"}],
                    "engine": {"provider": "cli_agy"},
                    "ui": {"theme": "dark", "splitRatio": 0.34},
                }
            )
            db = StudioDB(Path(td) / "studio.db")
            orchestrator = MagicMock()
            orchestrator.run_turn = AsyncMock(return_value={"ok": True})

            async def _broadcast(_ev: dict[str, Any]) -> None:
                return None

            va = VoiceAdapterEngine(
                db=db,
                config_store=cfg,
                studio_bridge=_OfflineBridge(),
                orchestrator=orchestrator,
                broadcast=_broadcast,
                get_active_session=lambda: "",
            )
            # No frontend control_plane workbench panel mounted
            va.control_plane = MagicMock()
            va.control_plane.ui_state = {}
            va.control_plane.dispatch_command = AsyncMock(return_value={"ok": True})

            # 1) Read-only world_state via _tool_control_ui works headlessly with zero UI panel
            r_ws = asyncio.run(
                va._tool_control_ui(
                    {"action": "backend.workbench_action", "payload": {"action": "world_state", "projectId": "p1"}}
                )
            )
            self.assertTrue(r_ws["ok"], r_ws)
            self.assertTrue(r_ws["backendDirect"])
            self.assertIn("engineFacts", r_ws["data"])

            # 2) Direct generate_parametric_prop must be unavailable even via direct dispatch
            r_prop = asyncio.run(
                va._run_backend_direct_workbench_action(
                    "generate_parametric_prop",
                    {"presetId": "cabin", "name": "VoiceCabin"},
                    data_dir=Path(td),
                )
            )
            self.assertFalse(r_prop["ok"], r_prop)
            self.assertIn("unsupported_backend_direct_action", r_prop["error"])

            # 3) High-risk voice dispatch MUST still gate (never bypassed by backend-direct parity!)
            r_gate = asyncio.run(va._tool_dispatch({"instruction": "清空整个场景"}, caller="voice"))
            self.assertEqual(r_gate.get("mode"), "awaiting_approval")

            # 4) Mutating ui.workbench_action via _tool_control_ui MUST still refuse
            r_ref = asyncio.run(
                va._tool_control_ui(
                    {"action": "ui.workbench_action", "payload": {"action": "delete_part"}}
                )
            )
            self.assertFalse(r_ref["ok"])


if __name__ == "__main__":
    unittest.main()
