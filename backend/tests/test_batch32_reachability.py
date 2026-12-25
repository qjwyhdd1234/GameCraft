"""Batch 3.2 reachability tests verifying all 8 production HTTP and tool entry points."""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from gas import app as app_mod
from gas.agent.creator_workbench_tools import execute_creator_workbench_tool, workbench_service
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager
from gas.engines.map_editor import MapEditorEngine
from gas.engines.playable_template import PlaytestTuningManager


class _FakeStudioBridge:
    def __init__(self, studios=None, fail=False):
        self.studios = studios if studios is not None else [{"id": "studio_a", "mode": "Edit", "name": "QA"}]
        self.fail = fail
        self.calls: list[tuple[str, str | None]] = []

    async def list_studios(self, poll_attempts=1, poll_delay=0.05):
        if self.fail:
            raise RuntimeError("bridge_down")
        return list(self.studios)

    def has_live_connection(self) -> bool:
        return bool(self.studios) and not self.fail

    async def execute_luau(self, luau: str, studio_id: str | None = None, timeout: float = 10.0):
        self.calls.append((luau, studio_id))
        return {"ok": True, "objects": {}}


class TestBatch32Reachability(unittest.TestCase):
    def _make_app(self, td: str):
        root = Path(td)
        repo = root / "repo"
        repo.mkdir(parents=True, exist_ok=True)
        data_dir = root / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        cfg = ConfigStore(root / "config.json")
        cfg.add_project(str(repo), "qa-repo", "roblox")
        db = StudioDB(root / "db.sqlite")
        fake_bridge = _FakeStudioBridge()
        workbench_service.cache_clear()
        return root, data_dir, cfg, db, fake_bridge

    def test_all_batch32_http_routes_and_tool_actions(self):
        with tempfile.TemporaryDirectory() as td:
            root, data_dir, cfg, db, fake_bridge = self._make_app(td)
            with (
                patch("gas.config.APP_DATA_DIR", data_dir),
                patch.object(app_mod, "StudioBridge", return_value=fake_bridge),
                patch.object(app_mod, "APP_DATA_DIR", data_dir, create=True),
            ):
                app = app_mod.create_app(config_store=cfg, db=db, frontend_dist=root / "no_dist")
                client = TestClient(app)

                # 1. C2/C3: MapEditorEngine.undo_batch_item & undo_atmosphere_op (HTTP + tool)
                me = workbench_service(MapEditorEngine, data_dir)
                me.undo_batch_item = AsyncMock(return_value={"ok": True, "undoDomain": "objects", "objectId": "obj_1", "status": "undone"})
                me.undo_atmosphere_op = AsyncMock(return_value={"ok": True, "undoDomain": "atmosphere", "opId": "atm_1", "status": "undone"})

                r_item = client.post("/api/map-editor/undo-batch-item", json={"objectId": "obj_1", "batchId": "b_1"})
                self.assertEqual(r_item.status_code, 200, r_item.text)
                self.assertEqual(r_item.json()["objectId"], "obj_1")
                me.undo_batch_item.assert_awaited_once_with(fake_bridge, "obj_1", batch_id="b_1", force=False)

                r_atmo = client.post("/api/map-editor/atmosphere/undo", json={"opId": "atm_1"})
                self.assertEqual(r_atmo.status_code, 200, r_atmo.text)
                self.assertEqual(r_atmo.json()["opId"], "atm_1")
                me.undo_atmosphere_op.assert_awaited_once_with(fake_bridge, "atm_1")

                me.undo_batch_item.reset_mock()
                me.undo_atmosphere_op.reset_mock()
                t_item = asyncio.run(execute_creator_workbench_tool(
                    "map_editor_action",
                    {"action": "undo_batch_item", "payload": {"objectId": "obj_2", "batchId": "b_2", "force": True}},
                    data_dir=data_dir,
                    studio_bridge=fake_bridge,
                ))
                self.assertTrue(t_item["ok"])
                me.undo_batch_item.assert_awaited_once_with(fake_bridge, "obj_2", batch_id="b_2", force=True)

                t_atmo = asyncio.run(execute_creator_workbench_tool(
                    "map_editor_action",
                    {"action": "undo_atmosphere", "payload": {"opId": "atm_2"}},
                    data_dir=data_dir,
                    studio_bridge=fake_bridge,
                ))
                self.assertTrue(t_atmo["ok"])
                me.undo_atmosphere_op.assert_awaited_once_with(fake_bridge, "atm_2")

                # 2. W04: PlaytestTuningManager.create_isolated_copy (HTTP + tool)
                pm = workbench_service(PlaytestTuningManager, data_dir)
                created = pm.create_session(template_id="rainy_night_wayfinding", idea="base", choices={})
                self.assertTrue(created["ok"], created)
                src_sid = created["session"]["sessionId"]

                r_copy = client.post(
                    f"/api/playable/{src_sid}/isolated-copy",
                    json={"projectId": "proj_copy", "idea": "isolated-http"},
                )
                self.assertEqual(r_copy.status_code, 200, r_copy.text)
                copy_body = r_copy.json()
                self.assertTrue(copy_body["ok"], copy_body)
                copy_sid = copy_body["session"]["sessionId"]
                self.assertNotEqual(copy_sid, src_sid)
                self.assertEqual(pm.get_session(src_sid)["idea"], "base")

                t_copy = asyncio.run(execute_creator_workbench_tool(
                    "playable_loop_action",
                    {"action": "create_isolated_copy", "session_id": src_sid, "payload": {"idea": "isolated-tool"}},
                    data_dir=data_dir,
                    studio_bridge=fake_bridge,
                ))
                self.assertTrue(t_copy["ok"], t_copy)
                self.assertNotEqual(t_copy["session"]["sessionId"], src_sid)

                # 3. W05: MultiEngineCommandRouter.probe_adapters (HTTP + tool)
                r_me_cap = client.get("/api/multi-engine/capabilities")
                self.assertEqual(r_me_cap.status_code, 200, r_me_cap.text)
                self.assertTrue(r_me_cap.json()["adapters"]["roblox"]["connected"])
                self.assertEqual(r_me_cap.json()["adapters"]["roblox"]["status"], "ready")

                r_me_probe = client.get("/api/multi-engine/probe")
                self.assertEqual(r_me_probe.status_code, 200, r_me_probe.text)
                self.assertTrue(r_me_probe.json()["adapters"]["roblox"]["liveEngineVerified"])

                fake_bridge.studios = []
                r_me_off = client.get("/api/multi-engine/capabilities")
                self.assertEqual(r_me_off.status_code, 200, r_me_off.text)
                self.assertFalse(r_me_off.json()["adapters"]["roblox"]["connected"])
                self.assertEqual(r_me_off.json()["adapters"]["roblox"]["status"], "disconnected")

                t_probe = asyncio.run(execute_creator_workbench_tool(
                    "multi_engine_command",
                    {"action": "probe"},
                    data_dir=data_dir,
                    studio_bridge=fake_bridge,
                ))
                self.assertFalse(t_probe["adapters"]["roblox"]["connected"])
                fake_bridge.studios = [{"id": "studio_a", "mode": "Edit", "name": "QA"}]

                # 4. E1: AssetWorkbenchManager.probe_modeling_capabilities & get_draft_version (HTTP + tool)
                r_aw_cap = client.get("/api/workbench/assets/capabilities?allow_cloud=true")
                self.assertEqual(r_aw_cap.status_code, 200, r_aw_cap.text)
                self.assertTrue(r_aw_cap.json()["cloudAssets"]["available"])
                self.assertTrue(r_aw_cap.json()["localDraft"]["available"])

                fake_bridge.studios = []
                r_aw_cap_off = client.get("/api/workbench/assets/capabilities?allow_cloud=true")
                self.assertEqual(r_aw_cap_off.status_code, 200, r_aw_cap_off.text)
                self.assertFalse(r_aw_cap_off.json()["cloudAssets"]["available"])
                self.assertTrue(r_aw_cap_off.json()["cloudAssets"]["localDraftPreserved"])
                fake_bridge.studios = [{"id": "studio_a", "mode": "Edit", "name": "QA"}]

                t_aw_cap = asyncio.run(execute_creator_workbench_tool(
                    "asset_workbench_action",
                    {"action": "probe_capabilities", "payload": {"allowCloud": False}},
                    data_dir=data_dir,
                    studio_bridge=fake_bridge,
                ))
                self.assertTrue(t_aw_cap["ok"])
                self.assertFalse(t_aw_cap["cloudAssets"]["available"])

                aw = workbench_service(AssetWorkbenchManager, data_dir)
                draft = aw.create_asset_draft(
                    name="Lantern",
                    dimensions=[1, 2, 1],
                    parts=[{"name": "Body", "shape": "block", "pos": [0, 1, 0], "size": [1, 2, 1], "color": "#aabbcc"}],
                )
                did = draft["draftId"]
                v1 = aw.save_version(did, label="v1", parts=[{"name": "Body", "shape": "block", "pos": [0, 1, 0], "size": [1, 2, 1], "color": "#112233"}])
                v1_id = v1["version"]["versionId"]
                aw.save_version(did, label="v2", parts=[{"name": "Body", "shape": "block", "pos": [0, 2, 0], "size": [2, 3, 2], "color": "#ff8800"}])

                r_ver = client.get(f"/api/workbench/assets/{did}/versions/{v1_id}")
                self.assertEqual(r_ver.status_code, 200, r_ver.text)
                ver_body = r_ver.json()
                self.assertTrue(ver_body["ok"])
                self.assertTrue(ver_body["isHistoricalVersion"])
                self.assertEqual(ver_body["versionId"], v1_id)
                self.assertEqual(ver_body["parts"][0]["color"], "#112233")

                r_ver_404 = client.get(f"/api/workbench/assets/{did}/versions/ver_missing")
                self.assertEqual(r_ver_404.status_code, 404, r_ver_404.text)
                self.assertFalse(r_ver_404.json()["ok"])

                t_ver = asyncio.run(execute_creator_workbench_tool(
                    "asset_workbench_action",
                    {"action": "get_version", "payload": {"draftId": did, "versionId": v1_id}},
                    data_dir=data_dir,
                    studio_bridge=fake_bridge,
                ))
                self.assertTrue(t_ver["ok"])
                self.assertEqual(t_ver["versionId"], v1_id)

                # 5. B2: viewport_stream.notify_studio_switched & handle_studio_disconnect (HTTP + /api/studio/status)
                r_st_a = client.get("/api/studio/status")
                self.assertEqual(r_st_a.status_code, 200)
                gen_a = client.get("/api/viewport-stream/status").json()["generation"]

                fake_bridge.studios = [{"id": "studio_b", "mode": "Edit", "name": "QB"}]
                r_st_b = client.get("/api/studio/status")
                self.assertEqual(r_st_b.status_code, 200)
                vs_b = client.get("/api/viewport-stream/status").json()
                self.assertGreater(vs_b["generation"], gen_a)
                self.assertEqual(vs_b["studioId"], "studio_b")

                r_sw = client.post("/api/viewport-stream/studio-switch", json={"studioId": "studio_c"})
                self.assertEqual(r_sw.status_code, 200, r_sw.text)
                self.assertGreater(r_sw.json()["generation"], vs_b["generation"])
                self.assertEqual(r_sw.json()["status"]["studioId"], "studio_c")

                fake_bridge.studios = []
                r_st_off = client.get("/api/studio/status")
                self.assertEqual(r_st_off.status_code, 200)
                vs_off = client.get("/api/viewport-stream/status").json()
                self.assertGreater(vs_off["generation"], r_sw.json()["generation"])
                self.assertEqual(vs_off["studioId"], "")

                r_disc = client.post("/api/viewport-stream/studio-disconnect", json={"reason": "manual_test"})
                self.assertEqual(r_disc.status_code, 200, r_disc.text)
                self.assertGreater(r_disc.json()["generation"], vs_off["generation"])
                self.assertEqual(r_disc.json()["status"]["studioId"], "")

                workbench_service.cache_clear()


if __name__ == "__main__":
    unittest.main()
