"""User journeys through voice routing, proposal confirmation, jobs and map transactions."""
import asyncio
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.gas.engines import voice_adapter as adapter
from backend.gas.engines.forest import wants_forest
from backend.gas.engines.map_editor import MapEditorEngine
from backend.gas.engines.voice_intent_engine import classify_voice_intent
from backend.gas.engines.voice_realtime import VoiceRealtimeEngine
from backend.tests.test_batch2_map_editor import _FakeRobloxCampStudioBridge


class GardenStudio(_FakeRobloxCampStudioBridge):
    writes = 0
    damage = ""

    async def execute_luau(self, luau, studio_id=None, timeout=16.0):
        if "local items = HttpService:JSONDecode(" in luau:
            self.writes += 1
            if self.damage == "blocked":
                return {"ok": True, "placed": [], "blocked": 36}
            result = await super().execute_luau(luau, studio_id, timeout)
            items = json.loads(json.loads(re.search(r'local items = HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)[1]))
            for item in items:
                self.objects[item["objectId"]].update(tree=True, glowing=item.get("treeStyle") == "C", fingerprint="tree")
            return result
        result = await super().execute_luau(luau, studio_id, timeout)
        if "objects" in result and self.damage:
            if self.damage == "missing":
                return {"ok": True, "objects": None}
            for obj in result["objects"].values():
                obj[self.damage] = False
        return result


class CreationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.studio = GardenStudio()
        self.policy = "copilot_safe"
        self.project = {"id": "demo", "root": str(self.root)}
        self.session = "first"
        cfg = SimpleNamespace(load=lambda: {"voiceAgent": {"policy": self.policy}},
                              get_project=lambda _: self.project)
        db = SimpleNamespace(list_messages=lambda *a, **kw: [], add_message=lambda *a, **kw: None,
                             get_session=lambda s: {"project_id": "demo"},
                             list_sessions=lambda p, **kw: [{"id": "new-session"}])
        self.cp = AsyncMock(return_value={"id": "before"})
        self.orch = SimpleNamespace(checkpoints=SimpleNamespace(create=self.cp, restore=AsyncMock()), run_turn=AsyncMock())
        with patch.object(adapter, "APP_DATA_DIR", self.root):
            self.va = adapter.VoiceAdapterEngine(db=db, config_store=cfg, studio_bridge=self.studio,
                                                 orchestrator=self.orch, broadcast=AsyncMock(),
                                                 get_active_session=lambda: self.session)
        self.me = self.va.map_editor = MapEditorEngine(self.root)
        self.me.on_undo = self.va.reconcile_map_undo
        self.voice = VoiceRealtimeEngine.__new__(VoiceRealtimeEngine)
        self.voice.voice_adapter = self.va

    async def say(self, text):
        verdict = self.voice._heuristic_route(text)
        return await self.voice.execute_routed_utterance(text, verdict)

    async def propose(self):
        result = await self.va._tool_explore_intent({"utterance": "帮我把这片地图变成一片森林",
                                                      "scope": "atmosphere"}, "Live")
        self.assertTrue(result["ok"], result.get("spokenSummary"))
        prop = self.va.status()["activeProposal"]
        self.assertEqual(prop["brainMode"], "forest")
        self.assertTrue(all(o["treeCount"] and not o.get("lightingPatch") for o in prop["options"]))
        return prop

    def test_classification_preserves_user_goal(self):
        for raw in ("在这片地图上变出一片森林", "生成一片梦幻的森林", "种一些树", "build a forest"):
            self.assertEqual(classify_voice_intent(raw, "atmosphere")["scope"], "layout", raw)
        for raw in ("森林里的灯光调亮", "森林的黄昏氛围", "把森林的光线改成梦幻蓝色"):
            self.assertEqual(classify_voice_intent(raw)["scope"], "atmosphere")
        for raw in ("在森林里建一座桥", "把树林变成荒地", "建造森林小屋", "add a forest path", "给森林加一盏灯"):
            self.assertFalse(wants_forest(raw), raw)
        for raw in ("生成一座桥", "布置一条道路", "创建一个蘑菇模型"):
            self.assertNotEqual(classify_voice_intent(raw, "atmosphere")["scope"], "atmosphere")

    async def test_live_wrong_scope_choose_c_ask_progress_densify_and_undo_twice(self):
        p = await self.propose()
        self.assertTrue((await self.say("预览 C"))["ok"])
        self.assertEqual(self.studio.writes, 0)
        selected = await self.say("我选 C")
        self.assertTrue(selected["ok"], selected.get("spokenSummary"))
        self.assertEqual(p["status"], "committed")
        self.assertEqual(p["selectedKey"], "C")
        self.assertEqual(p["treeCount"], 36)
        self.assertEqual(len(self.studio.objects), 37)
        self.assertIn("36 棵", (await self.say("现在做到哪了？"))["spokenSummary"])
        self.assertFalse((await self.say("我选 C"))["ok"])
        self.assertEqual(self.studio.writes, 1)
        more = await self.say("把树木变得密一点")
        self.assertTrue(more["ok"], more.get("spokenSummary"))
        self.assertGreater(len(self.studio.objects), 37)
        self.assertTrue((await self.say("撤销刚才的修改"))["ok"])
        self.assertEqual(len(self.studio.objects), 37)
        self.assertTrue((await self.say("撤销"))["ok"])
        self.assertEqual(list(self.studio.objects), ["gc_camp_cabin_1"])
        self.orch.checkpoints.restore.assert_not_awaited()

    async def test_live_protocol_wrong_scope_to_verified_choice(self):
        ws = SimpleNamespace(send=AsyncMock())
        async def call(tool, **args):
            request = {"toolCall": {"functionCalls": [{"name": tool, "id": "call1", "args": args}]}}
            await self.voice._handle_live_upstream_payload(
                request, ws_live=ws, proto="bidi", active_model="gemini-4-live", kidx=0,
                settings={}, send_ws=AsyncMock(), client_name="test", client_id="builtin:test")
            return json.loads(ws.send.await_args.args[0])["toolResponse"]["functionResponses"][0]["response"]
        response = await call("gamecraft_voice_explore_intent", utterance="把地图变成一片森林", scope="atmosphere")
        self.assertEqual(response["data"]["proposal"]["brainMode"], "forest")
        result = await call("gamecraft_voice_refine_or_commit", choice="C", mode="commit", user_confirmed=True)
        self.assertEqual(result["data"]["count"], 36)
        self.assertIn("36", (await self.say("你现在在做吗"))["spokenSummary"])
        self.assertEqual(self.studio.writes, 1)

    async def test_fusion_gate_builds_trees_and_never_uses_lighting(self):
        text = "打开地图编辑器，然后在这片地图上变出一片森林"
        verdict = await self.voice.evaluate_ambient_gate(text)
        self.assertTrue(self.voice._is_instant_hot_command(text, verdict))
        self.assertTrue((await self.voice.execute_routed_utterance(text, verdict))["ok"])
        verdict = await self.voice.evaluate_ambient_gate("选择 B")
        self.assertTrue(self.voice._is_instant_hot_command("选择 B", verdict))
        result = await self.voice.execute_routed_utterance("选择 B", verdict)
        self.assertTrue(result["ok"], result.get("spokenSummary"))
        self.assertEqual(result["data"]["count"], 26)
        self.assertFalse(self.va.status()["activeJobs"])

    async def test_ui_strict_approval_then_user_edit_prevents_undo(self):
        self.policy = "strict_ask"
        p = await self.propose()
        result = await self.va.handle_ui_proposal_action(proposal_id=p["id"], action="commit", choice="A")
        self.assertEqual(result["result"]["mode"], "awaiting_approval")
        self.assertFalse((await self.va.resolve_approval(via="voice"))["ok"])
        self.assertFalse(self.studio.writes)
        self.assertTrue((await self.va.resolve_approval(via="ui"))["ok"])
        self.assertEqual(p["treeCount"], 16)
        last = self.me.snapshot_state()["batches"][0]
        self.studio.objects[last["objectIds"][0]]["fingerprint"] = "changed"
        result = await self.va.handle_ui_proposal_action(proposal_id=p["id"], action="revert")
        self.assertFalse(result["ok"])
        self.assertEqual(len(self.studio.objects), 17)
        self.assertTrue(self.va.status()["hasUndoBaseline"])

    async def test_session_change_dismissal_and_superseded_proposals(self):
        a = await self.propose()
        b = await self.propose()
        self.assertFalse((await self.va.handle_ui_proposal_action(proposal_id=a["id"], action="commit", choice="C"))["ok"])
        self.session = "other"
        self.assertFalse((await self.say("我选 C"))["ok"])
        self.session = "first"
        await self.va.handle_ui_proposal_action(proposal_id=b["id"], action="dismiss")
        self.assertFalse((await self.va._tool_refine_or_commit({"mode":"commit", "choice":"A"}, "Live"))["ok"])
        self.assertFalse(self.studio.writes)

    async def test_approval_cannot_cross_projects(self):
        self.policy = "strict_ask"
        await self.propose()
        await self.say("我选 C")
        self.project = dict(self.project, id="other")
        self.assertEqual(self.va._scene_context(), ["other", "new-session"])
        self.assertFalse((await self.va.resolve_approval())["ok"])
        self.assertEqual(self.studio.writes, 0)
        self.cp.assert_not_awaited()

    async def test_negations_cancel_and_missing_checkpoint(self):
        p = await self.propose()
        for phrase in ("不要选 C", "先别确认", "不要种一片森林", "不要撤销"):
            await self.say(phrase)
        self.assertEqual(p["status"], "open")
        self.cp.return_value = {}
        self.assertFalse((await self.say("我选 C"))["ok"])
        self.assertFalse(self.studio.writes)
        self.assertEqual(p["status"], "failed")
        self.assertFalse((await self.va._tool_dispatch({"instruction": "制作一个关卡", "user_confirmed": True}, "ui"))["ok"])
        self.orch.run_turn.assert_not_awaited()

    async def test_wrong_studio_missing_receipt_or_shape_cannot_report_success(self):
        for failure in ("wrong", "blocked", "missing", "tree", "glowing", "assetId"):
            self.studio.connected_studios = [{"id": self.studio.studio_id}]
            p = await self.propose()
            if failure == "wrong":
                self.studio.connected_studios = [{"id": "another"}]
            self.studio.damage = failure
            out = await self.say("我选 C")
            self.assertFalse(out["ok"], failure)
            self.assertIn(p["status"], ("failed", "unverified"))
            self.assertFalse(self.va.status()["activeJobs"])
            if p["status"] == "unverified":
                written = self.studio.writes
                self.assertFalse((await self.say("我选 C"))["ok"])
                self.assertEqual(written, self.studio.writes)
        self.assertEqual(self.me.snapshot_state()["batches"], [])

    async def test_repeated_click_while_checkpoint_pending_creates_one_batch(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def pause(**kwargs):
            entered.set()
            await release.wait()
            return {"id":"cp"}
        self.cp.side_effect = pause
        await self.propose()
        first = asyncio.create_task(self.say("我选 C"))
        await asyncio.wait_for(entered.wait(), 1)
        self.assertIn("正在执行", (await self.say("现在做到哪了"))["spokenSummary"])
        self.assertFalse((await self.say("我选 C"))["ok"])
        release.set()
        self.assertTrue((await first)["ok"])
        self.assertEqual(self.studio.writes, 1)

    async def test_forest_does_not_request_lighting_or_use_external_light_patches(self):
        self.va._read_lighting_safe = AsyncMock(side_effect=AssertionError("unneeded lighting call"))
        result = await self.va._tool_explore_intent({
            "utterance": "打开地图编辑器，在这片地图上变出一片森林", "scope": "object",
            "target_object_id": "unrelated", "custom_options": [{"lightingPatch": {"Brightness": 3}}]
        }, "Live")
        self.assertEqual(result["data"]["proposal"]["brainMode"], "forest")
        self.studio.connected_studios = []
        offline = await self.propose()
        self.assertIn("仅展示", offline["spokenSummary"])
        self.assertFalse((await self.say("选C"))["ok"])
        self.assertFalse(self.studio.writes)

    async def test_explicit_choice_required_and_short_answer_selects_without_writing(self):
        await self.propose()
        self.assertFalse((await self.say("确认执行"))["ok"])
        self.assertTrue((await self.say("C"))["ok"])
        self.assertFalse(self.studio.writes)
        self.assertEqual((await self.say("确认执行"))["data"]["count"], 36)
        result = await self.va._tool_refine_or_commit({"mode":"refine", "tweaks":"再密一点"}, "Live")
        self.assertEqual(result["data"]["count"], 10)

    async def test_stop_during_backup_prevents_writes(self):
        prop = await self.propose()
        async def stop(**kwargs):
            stopped = await self.say("停一下")
            self.assertIn("取消", stopped["spokenSummary"])
            return {"id": "backup"}
        self.cp.side_effect = stop
        self.assertFalse((await self.say("选B"))["ok"])
        self.assertEqual(prop["status"], "cancelled")
        self.assertFalse(self.studio.writes)

    async def test_stop_after_write_reports_pending_verification(self):
        await self.propose()
        execute = self.studio.execute_luau
        messages = []
        async def check(luau, **kw):
            if "local items = " in luau:
                messages.append((await self.say("停一下"))["spokenSummary"])
            return await execute(luau, **kw)
        self.studio.execute_luau = check
        self.assertTrue((await self.say("选B"))["ok"])
        self.assertIn("正在核对", messages[0])
        self.assertTrue((await self.say("撤销"))["ok"])

    async def test_unavailable_and_play_mode_are_not_writable_but_ignore_idle_launcher(self):
        idle = {"id":"idle", "mode":"Unavailable"}
        edit = {"id":self.studio.studio_id,"mode":"Edit"}
        for entries in ([idle], [dict(edit, mode="Play")], [edit, dict(edit, id="second")]):
            self.studio.connected_studios = entries
            await self.propose()
            self.assertFalse((await self.say("我选B"))["ok"])
        self.assertEqual(self.studio.writes, 0)
        self.studio.connected_studios = [idle, edit]
        await self.propose()
        self.assertTrue((await self.say("我选了B"))["ok"])

    async def test_workbench_partial_undo_updates_voice_progress_and_disables_resubmit(self):
        prop = await self.propose()
        await self.say("选C")
        batch = self.me.snapshot_state()["batches"][0]
        edited = batch["objectIds"][0]
        self.studio.objects[edited]["fingerprint"] = "changed"
        result = await self.me.undo_last_batch(self.studio, batch["batchId"], skip_conflicts=True)
        self.assertEqual(prop["status"], "partially_undone")
        self.assertEqual(len(result["removedIds"]), 35)
        self.assertIn("保留 1 棵", (await self.say("现在做到哪了"))["spokenSummary"])
        self.assertFalse(self.va._tune_baselines)
        self.assertFalse((await self.say("我选C"))["ok"])
        self.assertIn(edited, self.studio.objects)

    async def test_switch_away_hides_old_progress(self):
        await self.propose()
        self.assertTrue((await self.say("我选C"))["ok"])
        self.session = "second"
        self.assertIsNone(self.va.status()["activeProposal"])
        self.assertNotIn("36", (await self.say("现在做到哪了"))["spokenSummary"])

    async def test_async_result_uses_assistant_message_and_checks_gate(self):
        for payload, expected in [
            ({}, "failed"), ({"ok":False, "reply":"失败"}, "failed"),
            ({"assistantMessage":{"content":"已尝试"}, "workflow":{"gate":{"passed":False}}}, "failed"),
            ({"assistantMessage":{"content":"已核对桥梁"}, "workflow":{"gate":{"passed":True}}}, "done")
        ]:
            self.orch.run_turn.return_value = payload
            res = await self.va._tool_dispatch({"instruction":"创建桥梁", "user_confirmed": True}, "test")
            await self.va._job_tasks[res["jobId"]]
            job = self.va._jobs[res["jobId"]]
            self.assertEqual(job["status"], expected)
            if expected == "done":
                self.assertIn("桥梁", job["summary"])

    def test_degenerate_regions_and_unknown_assets(self):
        for args in ({"region":[0,0,0,3]}, {"asset_ids":["camp_pine_tree","unknown"]},
                     {"density":0}, {"max_items":-1}, {"min_spacing":-1}):
            plan = self.me.estimate_scatter(**dict({"region":[0,0,50,50], "asset_ids":["camp_pine_tree"]}, **args))
            self.assertFalse(plan["ok"], args)
