"""Exercise UI payloads through FastAPI with local data and a detached fake Studio."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from backend.gas.agent.creator_workbench_tools import _exec_map_editor
from backend.gas.app import ConfigStore, StudioDB, create_app
from backend.gas.engines.platforms.roblox import _run_subprocess_sync
from backend.tests.test_batch2_map_editor import _FakeRobloxCampStudioBridge


class WorkbenchJourneys(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bridge = _FakeRobloxCampStudioBridge()
        with patch("backend.gas.config.APP_DATA_DIR", self.root):
            app = create_app(config_store=ConfigStore(self.root / "config.json"),
                             db=StudioDB(self.root / "studio.db"), studio_bridge=self.bridge)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/")
        self.addAsyncCleanup(self.client.aclose)

    async def post(self, path, **payload):
        r = await self.client.post(path, json=payload)
        self.assertEqual(r.status_code, 200, r.text[:200])
        return r.json()

    async def test_scatter_validate_before_studio_http_and_agent(self):
        asset = await self.post("map-editor/assets/register", assetId="custom_tree", parts=[
            {"name":"Leaf", "shape":"ball", "size":[2,2,2], "pos":[0,1,0], "color":"#229911"}])
        before = list(self.bridge.objects)
        for bad in [{"assetIds": "camp_pine"}, {"maxItems": 1.5}, {"seed": None},
                    {"extraKeepouts": [{"pos": [2]}]}, {"region": 1}, {"density": "nan"},
                    {"minSpacing": "5m"}, {"maxItems": 800}, {"region": [0, 0, 1e280, 1e280]}]:
            data = dict({"region": [-25,-25,25,25], "assetIds":[asset["asset"]["assetId"]]}, **bad)
            for route in ("estimate", "apply"):
                ui = await self.post("map-editor/scatter/" + route, **data)
                agent = await _exec_map_editor("scatter_" + route, data, self.root, self.bridge)
                self.assertFalse(ui["ok"], data)
                self.assertEqual(ui["error"], agent["error"])
        self.assertEqual(list(self.bridge.objects), before)

    async def test_estimate_place_edit_then_protect_edited_tree(self):
        data = dict(assetIds=["camp_pine_tree"], region=[-40,-40,40,40], projectId="p1", seed=42, maxItems=8)
        before = len(self.bridge.objects)
        plan = await self.post("map-editor/scatter/estimate", **data)
        self.assertEqual(len(self.bridge.objects), before)
        live = await self.post("map-editor/scatter/apply", **data)
        self.assertEqual(live["count"], plan["estimatedCount"])
        self.assertEqual(live["batch"]["meta"]["projectId"], "p1")
        edited = live["objects"][0]["objectId"]
        self.bridge.objects[edited]["pos"][0] += 12
        undo = await self.post("map-editor/undo", batchId=live["batchId"], skipConflicts=True)
        self.assertEqual(undo["status"], "partially_undone")
        self.assertEqual(len(undo["removedIds"]), 7)
        self.assertIn(edited, self.bridge.objects)
        self.assertEqual(len(self.bridge.objects), before + 1)

    async def test_playable_offline_deployment_preserves_draft_and_reports_failure(self):
        self.bridge.connected_studios = []
        result = await self.post("playable/create", deployNow=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "created_not_deployed")
        saved = (await self.client.get("playable/sessions")).json()["sessions"]
        self.assertEqual(saved[0]["sessionId"], result["session"]["sessionId"])

    async def test_asset_draft_and_vfx_are_offline_and_edit_only_requested_layer(self):
        before = list(self.bridge.objects)
        for payload in ({}, {"name":"Empty"}, {"parts":[{}]}, {"presetId":"lantern"}):
            self.assertEqual((await self.client.post("workbench/assets/draft", json=payload)).status_code, 422)
        draft = (await self.post("workbench/assets/draft", name="Lantern", dimensions=[1, 2, 1],
            parts=[dict(name="Body", shape="block", size=[1,2,1], pos=[0,1,0], color="#ffffcc")]))["draft"]
        self.assertEqual((await self.client.get("workbench/assets")).json()["drafts"][0], draft)
        # Built-in shared preset is read-only across projects (P0-01): direct mutation returns 403,
        # while cloning into a project-owned preset supports full offline single-layer editing.
        self.assertEqual(
            (await self.client.post("workbench/vfx/wind_lantern_flame/layer/layer_smoke", json={"patch": {"enabled": False}})).status_code,
            403,
        )
        cloned = await self.post("workbench/vfx/wind_lantern_flame/clone", name="LanternFlameCopy")
        self.assertTrue(cloned["ok"], cloned)
        url = f"workbench/vfx/{cloned['vfxId']}/"
        original = await self.post(url + "preview")
        self.assertEqual(original["previewFidelity"], "approximate_preview")
        self.assertFalse((await self.post(url + "layer/absent", patch={"enabled": False}))["ok"])
        self.assertTrue((await self.post(url + "layer/layer_smoke", patch={"enabled": False}))["ok"])
        new = await self.post(url + "preview")
        self.assertEqual(new["layers"], [x for x in original["layers"] if x["layerId"] != "layer_smoke"])
        self.assertEqual(list(self.bridge.objects), before)

    async def test_godot_move_does_not_enable_undo_in_other_session(self):
        await self.post("multi-engine/godot/fixture")
        path = "multi-engine/execute"
        # W1 AI-native redline: natural-language utterance rejected with 410
        r_spoken = await self.client.post(path, json={"engine": "godot", "utterance": "把中间那盏灯往右移2米", "sessionId": "alpha"})
        self.assertEqual(r_spoken.status_code, 410, r_spoken.text[:200])
        self.assertEqual(r_spoken.json().get("code"), "AI_NATIVE_STRUCTURED_ONLY")

        move = await self.post(
            path,
            engine="godot",
            action="move",
            objectId="lamp_mid",
            delta=[2, 0, 0],
            expectedPosition=[0, 0, 0],
            sessionId="alpha",
        )
        self.assertTrue(move["ok"], move)
        self.assertFalse((await self.post(path, engine="godot", action="undo", objectId="lamp_mid", sessionId="beta"))["ok"])
        self.assertTrue((await self.post(path, engine="godot", action="undo", objectId="lamp_mid", sessionId="alpha"))["ok"])
        self.assertFalse(
            (await self.post(path, engine="godot", action="select", objectId="lamp_mid", operation="open_cloud_upload"))["ok"]
        )

    async def test_cards_preserve_project_boundaries_and_use_actual_touches(self):
        for key, value in [("a", "蓝色萤火"), ("b", "旧营地")]:
            await self.post("m4/creative-card", projectId=key, mustPreserve=[value])
        card = (await self.client.get("m4/creative-card/a")).json()["card"]
        self.assertEqual(card["mustPreserve"], ["蓝色萤火"])
        for key, expected in [("a", ["蓝色萤火"]), ("b", [])]:
            result = await self.post(f"m4/creative-card/{key}/evaluate", proposal="改变颜色", touches=["萤火"])
            self.assertEqual(result["conflictsWithMustPreserve"], expected)


class LocalToolJourneys(unittest.TestCase):
    def test_long_linter_output_does_not_block_until_timeout(self):
        with tempfile.TemporaryDirectory() as folder:
            code = "import sys;print('x'*300000);print('y'*300000,file=sys.stderr)"
            status, output, errors = _run_subprocess_sync([sys.executable, "-c", code], Path(folder), 4)
            self.assertEqual((status, len(output), len(errors)), (0, 300001, 300001))
            with self.assertRaises(subprocess.TimeoutExpired):
                _run_subprocess_sync([sys.executable, "-c", "import time;time.sleep(6)"], Path(folder), 0.2)
