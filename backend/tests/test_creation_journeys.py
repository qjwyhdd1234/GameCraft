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


def generated_parts():
    return [
        dict(name="Trunk", shape="cylinder", size=[1,4,1], pos=[0,2,0], color="#57340b"),
        dict(name="Crown", shape="ball", size=[3,3,3], pos=[0,4,0], color="#056413"),
        dict(name="Glow", shape="ball", size=[1,1,1], pos=[1,4,1], color="#ffe101"),
    ]


class GardenStudio(_FakeRobloxCampStudioBridge):
    writes = 0
    damage = ""

    async def execute_luau(self, luau, studio_id=None, timeout=16.0):
        if "local assetDefs = HttpService:JSONDecode(" in luau or "local items = HttpService:JSONDecode(" in luau:
            self.writes += 1
            if self.damage == "blocked":
                return {"ok": True, "placed": [], "blocked": 36}
            result = await super().execute_luau(luau, studio_id, timeout)
            if "local assetDefs = HttpService:JSONDecode(" in luau:
                defs = json.loads(json.loads(re.search(r'local assetDefs = HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)[1]))
                insts = json.loads(json.loads(re.search(r'local instances = HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)[1]))
                items = [{**dict(defs.get(str(inst.get("defKey") or "")) or {}), **inst} for inst in insts]
            else:
                items = json.loads(json.loads(re.search(r'local items = HttpService:JSONDecode\(("(?:[^"\\]|\\.)*")\)', luau)[1]))
            for item in items:
                parts = {p["name"]: p for p in item.get("parts", [])}
                self.objects[item["objectId"]].update(tree={"Trunk","Crown"} <= parts.keys(),
                    glowing=parts.get("Glow", {}).get("material") == "Neon", fingerprint="tree")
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
        def plan(session, prompt):
            request = json.loads(prompt.splitlines()[-1])
            if request.get("task") == "propose":
                return json.dumps({"options": [
                    dict(title=title, tagline=title+" 林地", specSummary=title+" 按要求设计",
                         swatches=["#443322","#7f8822","#aa9988"], glowing=glow, treeCount=count, spacing=spacing)
                    for title, count, spacing, glow in [
                        ("雾中树",16,10,False), ("彩叶林",26,8,False), ("紫色灯笼果",36,7,True)]]})
            option = request["option"]
            return json.dumps({"parts": generated_parts()[:3 if option["glowing"] else 2], "choice": option["key"], "maxItems": 10 if request["补种"] else option["treeCount"],
                               "minSpacing": 6 if request["补种"] else option["spacing"]})
        self.orch.plan_editor_task = AsyncMock(side_effect=plan)
        with patch.object(adapter, "APP_DATA_DIR", self.root):
            self.va = adapter.VoiceAdapterEngine(db=db, config_store=cfg, studio_bridge=self.studio,
                                                 orchestrator=self.orch, broadcast=AsyncMock(),
                                                 get_active_session=lambda: self.session)
        self.me = self.va.map_editor = MapEditorEngine(self.root)
        self.me.on_undo = self.va.reconcile_map_undo
        self.voice = VoiceRealtimeEngine.__new__(VoiceRealtimeEngine)
        self.voice.voice_adapter = self.va
        self.voice._live_user_turn_buf = []
        self.voice._live_ai_turn_buf = []
        self.voice._live_turn_tools = []
        self.voice._append_voice_log = lambda event: None

    async def say(self, text):
        verdict = self.voice._heuristic_route(text)
        return await self.voice.execute_routed_utterance(text, verdict)

    def open_stage(self):
        self.policy = "copilot_auto"
        stage = dict(ok=True, revision="one", project="demo", session="first", title="示例 · 萤光森林树",
                     selectedPartName="Canopy", parts=[{"name": "Trunk", "color": "#333333"},
                                                     {"name": "Canopy", "color": "#22aa44"}])
        async def handle(action, payload, source, wait_ack):
            self.assertTrue(wait_ack)
            if action.startswith("ui."):
                self.assertEqual(source, "voice")
                return {"ok": True, "result": {"ok": True}}
            self.assertEqual(source, "editor_agent")
            if action == "agent.stage_apply":
                if payload["revision"] != stage["revision"]:
                    return {"ok": False, "error": "stale"}
                stage.update(revision="two", parts=payload["parts"])
            else:
                self.assertEqual(action, "agent.stage_snapshot")
            return {"ok": True, "result": dict(stage)}
        self.va.control_plane = SimpleNamespace(ui_state={"openPanels": ["creator_workbench:workbench"]},
                                                dispatch_command=AsyncMock(side_effect=handle))
        self.orch.plan_editor_task = AsyncMock(return_value='{"edits":[{"index":1,"name":"Canopy","color":"#ffffff"}]}')
        return stage

    async def test_stage_agent_uses_visible_parts_only_and_keeps_ui_separate(self):
        stage = self.open_stage()
        self.assertTrue((await self.say("打开建模编辑器"))["ok"])
        for name in ("地图编辑器", "建模编辑器", "特效编辑器", "实体角色配置器"):
            result = await self.va.call_tool("gamecraft_voice_dispatch", {"instruction": "打开" + name})
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["mode"], "sync")
        self.orch.plan_editor_task.assert_not_awaited()
        text = "打开建模编辑器，然后把这棵树的树冠改成白色"
        response = await self.say(text)
        self.assertEqual(response["mode"], "async_job", response)
        await self.va._job_tasks[response["jobId"]]
        self.assertEqual(self.va._jobs[response["jobId"]]["status"], "done")
        self.assertEqual([part["color"] for part in stage["parts"]], ["#333333", "#ffffff"])
        prompt = self.orch.plan_editor_task.await_args.args[1]
        self.assertIn(text, prompt)
        self.assertIn('"selectedPartName": "Canopy"', prompt)
        self.orch.run_turn.assert_not_awaited()
        self.assertEqual(self.studio.writes, 0)
        self.cp.assert_not_awaited()

    async def test_stage_rejects_changed_selection_before_or_after_approval(self):
        stage = self.open_stage()
        self.policy = "strict_ask"
        response = await self.say("把树冠改成白色")
        self.assertEqual(response["mode"], "awaiting_approval")
        stage.update(revision="other", selectedPartName="Trunk")
        self.assertFalse((await self.va.resolve_approval())["ok"])
        self.orch.plan_editor_task.assert_not_awaited()
        self.policy = "copilot_auto"
        async def late(session, prompt):
            stage.update(revision="newer")
            return '{"edits":[{"index":1,"name":"Canopy","color":"#ffffff"}]}'
        self.orch.plan_editor_task.side_effect = late
        response = await self.say("把树冠改成白色")
        await self.va._job_tasks[response["jobId"]]
        self.assertEqual(self.va._jobs[response["jobId"]]["status"], "failed")
        self.assertEqual(stage["parts"][1]["color"], "#22aa44")

    async def test_agent_stage_must_receive_real_edits_and_render_ack(self):
        stage = self.open_stage()
        for plan in ("马上就做", '{"edits":[]}', '{"edits":[{"index":0,"name":"Canopy","remove":true}]}',
                     '{"edits":[{"index":0,"name":"Trunk","size":[1,-1,1]}]}',
                     '{"edits":[{"index":1,"name":"Canopy","color":"#22aa44"}]}'):
            self.orch.plan_editor_task.return_value = plan
            response = await self.say("模型变大一点")
            await self.va._job_tasks[response["jobId"]]
            self.assertEqual(self.va._jobs[response["jobId"]]["status"], "failed", plan)
            self.assertEqual(stage["revision"], "one")
        self.orch.plan_editor_task.return_value = '{"edits":[{"index":1,"name":"Canopy","color":"#ffffff"}]}'
        self.va.control_plane.dispatch_command.side_effect = [dict(ok=True, result=stage)] * 2 + [dict(ok=True, result={"ok": True})]
        response = await self.say("把树冠改成白色")
        await self.va._job_tasks[response["jobId"]]
        self.assertNotEqual(self.va._jobs[response["jobId"]]["status"], "done")

    async def test_voice_opens_and_renders_each_draft_without_writing_studio(self):
        for editor, utterance, values, patch in [
            ("vfx", "打开特效编辑器，然后把焰心改成蓝色", {"core.color": "#ff0000"}, {"core.color": "#0000ff"}),
            ("entity", "打开实体角色配置器，然后把移速设为32", {"WalkSpeed": 16}, {"WalkSpeed": 32}),
            ("map", "打开地图编辑器，生成一片森林", {"maxItems": 24, "assetIds": [],
                                             "seed": 42, "minSpacing": 6}, {"maxItems": 12}),
        ]:
            stage = self.open_stage()
            stage.update(editor=editor, values=values, fields={"WalkSpeed": {"min": 0, "max": 500}})
            stage.pop("parts")
            events = []

            async def handle(action, payload, source, wait_ack):
                events.append(action)
                if action == "ui.toggle_panel":
                    self.assertEqual(payload["tab"], editor)
                    return {"ok": True, "result": {"ok": True}}
                self.assertEqual(source, "editor_agent")
                self.assertEqual(payload["editor"], editor)
                if action == "agent.stage_apply":
                    self.assertEqual(payload["revision"], stage["revision"])
                    stage.update(payload)
                    stage["revision"] = "two"
                return {"ok": True, "result": dict(stage)}

            self.va.control_plane.dispatch_command.side_effect = handle
            self.orch.plan_editor_task.return_value = json.dumps(
                {"patch": patch, "parts": generated_parts()} if editor == "map" else {"patch": patch})
            response = await self.say(utterance)
            self.assertEqual(response["mode"], "async_job", response)
            await self.va._job_tasks[response["jobId"]]
            job = self.va._jobs[response["jobId"]]
            self.assertEqual(job["status"], "done", job)
            self.assertEqual(events, ["ui.toggle_panel", "agent.stage_snapshot", "agent.stage_snapshot", "agent.stage_apply"])
            if editor == "map":
                patch["assetIds"] = [stage["placements"][0]["assetId"]]
                self.assertTrue(patch["assetIds"][0].startswith("generated_"))
                self.assertEqual(stage["placements"][0]["parts"], generated_parts())
            self.assertEqual(stage["values"], {**values, **patch})
            if editor == "map":
                self.assertEqual(len(stage["placements"]), 12)
            self.orch.run_turn.assert_not_awaited()
            self.assertEqual(self.studio.writes, 0)

    async def test_changed_layout_must_not_be_sent_to_studio(self):
        from backend.gas.engines.map_editor import scatter_request

        request = {"assetIds":["camp_pine_tree"], "region": [-40, -40, 40, 40], "maxItems": 8, "seed": 42, "density": 0.02}
        preview = await scatter_request(self.me, request)
        self.assertEqual(len(preview["placements"]), 8)
        request.update(expectedPlacements=preview["placements"], seed=99)
        result = await scatter_request(self.me, request, apply=True, bridge=self.studio)
        self.assertFalse(result["ok"])
        self.assertEqual(self.studio.writes, 0)

    async def test_mid_plan_correction_displaces_old_result(self):
        stage = self.open_stage()
        started, release = asyncio.Event(), asyncio.Event()
        async def delayed(session, prompt):
            if not started.is_set():
                started.set()
                await release.wait()
                return '{"edits":[{"index":1,"name":"Canopy","color":"#ffffff"}]}'
            self.assertIn("换成蓝色", prompt)
            return '{"edits":[{"index":1,"name":"Canopy","color":"#0000ff"}]}'
        self.orch.plan_editor_task.side_effect = delayed
        response = await self.say("树冠改成白色")
        await asyncio.wait_for(started.wait(), 2)
        correction = await self.say("换成蓝色")
        self.assertTrue(correction["data"]["steered"], correction)
        await asyncio.wait_for(self.va._job_tasks[response["jobId"]], 2)
        self.assertEqual(stage["parts"][1]["color"], "#0000ff")
        self.assertEqual(sum(call.args[0] == "agent.stage_apply" for call in
                             self.va.control_plane.dispatch_command.await_args_list), 1)

    async def test_preview_steps_keep_order_and_validate_before_first_frame(self):
        stage = self.open_stage()
        frames = []
        original = self.va.control_plane.dispatch_command.side_effect

        async def record(action, payload, source, wait_ack):
            response = await original(action, payload, source, wait_ack)
            if action == "agent.stage_apply":
                frames.append(stage["parts"])
                stage["revision"] = str(len(frames))
                response["result"] = dict(stage)
            return response

        self.va.control_plane.dispatch_command.side_effect = record
        first = {"edits": [{"index": 1, "name": "Canopy", "color": "#ffffff"}]}
        for index in (99, 0):
            second = {"edits": [{"index": index, "name": "Trunk", "color": "#112233"}]}
            self.orch.plan_editor_task.return_value = json.dumps({"steps": [first, second]})
            response = await self.say("树冠改成白色，再调深树干")
            await self.va._job_tasks[response["jobId"]]
            if index == 99:
                self.assertEqual(frames, [])
        self.assertEqual([[part["color"] for part in frame] for frame in frames],
                         [["#333333", "#ffffff"], ["#112233", "#ffffff"]])

    async def test_safe_correction_requires_approval_and_rechecks_revision(self):
        stage = self.open_stage()
        started = asyncio.Event()
        async def delayed(session, prompt):
            if not started.is_set():
                started.set()
                await asyncio.Event().wait()
            return '{"edits":[{"index":1,"name":"Canopy","color":"#0000ff"}]}'
        self.orch.plan_editor_task.side_effect = delayed
        self.policy = "copilot_safe"
        self.assertEqual((await self.say("树冠改成白色"))["mode"], "awaiting_approval")
        response = await self.va.resolve_approval()
        await asyncio.wait_for(started.wait(), 2)
        self.assertEqual((await self.say("换成蓝色"))["mode"], "awaiting_approval")
        self.assertEqual(self.orch.plan_editor_task.await_count, 1)
        self.assertTrue((await self.va.resolve_approval())["data"]["steered"])
        await asyncio.wait_for(self.va._job_tasks[response["jobId"]], 2)
        self.assertEqual(stage["parts"][1]["color"], "#0000ff")

    async def test_code_routes_to_background_even_while_modeling(self):
        self.open_stage()
        text = "写一个控制这棵树摇摆的脚本"
        self.orch.run_turn.return_value = {"reply": "脚本已修改", "workflow": {"changesRecorded": True}}
        response = await self.say(text)
        await self.va._job_tasks[response["jobId"]]
        self.assertEqual(self.orch.run_turn.await_args.kwargs["user_text"], text)
        self.assertEqual(self.orch.run_turn.await_args.kwargs["mode"], "agent")
        self.orch.plan_editor_task.assert_not_awaited()

    async def test_voice_tools_cannot_inject_stage_writes_or_approve_themselves(self):
        self.open_stage()
        self.policy = "copilot_safe"
        for alias in ("gamecraft_voice_control_ui", "mycraft_voice_control_ui", "gamecraft_app_control"):
            for action in ("model_edit_part", "model_set_parts", "apply_to_live", "entity_draft_patch", "model_scale"):
                response = await self.va.call_tool(alias, {"action": "ui.workbench_action", "payload": {"action": action}})
                self.assertFalse(response["ok"])
            self.assertFalse((await self.va.call_tool(alias, {"action": "agent.stage_apply"}))["ok"])
        self.va.control_plane.dispatch_command.assert_not_awaited()
        response = await self.va.call_tool("gamecraft_voice_dispatch", {"instruction": "修改树冠", "user_confirmed": True})
        self.assertEqual(response["mode"], "awaiting_approval")
        self.assertNotIn("_stage", self.va.status()["pendingApprovals"][0])
        self.assertFalse((await self.va.resolve_approval(approval_id="stale"))["ok"])
        self.assertIn("等待确认", (await self.say("现在做到哪了？"))["spokenSummary"])
        self.orch.plan_editor_task.assert_not_awaited()
        tools, prompt = self.voice._build_live_tools_and_prompt()
        self.assertIn("gamecraft_voice_dispatch", prompt)
        for forbidden in ("model_edit_part", "gamecraft_voice_tune_live", "gamecraft_voice_evolve", "apply_to_live"):
            self.assertNotIn(forbidden, json.dumps(tools) + prompt)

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

    async def test_proposal_failure_never_uses_stock_forest(self):
        self.orch.plan_editor_task.side_effect = [RuntimeError("offline"), "{}", '{"options":[]}']
        for _ in range(3):
            response = await self.va._tool_explore_intent({"utterance":"做一片森林"}, "Live")
            self.assertFalse(response["ok"])
            self.assertFalse(self.va.status().get("activeProposal"))
        self.assertEqual(self.studio.writes, 0)

    async def test_third_option_has_no_hardcoded_glow_or_density(self):
        original = self.orch.plan_editor_task.side_effect
        def planner(session, prompt):
            data = json.loads(original(session, prompt))
            if "options" in data:
                data["options"][2].update(title="冬日白桦", glowing=False, treeCount=9, spacing=11)
            return json.dumps(data)
        self.orch.plan_editor_task.side_effect = planner
        prop = await self.propose()
        self.assertEqual(prop["options"][2]["title"], "冬日白桦")
        result = await self.say("我选 C")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["count"], 9)
        self.assertFalse(any(o.get("glowing") for o in self.studio.objects.values()))

    async def test_proposal_scope_and_model_only_lighting(self):
        from gas.engines.voice_intent_engine import build_voice_proposal, compile_proposal_to_spec
        opts = [dict(title=str(i), tagline="动作", specSummary="制作", swatches=["#111111"]*3,
                     lightingPatch={"brightness":i}) for i in range(1,4)]
        planner = AsyncMock(return_value=json.dumps({"options":opts}))
        p = await build_voice_proposal(planner=planner, utterance="把灯光调亮", scope="atmosphere")
        self.assertEqual(compile_proposal_to_spec(p, "B")["lightingPatch"], {"brightness":2})
        with self.assertRaises(ValueError):
            compile_proposal_to_spec(p, "Z")
        opts[1]["lightingPatch"] = {"brightness":200}
        planner.return_value = json.dumps({"options":opts})
        with self.assertRaises(ValueError):
            await build_voice_proposal(planner=planner, utterance="把灯光调亮", scope="atmosphere")
        p = await build_voice_proposal(planner=planner, utterance="设计一个木屋模型", scope="visual_asset")
        self.assertTrue(all("lightingPatch" not in opt for opt in p["options"]))

    def test_new_vfx_layers_require_complete_model_parameters(self):
        from gas.agent.editor_tasks import _checked_values
        state = {"values":{"core.enabled":False, "core.color":"#ff9022", "core.intensity":1.0}}
        for patch in ({"core.enabled":True}, {"core.color":"#117799"}):
            with self.assertRaises(ValueError):
                _checked_values("vfx", state, patch)
        patch = {"core.enabled":True, "core.color":"#117799", "core.intensity":1.5}
        self.assertEqual(_checked_values("vfx", state, patch), patch)

    async def test_no_implicit_forest_when_model_only_returns_numbers(self):
        await self.propose()
        self.orch.plan_editor_task.side_effect = None
        self.orch.plan_editor_task.return_value = json.dumps({"choice":"C","maxItems":36,"minSpacing":7})
        self.assertFalse((await self.say("我选 C"))["ok"])
        self.assertEqual(self.studio.writes, 0)

    async def test_generated_map_preview_roundtrip(self):
        from gas.agent.editor_tasks import _compile
        from gas.engines.map_editor import scatter_request
        state = {"values": {"assetIds": [], "maxItems": 3, "minSpacing": 6, "seed": 11}, "assets": {}}
        first = _compile("map", state, {"parts":generated_parts(), "patch":{}}, self.me)
        update = _compile("map", {**state, **first}, {"patch":{"maxItems":4}}, self.me)
        spec = {**update["values"], "generatedParts": generated_parts(), "region":[-40,-40,40,40], "density":0.02}
        preview = await scatter_request(self.me, spec, bridge=self.studio)
        self.assertEqual(preview["placements"], update["placements"])
        self.assertFalse((await scatter_request(self.me, {**spec, "generatedParts":generated_parts()[:2]}))["ok"])
        self.assertEqual(self.studio.writes, 0)
        result = await scatter_request(self.me, {"planId":preview["planId"], "assetVersions":preview["assetVersions"]},
                                       apply=True, bridge=self.studio)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["count"], 4)
        self.assertEqual(self.studio.writes, 1)

    async def test_live_wrong_scope_choose_c_ask_progress_densify_and_undo_twice(self):
        p = await self.propose()
        self.assertTrue((await self.say("预览 C"))["ok"])
        self.assertEqual(self.studio.writes, 0)
        selected = await self.say("我选 C")
        self.assertTrue(selected["ok"], selected.get("spokenSummary"))
        self.assertEqual(p["status"], "committed")
        self.assertEqual(p["selectedKey"], "C")
        self.assertEqual(p["treeCount"], 36)
        self.assertEqual(self.orch.plan_editor_task.await_count, 2)
        request = json.loads(self.orch.plan_editor_task.await_args.args[1].splitlines()[-1])
        self.assertEqual(request["option"]["title"], "紫色灯笼果")
        self.assertEqual(request["instruction"], p["utterance"])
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
            ({"assistantMessage":{"content":"我现在开始做。"}, "workflow":{"gate":{"passed":True,"required":"none"}}}, "unverified"),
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
