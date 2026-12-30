"""0.10.3 regressions at the voice, Agent and scene boundaries."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from backend.gas import __version__
from backend.gas.agent.creator_workbench_tools import execute_creator_workbench_tool as execute
from backend.gas.engines.map_editor import MapEditorEngine
from backend.gas.engines.playable_template import PlaytestTuningManager
from backend.gas.engines.scene_transaction import resolve_scene_target
from backend.tests.test_batch1_scene_transaction import build_object_warm_lamp_options
from backend.gas.engines.voice_realtime import VoiceRealtimeEngine
from backend.tests import test_batch1_scene_transaction as lamps
from backend.tests.test_batch2_map_editor import _FakeRobloxCampStudioBridge
from backend.tests.test_batch3_playable_template import _FakeRobloxPlayableBridge


class ReleaseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.lamp = lamps.TestBatch1ThreeLampsAcceptance()
        self.lamp.setUp()
        self.addCleanup(self.lamp.tearDown)
        self.bridge = self.lamp.bridge
        self.target = self.bridge.objects["gc_test_bar_lamp_2"]
        self.studio = _FakeRobloxCampStudioBridge()

    def proposal(self):
        snap = self.bridge._with_viewport(self.target)
        return self.lamp.mgr.begin_proposal(studio_id="studio-mac-1", target_snapshot=snap,
                                            options=build_object_warm_lamp_options(snap))["txId"]

    def test_version(self):
        manifest = Path(__file__).resolve().parents[2] / "version.json"
        self.assertEqual(__version__, json.loads(manifest.read_text(encoding="utf-8"))["version"])

    def test_wrong_ordinal(self):
        first = self.bridge.objects["gc_test_bar_lamp_1"]
        self.assertFalse(resolve_scene_target([first], "第二盏灯")["ok"])

    def test_one_emitter_per_lamp_even_when_models_and_shades_are_reported(self):
        candidates = []
        for i in range(1, 4):
            model = copy.deepcopy(self.bridge.objects[f"gc_test_bar_lamp_{i}"])
            model["className"] = "Model"
            candidates.extend([dict(model, name="Shade", objectId=f"part{i}", className="Part"), model])
        candidates.append(dict(candidates[0], name="Bar", objectId="bar", className="Model"))
        found = resolve_scene_target(candidates, "吧台第二盏灯")
        self.assertEqual(found["target"]["objectId"], "gc_test_bar_lamp_2")

    async def test_preview_then_edit(self):
        mgr, key = self.lamp.mgr, self.proposal()
        self.assertTrue((await mgr.preview(self.bridge, key, "B"))["ok"])
        self.target["light"]["color"] = "#00ff88"
        for op in [mgr.preview(self.bridge, key, "C"), mgr.commit(self.bridge, key, "B"), mgr.cancel(self.bridge, key)]:
            res = await op
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "conflict")
        self.assertEqual(self.target["light"]["color"], "#00ff88")
        self.assertEqual(self.bridge.apply_count, 1)

    async def test_cancel_is_terminal(self):
        mgr, key = self.lamp.mgr, self.proposal()
        original = copy.deepcopy(self.target["light"])
        for opt in "ABC":
            self.assertTrue((await mgr.preview(self.bridge, key, opt))["ok"])
        self.assertTrue((await mgr.cancel(self.bridge, key))["ok"])
        self.assertFalse((await mgr.commit(self.bridge, key, "B"))["ok"])
        self.assertFalse((await mgr.preview(self.bridge, key, "A"))["ok"])
        self.assertEqual(self.target["light"], original)

    async def test_write_succeeded_but_readback_missing(self):
        mgr, key = self.lamp.mgr, self.proposal()
        read = mgr._read_object
        mgr._read_object = AsyncMock(side_effect=[copy.deepcopy(self.target), None])
        self.assertFalse((await mgr.preview(self.bridge, key, "B"))["ok"])
        mgr._read_object = read
        self.assertEqual(self.bridge.apply_count, 1)
        self.assertEqual(self.target["light"]["color"], "#ffb86c")
        self.assertFalse((await mgr.cancel(self.bridge, key))["ok"])
        self.assertFalse((await mgr.commit(self.bridge, key))["ok"])
        self.assertEqual(self.bridge.apply_count, 1)

    async def test_voice_route_and_session(self):
        from backend.gas.engines.voice_adapter import VoiceAdapterEngine
        from types import SimpleNamespace

        proj = {"id": "proj-1", "name": "BarDemo", "root": str(self.root)}
        session_id = "sess-1"
        orch = SimpleNamespace(
            checkpoints=SimpleNamespace(create=AsyncMock(return_value={"id": "cp-1"})),
            run_turn=AsyncMock(return_value={"ok": True, "reply": "ok", "workflow": {"changesRecorded": True}}),
        )
        adapter = VoiceAdapterEngine(
            db=SimpleNamespace(list_sessions=lambda pid, limit=1: [{"id": session_id, "project_id": pid}],
                               get_session=lambda sid: {"id": sid, "project_id": proj["id"]}),
            config_store=SimpleNamespace(load=lambda: {"voiceAgent": {"policy": "copilot_safe"}},
                                         get_project=lambda _pid=None: proj),
            studio_bridge=self.bridge,
            orchestrator=orch,
            broadcast=AsyncMock(),
            get_active_session=lambda: session_id,
        )
        # Legacy direct voice executors stay removed.
        self.assertFalse(hasattr(adapter, "_tool_explore_intent"))
        self.assertFalse(hasattr(adapter, "_tool_refine_or_commit"))

        voice = VoiceRealtimeEngine.__new__(VoiceRealtimeEngine)
        voice.voice_adapter = adapter
        voice._active_suggestion = None

        async def say(text):
            return await voice.execute_routed_utterance(text, voice._heuristic_route(text))

        instruction = "把吧台上方第二盏灯调暖一点，给我三个方案"
        delegated = await say(instruction)
        self.assertEqual(delegated["mode"], "awaiting_approval")
        self.assertIn(instruction, delegated["data"]["approval"]["detail"])
        self.assertEqual(self.bridge.apply_count, 0)

        # Short preview/commit utterances do not directly mutate Studio either.
        preview_req = await say("预览 B")
        self.assertEqual(preview_req["mode"], "awaiting_approval")
        self.assertEqual(self.bridge.apply_count, 0)

        # Switching project invalidates pending approvals with zero writes.
        app_id = delegated["data"]["approval"]["id"]
        proj = {"id": "other", "name": "Other", "root": str(self.root)}
        session_id = "other"
        resolved = await adapter.resolve_approval(approval_id=app_id, approved=True, via="ui")
        self.assertFalse(resolved["ok"])
        self.assertEqual(self.bridge.apply_count, 0)
        orch.run_turn.assert_not_awaited()

    async def test_map_manual_edit_and_delete_checks(self):
        for mode in ("rename", "color", "read_failure", "negative_ack", "still_present"):
            with self.subTest(mode=mode):
                bridge = _FakeRobloxCampStudioBridge()
                mgr = MapEditorEngine(self.root / mode)
                placed = await mgr.place_asset(bridge, asset_id="camp_pine_tree", pos=[0,0,0])
                oid = placed["objects"][0]["objectId"]
                objects = {"ok": True, "objects": bridge.objects}
                if mode == "rename":
                    bridge.objects[oid]["name"] = "new name"
                elif mode == "color":
                    bridge.objects[oid]["color"] = "#00ff88"
                elif mode == "read_failure":
                    bridge.execute_luau = AsyncMock(return_value={"ok":False})
                else:
                    removed = [] if mode == "negative_ack" else [oid]
                    bridge.execute_luau = AsyncMock(side_effect=[objects, {"ok":True, "removed":removed}, objects])
                self.assertFalse((await mgr.undo_last_batch(bridge))["ok"])
                self.assertIn(oid, bridge.objects)

    async def call(self, name, action, **payload):
        result = await execute(name, {"action": action, "payload": payload}, data_dir=self.root,
                               studio_bridge=self.studio)
        self.assertTrue(result.get("ok"), result)
        return result

    async def test_unverified_unlock_keeps_local_lock(self):
        editor = MapEditorEngine(self.root)
        spec = {"objectId": "gc_camp_cabin_1", "pos": [-16, 0, -8]}
        self.assertTrue((await editor.set_locks(self.studio, "", [spec]))["ok"])
        self.studio.execute_luau = AsyncMock(return_value={"ok": True, "updated": [], "locked": False})
        self.assertFalse((await editor.set_locks(self.studio, "", [spec], False))["ok"])
        self.assertIn(spec["objectId"], editor.snapshot_state()["lockedObjects"])

    async def test_ambiguous_discovery_is_read_only(self):
        adapter = self.lamp._make_voice_adapter()
        self.assertFalse(hasattr(adapter, "_tool_explore_intent"))
        self.bridge.execute_luau = AsyncMock(wraps=self.bridge.execute_luau)
        # Routing legacy explore_intent through public dispatch performs zero Studio reads/writes.
        adapter._submit = AsyncMock(return_value={"ok": True, "mode": "awaiting_approval"})
        adapter._submit_lock = __import__("asyncio").Lock()
        adapter._stop_epoch = 0
        adapter._requests = {}
        adapter.touch_client = lambda **kw: {}
        adapter.record_handoff_turn = lambda **kw: None
        adapter._recent_calls, adapter._event_cursor = [], 0
        result = await adapter.call_tool("gamecraft_voice_explore_intent", {"scope": "object", "utterance": "吧台灯给我三个方案"})
        self.assertEqual(result["mode"], "awaiting_approval")
        self.bridge.execute_luau.assert_not_awaited()
        self.assertEqual(self.bridge.apply_count, 0)
        # Ambiguous lamp discovery via resolve_scene_target refuses without selecting a lamp.
        objs = [self.bridge._with_viewport(o) for o in self.bridge.objects.values()]
        amb = resolve_scene_target(objs, "吧台灯给我三个方案")
        self.assertFalse(amb["ok"] and not amb.get("ambiguous"))

    async def test_map_cross_entry(self):
        old = MapEditorEngine(self.root)
        name = "map_editor_action"
        await self.call(name, "lock", objects=[{"objectId":"gc_camp_cabin_1", "pos":[-16,0,-8]}])
        old.register_road_corridor("road", [[0,0],[5,5]])
        self.assertIn("gc_camp_cabin_1", MapEditorEngine(self.root).snapshot_state()["lockedObjects"])
        await self.call(name, "road", points=[[1,1],[10,1]])
        asset = old.library.register_asset({"assetId": "my_tree", "parts": [
            {"name": "Sprout", "shape": "ball", "size": [2,2,2], "pos": [0,1,0], "color": "#118855"}]})
        args = dict(assetId=asset["asset"]["assetId"], bounds=[20,20,60,60], count=4, seed=42)
        preview = await self.call(name,"scatter_estimate", **args)
        applied = await self.call(name,"scatter_apply", **args)
        self.assertEqual(preview["estimatedCount"], applied["count"])
        self.assertTrue((await old.undo_last_batch(self.studio))["ok"])

    async def test_live_selection(self):
        self.studio = _FakeRobloxPlayableBridge()
        name = "playable_loop_action"
        created = PlaytestTuningManager(self.root).create_session(choices={"movementFeel":"grounded"})
        await self.call(name, "sessions")
        sid = created["session"]["sessionId"]
        await self.call(name,"deploy",sessionId=sid)
        await self.call(name,"tune",sessionId=sid,patch={"fogEnd":120,"jumpPower":60})
        await self.call(name,"commit",sessionId=sid,keys=["jumpPower"])
        self.assertEqual(self.studio.attrs["fogEnd"], 78)
        mgr = PlaytestTuningManager(self.root)
        self.assertTrue((await mgr.deploy_playable(self.studio, sid))["ok"])
        self.assertEqual(self.studio.attrs["fogEnd"], 78)
        self.assertEqual(self.studio.attrs["jumpPower"], 60)

    def test_three_lamps_ignore_unrelated_objects_and_refuse_ambiguous_roles(self):
        from backend.gas.engines.multi_engine_adapter import MultiEngineCommandRouter as Router
        items = [{"name": f"Lamp{i}", "objectId": f"id{i}", "pos": [i, 4, 0]} for i in range(3)]
        items.append({"name": "Table", "objectId": "table", "pos": [0.5, 0, 0]})
        self.assertEqual(Router._pick_target(items, "middle")["objectId"], "id1")
        items[0]["role"] = items[1]["role"] = "middle"
        self.assertIsNone(Router._pick_target(items, "middle"))

    async def test_godot_interleaved_sessions(self):
        name = "multi_engine_command"
        await self.call(name, "godot_fixture")
        mv = await self.call(
            name,
            "move",
            engine="godot",
            objectId="lamp_mid",
            delta=[2, 0, 0],
            expectedPosition=[0, 0, 0],
        )
        self.assertTrue(mv["ok"])
        blocked = await execute(
            name,
            {"action": "undo", "engine": "godot", "sessionId": "other", "objectId": "lamp_mid"},
            data_dir=self.root,
            studio_bridge=self.studio,
        )
        self.assertFalse(blocked["ok"])
        restored = await self.call(name, "undo", engine="godot", objectId="lamp_mid")
        self.assertEqual(restored["restoredPos"], [0, 0, 0])
