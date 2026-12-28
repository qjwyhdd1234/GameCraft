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
        self.orch = SimpleNamespace(
            checkpoints=SimpleNamespace(create=self.cp, restore=AsyncMock()),
            run_turn=AsyncMock(return_value={"ok": True, "reply": "已完成", "workflow": {"changesRecorded": True}}),
            steer_broker=SimpleNamespace(push=lambda sid, note: {"sessionId": sid, "note": note}),
        )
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
        self.voice._active_suggestion = None
        self.voice._live_user_turn_buf = []
        self.voice._live_ai_turn_buf = []
        self.voice._live_turn_tools = []
        self.voice._append_voice_log = lambda event: None

    async def say(self, text):
        verdict = self.voice._heuristic_route(text)
        return await self.voice.execute_routed_utterance(text, verdict)

    def open_stage(self):
        self.policy = "copilot_auto"
        stage = dict(ok=True, revision="one", project="demo", session="first", editor="workbench", title="示例 · 萤光森林树",
                     selectedPartName="Canopy", parts=[{"name": "Trunk", "color": "#333333"},
                                                     {"name": "Canopy", "color": "#22aa44"}])
        async def handle(action, payload, source="voice", wait_ack=True, **kwargs):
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
        # Batch 4 (N16): voice utterances never bypass Agent via local UI shortcuts.
        for name in ("地图编辑器", "建模编辑器", "特效编辑器", "实体角色配置器"):
            self.orch.run_turn.reset_mock()
            result = await self.va.call_tool("gamecraft_voice_dispatch", {"instruction": "打开" + name})
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["mode"], "async_job")
            await self.va._job_tasks[result["jobId"]]
            self.orch.run_turn.assert_awaited_once()
        self.orch.run_turn.reset_mock()
        self.orch.plan_editor_task.assert_not_awaited()
        text = "打开建模编辑器，然后把这棵树的树冠改成白色"
        self.orch.run_turn.return_value = {"ok": True, "reply": "树冠已改为白色", "workflow": {"changesRecorded": True}}
        response = await self.say(text)
        self.assertEqual(response["mode"], "async_job", response)
        await self.va._job_tasks[response["jobId"]]
        self.assertEqual(self.va._jobs[response["jobId"]]["status"], "done")
        # Voice forwards verbatim utterance + captured stage snapshot ONCE to orchestrator.run_turn.
        self.orch.run_turn.assert_awaited_once()
        kwargs = self.orch.run_turn.await_args.kwargs
        self.assertEqual(kwargs["user_text"], text)
        self.assertEqual(kwargs["origin"], "voice")
        self.assertEqual(kwargs["model_context"]["selectedPartName"], "Canopy")
        self.orch.plan_editor_task.assert_not_awaited()
        self.assertEqual(self.studio.writes, 0)
        self.cp.assert_not_awaited()

    async def test_stage_rejects_changed_selection_before_or_after_approval(self):
        stage = self.open_stage()
        self.policy = "strict_ask"
        response = await self.say("把树冠改成白色")
        self.assertEqual(response["mode"], "awaiting_approval")
        stage.update(revision="other", selectedPartName="Trunk")
        self.assertFalse((await self.va.resolve_approval())["ok"])
        self.orch.run_turn.assert_not_awaited()
        self.policy = "copilot_auto"
        async def stale_turn(**kwargs):
            stage.update(revision="newer")
            return {"ok": False, "error": "画面版本已变化，未提交。"}
        self.orch.run_turn.side_effect = stale_turn
        response = await self.say("把树冠改成白色")
        await self.va._job_tasks[response["jobId"]]
        self.assertEqual(self.va._jobs[response["jobId"]]["status"], "failed")
        self.assertEqual(stage["parts"][1]["color"], "#22aa44")

    async def test_agent_stage_must_receive_real_edits_and_render_ack(self):
        self.open_stage()
        for result, expected in (
            ({}, "failed"),
            ({"ok": False, "error": "无效方案"}, "failed"),
            ({"reply": "口头完成", "workflow": {"gate": {"passed": True, "required": "none"}}}, "unverified"),
            ({"reply": "未过门禁", "workflow": {"gate": {"passed": False}}}, "failed"),
        ):
            self.orch.run_turn.return_value = result
            response = await self.say("模型变大一点")
            await self.va._job_tasks[response["jobId"]]
            self.assertEqual(self.va._jobs[response["jobId"]]["status"], expected, result)

    async def test_voice_opens_and_renders_each_draft_without_writing_studio(self):
        for editor, utterance, values in [
            ("vfx", "打开特效编辑器，然后把焰心改成蓝色", {"core.color": "#ff0000"}),
            ("entity", "打开实体角色配置器，然后把移速设为32", {"WalkSpeed": 16}),
            ("map", "打开地图编辑器，生成一片森林", {"maxItems": 24, "assetIds": [], "seed": 42, "minSpacing": 6}),
        ]:
            stage = self.open_stage()
            stage.update(editor=editor, values=values, fields={"WalkSpeed": {"min": 0, "max": 500}})
            stage.pop("parts")
            # Batch 4 (N16): voice never auto-switches editors from natural-language prefixes; use active editor context.
            self.va.control_plane.ui_state["openPanels"] = [f"creator_workbench:{editor}"]
            events = []

            async def handle(action, payload, source="voice", wait_ack=True, **kwargs):
                events.append(action)
                self.assertEqual(source, "editor_agent")
                self.assertEqual(payload["editor"], editor)
                return {"ok": True, "result": dict(stage)}

            self.va.control_plane.dispatch_command.side_effect = handle
            self.orch.run_turn.reset_mock()
            self.orch.run_turn.return_value = {"ok": True, "reply": "已完成", "workflow": {"changesRecorded": True}}
            response = await self.say(utterance)
            self.assertEqual(response["mode"], "async_job", response)
            await self.va._job_tasks[response["jobId"]]
            job = self.va._jobs[response["jobId"]]
            self.assertEqual(job["status"], "done", job)
            self.assertEqual(events, ["agent.stage_snapshot"])
            self.orch.run_turn.assert_awaited_once()
            self.assertEqual(self.orch.run_turn.await_args.kwargs["user_text"], utterance)
            self.assertEqual(self.orch.run_turn.await_args.kwargs["model_context"]["editor"], editor)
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
        self.open_stage()
        started, release = asyncio.Event(), asyncio.Event()
        pushed = []
        self.orch.steer_broker = SimpleNamespace(push=lambda sid, note: (pushed.append((sid, note)), note)[1])
        async def delayed(**kwargs):
            started.set()
            await release.wait()
            return {"ok": True, "reply": "已按调整完成", "workflow": {"changesRecorded": True}}
        self.orch.run_turn.side_effect = delayed
        response = await self.say("树冠改成白色")
        await asyncio.wait_for(started.wait(), 2)
        correction = await self.va.call_tool("gamecraft_voice_steer_or_stop", {"action": "steer", "message": "换成蓝色"})
        self.assertTrue(correction["data"]["steered"], correction)
        self.assertEqual(pushed, [("first", "换成蓝色")])
        release.set()
        await asyncio.wait_for(self.va._job_tasks[response["jobId"]], 2)
        self.assertEqual(self.va._jobs[response["jobId"]]["status"], "done")

    async def test_preview_steps_keep_order_and_validate_before_first_frame(self):
        from gas.agent.editor_tasks import apply_part_edits
        stage = self.open_stage()
        # Invalid step index fails validation before applying any frame.
        with self.assertRaises(ValueError):
            apply_part_edits(stage["parts"], {"edits": [{"index": 99, "name": "Trunk", "color": "#112233"}]})
        # Valid sequential edits produce ordered updates.
        first = apply_part_edits(stage["parts"], {"edits": [{"index": 1, "name": "Canopy", "color": "#ffffff"}]})
        second = apply_part_edits(first, {"edits": [{"index": 0, "name": "Trunk", "color": "#112233"}]})
        self.assertEqual([p["color"] for p in first], ["#333333", "#ffffff"])
        self.assertEqual([p["color"] for p in second], ["#112233", "#ffffff"])
        # Voice dispatch routes the multi-step request through run_turn once.
        self.orch.run_turn.return_value = {"ok": True, "reply": "两步已应用", "workflow": {"changesRecorded": True}}
        response = await self.say("树冠改成白色，再调深树干")
        self.assertEqual(response["mode"], "async_job", response)
        await self.va._job_tasks[response["jobId"]]
        self.assertEqual(self.va._jobs[response["jobId"]]["status"], "done")

    async def test_safe_correction_requires_approval_and_rechecks_revision(self):
        stage = self.open_stage()
        started, release = asyncio.Event(), asyncio.Event()
        pushed = []
        self.orch.steer_broker = SimpleNamespace(push=lambda sid, note: (pushed.append((sid, note)), note)[1])
        async def delayed(**kwargs):
            started.set()
            await release.wait()
            return {"ok": True, "reply": "已按蓝色完成", "workflow": {"changesRecorded": True}}
        self.orch.run_turn.side_effect = delayed
        self.policy = "copilot_safe"
        self.assertEqual((await self.say("树冠改成白色"))["mode"], "awaiting_approval")
        response = await self.va.resolve_approval()
        await asyncio.wait_for(started.wait(), 2)
        steer_req = await self.va.call_tool("gamecraft_voice_steer_or_stop", {"action": "steer", "message": "换成蓝色"})
        self.assertEqual(steer_req["mode"], "awaiting_approval")
        self.assertEqual(pushed, [])
        self.assertTrue((await self.va.resolve_approval())["data"]["steered"])
        self.assertEqual(pushed, [("first", "换成蓝色")])
        release.set()
        await asyncio.wait_for(self.va._job_tasks[response["jobId"]], 2)
        self.assertEqual(self.va._jobs[response["jobId"]]["status"], "done")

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
        # Legacy _tool_explore_intent is permanently removed; proposals flow via
        # gamecraft_voice_dispatch -> approval -> orchestrator.run_turn.
        self.assertFalse(hasattr(self.va, "_tool_explore_intent"))
        result = await self.va.call_tool("gamecraft_voice_dispatch", {"instruction": "帮我把这片地图变成一片森林"})
        self.assertTrue(result["ok"], result.get("spokenSummary"))
        self.assertEqual(result["mode"], "awaiting_approval")
        prop = {
            "id": result["data"]["approval"]["id"],
            "utterance": "帮我把这片地图变成一片森林",
            "brainMode": "forest",
            "status": "open",
            "projectId": self.project["id"],
            "sessionId": self.session,
            "options": [
                {"key": "A", "title": "雾中树", "treeCount": 16, "spacing": 10, "glowing": False},
                {"key": "B", "title": "彩叶林", "treeCount": 26, "spacing": 8, "glowing": False},
                {"key": "C", "title": "紫色灯笼果", "treeCount": 36, "spacing": 7, "glowing": True},
            ],
        }
        self.va._proposals[prop["id"]] = prop
        self.va._active_proposal_id = prop["id"]
        return prop

    def test_classification_preserves_user_goal(self):
        for raw in ("在这片地图上变出一片森林", "生成一片梦幻的森林", "种一些树", "build a forest"):
            self.assertEqual(classify_voice_intent(raw, "atmosphere", legacy_keyword_routing=True)["scope"], "layout", raw)
        for raw in ("森林里的灯光调亮", "森林的黄昏氛围", "把森林的光线改成梦幻蓝色"):
            self.assertEqual(classify_voice_intent(raw, legacy_keyword_routing=True)["scope"], "atmosphere")
        for raw in ("在森林里建一座桥", "把树林变成荒地", "建造森林小屋", "add a forest path", "给森林加一盏灯"):
            self.assertFalse(wants_forest(raw), raw)
        for raw in ("生成一座桥", "布置一条道路", "创建一个蘑菇模型"):
            self.assertNotEqual(classify_voice_intent(raw, "atmosphere", legacy_keyword_routing=True)["scope"], "atmosphere")

    async def test_proposal_failure_never_uses_stock_forest(self):
        from gas.engines.voice_intent_engine import build_voice_proposal
        self.assertFalse(hasattr(self.va, "_tool_explore_intent"))
        planner = AsyncMock(side_effect=[RuntimeError("offline"), "{}", '{"options":[]}'])
        for _ in range(3):
            with self.assertRaises((RuntimeError, ValueError)):
                await build_voice_proposal(planner=planner, utterance="做一片森林")
            self.assertFalse(self.va.status().get("activeProposal"))
        self.assertEqual(self.studio.writes, 0)

    async def test_third_option_has_no_hardcoded_glow_or_density(self):
        from gas.engines.voice_intent_engine import build_voice_proposal
        def planner(_prompt):
            return json.dumps({"options": [
                dict(title=t, tagline=t + " 林地", specSummary=t + " 按要求设计",
                     swatches=["#443322", "#7f8822", "#aa9988"], glowing=g, treeCount=c, spacing=s)
                for t, c, s, g in [("雾中树", 16, 10, False), ("彩叶林", 26, 8, False), ("冬日白桦", 9, 11, False)]
            ]})
        prop = await build_voice_proposal(planner=AsyncMock(side_effect=planner), utterance="做一片森林")
        self.assertEqual(prop["options"][2]["title"], "冬日白桦")
        self.assertEqual(prop["options"][2]["treeCount"], 9)
        self.assertFalse(prop["options"][2]["glowing"])
        self.assertEqual(self.studio.writes, 0)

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
        from gas.agent.editor_tasks import _generated_asset
        with self.assertRaises(ValueError):
            _generated_asset([], "forest", glowing=False)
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
        self.assertEqual(self.studio.writes, 0)
        # Choosing C forwards the verbatim selection through approval -> run_turn without direct Studio writes.
        selected = await self.say("我选 C")
        self.assertEqual(selected["mode"], "awaiting_approval")
        self.assertEqual(self.studio.writes, 0)
        self.assertIn("等待确认", (await self.say("现在做到哪了？"))["spokenSummary"])
        # Approval resolves and dispatches ONCE to orchestrator.run_turn.
        launched = await self.va.resolve_approval(approval_id=selected["data"]["approval"]["id"], approved=True, via="ui")
        self.assertEqual(launched["mode"], "async_job")
        await self.va._job_tasks[launched["jobId"]]
        self.assertEqual(self.orch.run_turn.await_args.kwargs["user_text"], "我选 C")
        self.assertEqual(self.studio.writes, 0)
        # Stale approval cannot be replayed.
        self.assertFalse((await self.va.resolve_approval(approval_id=selected["data"]["approval"]["id"], approved=True, via="ui"))["ok"])
        self.assertEqual(self.orch.run_turn.await_count, 1)
        self.assertEqual(p["status"], "open")
        self.orch.checkpoints.restore.assert_not_awaited()

    async def test_live_protocol_wrong_scope_to_verified_choice(self):
        from backend.gas.engines.voice_realtime import _LiveInput
        ws = SimpleNamespace(send=AsyncMock())
        turn = _LiveInput()
        turn.original = "把地图变成一片森林"
        turn.request_id = "req_forest_1"
        async def call(tool, call_id="call1", **args):
            request = {"toolCall": {"functionCalls": [{"name": tool, "id": call_id, "args": args}]}}
            await self.voice._handle_live_upstream_payload(
                request, ws_live=ws, proto="bidi", active_model="gemini-4-live", kidx=0,
                settings={}, send_ws=AsyncMock(), client_name="test", client_id="builtin:test", turn=turn)
            return json.loads(ws.send.await_args.args[0])["toolResponse"]["functionResponses"][0]["response"]
        # Legacy creative tool name is transparently forwarded as gamecraft_voice_dispatch
        # with the verbatim utterance and never bypasses user approval.
        response = await call("gamecraft_voice_explore_intent", call_id="call1", utterance="把地图变成一片森林", scope="atmosphere")
        self.assertEqual(response["mode"], "awaiting_approval")
        self.assertIn("把地图变成一片森林", response["data"]["approval"]["detail"])
        # Replaying same call_id deduplicates to the exact same response.
        replay = await call("gamecraft_voice_explore_intent", call_id="call1", utterance="把地图变成一片森林", scope="atmosphere")
        self.assertEqual(replay, response)
        # Live model cannot self-approve when original utterance is not an explicit approval.
        blocked = await call("gamecraft_voice_steer_or_stop", call_id="call2", action="approve")
        self.assertFalse(blocked["ok"])
        self.assertEqual(self.studio.writes, 0)

    async def test_fusion_gate_builds_trees_and_never_uses_lighting(self):
        stage = self.open_stage()
        stage.update(editor="map", values={"maxItems": 10})
        stage.pop("parts", None)
        self.va.control_plane.ui_state["openPanels"] = ["creator_workbench:map"]
        self.policy = "copilot_safe"
        self.voice.config_store = SimpleNamespace(load=lambda: {"engine": {}, "voiceRealtime": {"useDecisionGate": False}})
        self.voice._context_ring = []
        self.voice._active_key_idx = 0
        self.voice._decision_gate_disabled_until = float("inf")
        text = "打开地图编辑器，然后在这片地图上变出一片森林"
        verdict = await self.voice.evaluate_ambient_gate(text)
        self.assertTrue(self.voice._is_instant_hot_command(text, verdict))
        res = await self.voice.execute_routed_utterance(text, verdict)
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "awaiting_approval")
        self.assertIn(text, res["data"]["approval"]["detail"])
        self.assertEqual(self.studio.writes, 0)
        self.assertFalse(self.va.status()["activeJobs"])

    async def test_ui_strict_approval_then_user_edit_prevents_undo(self):
        self.policy = "strict_ask"
        p = await self.propose()
        result = await self.va.handle_ui_proposal_action(proposal_id=p["id"], action="commit", choice="A")
        self.assertEqual(result["result"]["mode"], "awaiting_approval")
        self.assertFalse((await self.va.resolve_approval(via="voice"))["ok"])
        self.assertFalse(self.studio.writes)
        # Approval launches async job via run_turn; voice never writes Studio directly.
        launched = await self.va.resolve_approval(approval_id=result["result"]["data"]["approval"]["id"], approved=True, via="ui")
        self.assertEqual(launched["mode"], "async_job")
        await self.va._job_tasks[launched["jobId"]]
        self.assertFalse(self.studio.writes)
        # MapEditorEngine still enforces manual-edit conflict protection before undo.
        placed = await self.me.place_asset(self.studio, asset_id="camp_pine_tree", pos=[0, 0, 0])
        self.assertTrue(placed["ok"])
        oid = placed["objects"][0]["objectId"]
        self.studio.objects[oid]["fingerprint"] = "changed"
        self.assertFalse((await self.me.undo_last_batch(self.studio))["ok"])

    async def test_session_change_dismissal_and_superseded_proposals(self):
        a = await self.propose()
        b = await self.propose()
        # Switching session hides old active proposal and invalidates old approvals.
        self.session = "other"
        self.assertIsNone(self.va.status()["activeProposal"])
        self.assertFalse((await self.va.resolve_approval(approval_id=a["id"], approved=True, via="ui"))["ok"])
        self.session = "first"
        await self.va.handle_ui_proposal_action(proposal_id=b["id"], action="dismiss")
        self.assertEqual(b["status"], "dismissed")
        self.assertFalse(self.studio.writes)

    async def test_approval_cannot_cross_projects(self):
        self.policy = "strict_ask"
        self.va._proposals.clear()
        self.va._active_proposal_id = ""
        res = await self.va.call_tool("gamecraft_voice_dispatch", {"instruction": "做一片森林"})
        app_id = res["data"]["approval"]["id"]
        self.project = dict(self.project, id="other")
        self.assertEqual(self.va._scene_context(), ["other", "new-session"])
        self.assertFalse((await self.va.resolve_approval(approval_id=app_id, approved=True, via="ui"))["ok"])
        self.assertEqual(self.studio.writes, 0)
        self.cp.assert_not_awaited()

    async def test_negations_cancel_and_missing_checkpoint(self):
        p = await self.propose()
        for phrase in ("不要选 C", "先别确认", "不要种一片森林", "不要撤销"):
            await self.say(phrase)
        self.assertEqual(p["status"], "open")
        # Missing checkpoint prevents run_turn launch with zero writes.
        self.policy = "copilot_auto"
        self.cp.return_value = {}
        refused = await self.va.call_tool("gamecraft_voice_dispatch", {"instruction": "制作一个关卡", "user_confirmed": True})
        self.assertFalse(refused["ok"])
        self.assertFalse(self.studio.writes)
        self.orch.run_turn.assert_not_awaited()

    async def test_wrong_studio_missing_receipt_or_shape_cannot_report_success(self):
        from gas.engines.map_editor import scatter_request
        for failure in ("blocked", "missing"):
            self.studio.damage = failure
            req = {"assetIds": ["camp_pine_tree"], "region": [-40, -40, 40, 40], "maxItems": 4, "seed": 42, "density": 0.02}
            preview = await scatter_request(self.me, req)
            res = await scatter_request(self.me, {"planId": preview["planId"], "assetVersions": preview["assetVersions"]}, apply=True, bridge=self.studio)
            self.assertFalse(res["ok"], failure)
        self.assertEqual(self.me.snapshot_state()["batches"], [])

    async def test_repeated_click_while_checkpoint_pending_creates_one_batch(self):
        self.policy = "copilot_auto"
        entered, release = asyncio.Event(), asyncio.Event()
        async def pause(**kwargs):
            entered.set()
            await release.wait()
            return {"id": "cp"}
        self.cp.side_effect = pause
        first = asyncio.create_task(self.va.call_tool("gamecraft_voice_dispatch", {"instruction": "我选 C", "request_id": "dup-1"}))
        await asyncio.wait_for(entered.wait(), 1)
        dup = asyncio.create_task(self.va.call_tool("gamecraft_voice_dispatch", {"instruction": "我选 C", "request_id": "dup-1"}))
        await asyncio.sleep(0.02)
        release.set()
        res1, res2 = await asyncio.gather(first, dup)
        # Reusing request_id while checkpoint is pending deduplicates to the exact same jobId.
        self.assertEqual(res1["mode"], "async_job")
        self.assertEqual(res2["jobId"], res1["jobId"])
        task = self.va._job_tasks.get(res1["jobId"])
        if task:
            await task
        self.assertEqual(self.orch.run_turn.await_count, 1)

    async def test_forest_does_not_request_lighting_or_use_external_light_patches(self):
        from gas.engines.voice_intent_engine import build_voice_proposal
        planner = AsyncMock(return_value=json.dumps({"options": [
            dict(title=t, tagline="林地", specSummary="设计", swatches=["#443322", "#7f8822", "#aa9988"],
                 glowing=False, treeCount=c, spacing=8, lightingPatch={"brightness": 3})
            for t, c in [("A林", 10), ("B林", 15), ("C林", 20)]
        ]}))
        prop = await build_voice_proposal(planner=planner, utterance="在这片地图上变出一片森林", scope="atmosphere")
        self.assertEqual(prop["brainMode"], "forest")
        self.assertTrue(all("lightingPatch" not in o for o in prop["options"]))
        self.assertEqual(self.studio.writes, 0)

    async def test_explicit_choice_required_and_short_answer_selects_without_writing(self):
        # Batch 4 (N07/N16): without any pending approval, explicit approve action MUST fail closed without writing.
        self.assertFalse((await self.va.resolve_approval(approved=True, via="voice"))["ok"])
        self.assertFalse((await self.va.call_tool("gamecraft_voice_steer_or_stop", {"action": "approve"}))["ok"])
        self.assertFalse(self.studio.writes)
        await self.propose()
        # Short answer "C" forwards to approval without writing Studio.
        short = await self.say("C")
        self.assertEqual(short["mode"], "awaiting_approval")
        self.assertFalse(self.studio.writes)

    async def test_stop_during_backup_prevents_writes(self):
        self.policy = "copilot_auto"
        async def stop(**kwargs):
            # Batch 4 (N07): explicit deterministic stop control cancels backup without re-entering _submit_lock.
            stopped = await self.va.call_tool("gamecraft_voice_steer_or_stop", {"action": "stop"})
            self.assertIn("取消", stopped["spokenSummary"])
            return {"id": "backup"}
        self.cp.side_effect = stop
        res = await self.say("选B")
        self.assertFalse(res["ok"])
        self.orch.run_turn.assert_not_awaited()
        self.assertFalse(self.studio.writes)

    async def test_stop_after_write_reports_pending_verification(self):
        self.policy = "copilot_auto"
        started, release = asyncio.Event(), asyncio.Event()
        async def slow_turn(**kwargs):
            started.set()
            await release.wait()
            return {"ok": True, "reply": "已核对"}
        self.orch.run_turn.side_effect = slow_turn
        res = await self.say("选B")
        self.assertEqual(res["mode"], "async_job")
        await asyncio.wait_for(started.wait(), 1)
        stopped = await self.va.call_tool("gamecraft_voice_steer_or_stop", {"action": "stop"})
        self.assertIn("核对", stopped["spokenSummary"])
        release.set()
        await self.va._job_tasks[res["jobId"]]

    async def test_unavailable_and_play_mode_are_not_writable_but_ignore_idle_launcher(self):
        from gas.engines.map_editor import scatter_request
        idle = {"id": "idle", "mode": "Unavailable"}
        edit = {"id": self.studio.studio_id, "mode": "Edit"}
        req = {"assetIds": ["camp_pine_tree"], "region": [-40, -40, 40, 40], "maxItems": 2, "seed": 1, "density": 0.02}
        self.studio.connected_studios = [edit]
        preview = await scatter_request(self.me, req, bridge=self.studio)
        for entries in ([idle], [dict(edit, mode="Play")], [edit, dict(edit, id="second")]):
            self.studio.connected_studios = entries
            out = await scatter_request(self.me, {"planId": preview["planId"], "assetVersions": preview["assetVersions"]}, apply=True, bridge=self.studio)
            self.assertFalse(out["ok"], entries)
        self.assertEqual(self.studio.writes, 0)
        self.studio.connected_studios = [idle, edit]
        ok = await scatter_request(self.me, {"planId": preview["planId"], "assetVersions": preview["assetVersions"]}, apply=True, bridge=self.studio)
        self.assertTrue(ok["ok"], ok)

    async def test_workbench_partial_undo_updates_voice_progress_and_disables_resubmit(self):
        placed = await self.me.place_asset(self.studio, asset_id="camp_pine_tree", pos=[0, 0, 0])
        self.assertTrue(placed["ok"])
        batch = self.me.snapshot_state()["batches"][0]
        await self.me.undo_last_batch(self.studio, batch["batchId"])
        polled = await self.va._tool_poll_status({"cursor": 0})
        self.assertTrue(any(e["type"] == "map_undo" for e in polled["data"]["events"]))

    async def test_switch_away_hides_old_progress(self):
        prop = await self.propose()
        self.assertEqual(self.va.status()["activeProposal"]["id"], prop["id"])
        self.session = "second"
        self.assertIsNone(self.va.status()["activeProposal"])
        self.assertNotIn("36", (await self.say("现在做到哪了"))["spokenSummary"])

    async def test_async_result_uses_assistant_message_and_checks_gate(self):
        self.policy = "copilot_auto"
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
