"""Regression coverage for local chat -> editable draft and CLI gate selection."""
import asyncio
import math
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.tests.test_r2_10_modeling_delivery_and_fast_tree import _make_minimal_glb
from gas.agent.basic_models import model_subject
from gas.agent.creator_workbench_tools import workbench_service
from gas.agent.domain_workflows import classify_workflow_domain
from gas.agent.orchestrator import AgentOrchestrator, discover_turn_model_deliverable
from gas.agent.tools import LocalToolExecutor
from gas.agent.workflow import detect_cli_mutations, infer_delivery_target, infer_verification_contract
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager
from backend.tests.legacy_tree_fixture import _segment_part


class ModelChat(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.root = self.data / "project"
        self.root.mkdir()
        self.enterContext(patch("gas.config.APP_DATA_DIR", self.data))
        self.enterContext(patch("gas.agent.orchestrator.record_turn_diagnostic"))
        cfg = ConfigStore(self.data / "config.json")
        self.pid = cfg.add_project(str(self.root))["activeProjectId"]
        db = StudioDB(self.data / "db.sqlite")
        self.sid = db.create_session(self.pid)["id"]
        self.bridge = MagicMock()
        self.agent = AgentOrchestrator(cfg, db, self.bridge)
        self.agent._invoke_provider = AsyncMock(side_effect=AssertionError("unexpected CLI"))

    async def test_auto_and_fast_create_real_reopenable_drafts(self):
        cache = workbench_service(AssetWorkbenchManager, self.data)
        self.enterContext(patch("gas.agent.orchestrator.discover_reference_images",
                                side_effect=AssertionError("unrequested reference scan")))
        ids = set()
        for idx, text in enumerate((
            "直接给我做一个树的模型", "给我直接做一块石头", "做一个木箱", "做个木屋",
            "生成一盏路灯", "做一堆篝火", "做个栅栏", "做个木桶", "做个桌子",
            "做把椅子", "做一堆石头", "请给我做一颗松树。",
        )):
            events = []

            async def respond(**kwargs):
                self.assertIn(text, kwargs["prompt_text"])
                self.assertEqual(kwargs["workflow_domain"], "editor_plan")
                events.append("provider")
                step = events.count("provider")
                return json.dumps({"edits": [{"index": "new", "name": f"custom-{idx}-{step}", "shape": "block",
                                              "pos": [0, step, 0], "size": [1, 1, 1], "color": "#778899"}]})

            self.agent._invoke_provider.side_effect = respond

            async def emit(event):
                events.append(event["type"])

            with self.subTest(prompt=text):
                res = await self.agent.run_turn(session_id=self.sid, user_text=text, emit=emit, provider_override="openai_compat",
                                                speed="auto" if idx < 11 else "fast")
                meta = res["assistantMessage"]["meta"]
                d = meta["deliverable"]
                self.assertEqual(events.count("deliverable_ready"), 1)
                self.assertFalse(d["placedInStudio"])
                self.assertNotIn(d["draftId"], ids)
                ids.add(d["draftId"])
                current = cache.get_draft(d["draftId"])
                self.assertEqual(current["versionId"], d["draftVersionId"])
                self.assertEqual(len(current["parts"]), d["partCount"])
                self.assertEqual(AssetWorkbenchManager(self.data).get_draft(d["draftId"])["parts"], current["parts"])
                self.assertEqual(meta["metrics"]["modelSteps"], 2)
                self.assertEqual([e for e in events if e in ("model_frame", "provider")],
                                 ["model_frame", "provider", "model_frame", "provider", "model_frame"])
                self.assertEqual([p["name"] for p in current["parts"]], [f"custom-{idx}-1", f"custom-{idx}-2"])
                timings = meta["metrics"]["phaseTimings"]
                self.assertLessEqual(timings["routeDoneSec"], timings["firstPreviewSec"])
                self.assertEqual(res["workflow"]["gate"]["deliveryTarget"], "local_model")
                self.assertFalse(res["workflow"]["gate"]["visualReviewed"])
        self.assertEqual(self.agent._invoke_provider.await_count, 24)
        self.assertFalse(self.bridge.mock_calls)

    async def test_cli_partial_json_and_ack_order(self):
        stages = []
        def part(name):
            return dict(index="new", name=name, color="#339966", pos=[0, 1, 0], size=[1, 1, 1], shape="ball")

        async def cli(*args, **kwargs):
            self.assertTrue(kwargs["editor_only"])
            self.assertEqual(kwargs["mode"], "ask")
            if stages == [0]:
                one = '{"edits":[' + json.dumps(part("first"))
                await kwargs["emit"](dict(type="token", delta=one[:-1]))
                self.assertEqual(stages, [0])
                await kwargs["emit"](dict(type="token", delta=one[-1:]))
                self.assertEqual(stages, [0, 1])
                final = one + "," + json.dumps(part("second")) + "]}"
            else:
                self.assertEqual(stages, [0, 1, 2])
                final = json.dumps({"edits": [part("third")]})
            return dict(ok=True, text=final, inner_llm_calls=1)

        async def emit(event):
            if event["type"] == "model_frame":
                stages.append(len(event["parts"]))

        with patch("gas.agent.orchestrator.run_local_cli_turn", side_effect=cli):
            res = await self.agent.run_turn(session_id=self.sid, user_text="做一棵树", speed="auto", emit=emit,
                                            provider_override="cli_agy")
        self.assertEqual(stages, [0, 1, 2, 3])
        self.assertEqual(res["assistantMessage"]["meta"]["metrics"]["outerCliCalls"], 2)

    async def test_steer_cancels_stale_plan(self):
        calls = []
        frames = []
        async def reply(**kwargs):
            calls.append(kwargs["prompt_text"])
            if len(calls) == 1:
                self.agent.steer_broker.push(self.sid, "改成蓝色")
                await asyncio.sleep(10)
                self.fail("obsolete generation was not cancelled")
            self.assertIn("改成蓝色", calls[-1])
            return json.dumps({"edits": [dict(index="new", name=str(len(calls)), shape="ball",
                                               pos=[0, 1, 0], size=[1, 1, 1], color="#0000ff")]})
        async def emit(e):
            if e["type"] == "model_frame":
                frames.append(e["parts"])
        self.agent._invoke_provider.side_effect = reply
        await asyncio.wait_for(self.agent.run_turn(session_id=self.sid, user_text="做个树模型", speed="auto",
                                                  emit=emit, provider_override="openai_compat"), timeout=4)
        self.assertEqual([len(f) for f in frames], [0, 1, 2])
        self.assertEqual([p["name"] for p in frames[-1]], ["2", "3"])

    def test_preservation_wording(self):
        from gas.engines.intent_resolution import resolve_intent
        for text in ("把树冠改成蓝色，树干保持不变", "树干维持原样，树冠改白"):
            self.assertNotEqual(resolve_intent(text)["strategy"], "confirm_constraint_conflict")
        self.assertEqual(resolve_intent("把树干改蓝，树干保持不变")["strategy"], "confirm_constraint_conflict")

    def test_scope(self):
        for prompt in ("不要做石头", "做两个木箱", "做一个技能树", "做一个石头采集系统", "做一棵树并放到地图里",
                       "做一棵树并写一个脚本", "做一个写实的石头模型", "做一个石头模型，导出GLB", "做一棵树？",
                       "给树做PBR贴图", "把树冠改白", "直接做个树模型并实机测试"):
            self.assertIsNone(model_subject(prompt), prompt)
        self.assertEqual(classify_workflow_domain("给我直接做一块石头")["domain"], "scene_prop_foliage")
        self.assertEqual(model_subject("做一块石头"), "石头")
        self.assertEqual(model_subject("做一棵蓝色的松树模型"), "蓝色的松树")

    async def test_invalid_model_has_no_preset_fallback(self):
        self.agent._invoke_provider.side_effect = ["bad JSON"]
        with self.assertRaisesRegex(ValueError, "有效编辑方案"):
            await self.agent.run_turn(session_id=self.sid, user_text="做一棵树", speed="auto", provider_override="openai_compat")
        self.assertFalse(workbench_service(AssetWorkbenchManager, self.data).list_drafts())

    async def test_edit_uses_canvas_and_rejects_failed_render(self):
        self.agent._invoke_provider.side_effect = [json.dumps({"edits": [{"index": 0, "name": "Custom", "color": "#123456"}]})]
        ctx = dict(parts=[dict(name="Custom", shape="block", pos=[0,1,0], size=[1,2,1], color="#ffffff")],
                   editor="workbench", revision="r1", project=self.pid, session=self.sid, selectedPartName="Custom")
        async def emit(e):
            if e["type"] == "model_frame" and e["step"]:
                self.assertEqual(e["parts"][0]["color"], "#123456")
                raise ValueError("渲染失败")
        with self.assertRaisesRegex(ValueError, "渲染失败"):
            await self.agent.run_turn(session_id=self.sid, user_text="把选中的改成蓝色", speed="auto", emit=emit,
                                      model_context=ctx, provider_override="openai_compat")
        self.assertFalse(workbench_service(AssetWorkbenchManager, self.data).list_drafts())

    def test_followups_and_gameplay_do_not_request_another_local_draft(self):
        for text in ("做一个岩石采集系统", "把刚才生成的石头放到当前 Roblox Studio 场景中。"):
            domain = classify_workflow_domain(text)["domain"]
            self.assertEqual(infer_delivery_target(text, domain), "studio_scene")
        for text in ("做个房子", "做个建筑", "做一个武器", "做一盏灯"):
            self.assertEqual(classify_workflow_domain(text)["domain"], "scene_prop_foliage")
        self.assertEqual(infer_delivery_target("做一个石头模型并实机测试", "scene_prop_foliage"), "both")

    async def test_no_preset_fallback_even_with_explicit_wording(self):
        for text in ("用预设做一棵树", "不要用模板，做一块石头", "来个木屋", "生成一盏路灯", "做一个飞船模型"):
            with self.subTest(text=text):
                self.agent._invoke_provider.side_effect = RuntimeError("model offline")
                self.agent._invoke_provider.reset_mock()
                with self.assertRaisesRegex(RuntimeError, "model offline"):
                    await self.agent.run_turn(session_id=self.sid, user_text=text, speed="auto", provider_override="openai_compat")
                self.agent._invoke_provider.assert_awaited_once()
                self.assertIn(text, self.agent._invoke_provider.await_args.kwargs["prompt_text"])
                self.assertFalse(workbench_service(AssetWorkbenchManager, self.data).list_drafts())

    def test_gameplay_is_preserved(self):
        default = dict(mode="agent", studio_touched=False, code_touched_files=[], model_touched=True,
                       has_picks=False, stage_gate_kind="gameplay", workflow_domain="gameplay_system")
        script = detect_cli_mutations([{"tool": "write_file", "detail": "game.server.luau"}], "")
        self.assertTrue(script["script_changed"])
        for extra in (dict(studio_touched=True), dict(code_touched_files=["game.lua"]), dict(has_picks=True),
                      dict(cli_script_changed=script["script_changed"]), dict(model_touched=False)):
            c = infer_verification_contract("做一块石头", **{**default, **extra})
            self.assertEqual(c["required"], "gameplay")
        for text in ("做石头采集玩法", "做一棵树放入场景", "做石头并实机测试"):
            self.assertEqual(infer_verification_contract(text, **default)["required"], "gameplay")

    async def check_cli(self, retries):
        executor = LocalToolExecutor(self.pid, self.root, self.bridge)
        executor.turn_id = "test"
        executor.turn_started_ts = time.time() - 0.5
        _, gate, _ = await self.agent._run_gate_and_critic(
            wf=dict(hardFinishGate=True, maxGateRetries=retries, visualCritic="off"),
            speed="fast", mode="agent", provider="cli_agy", model_name="", effort="",
            session_id=self.sid, project_id=self.pid, project_root=self.root, engine_cfg={}, history=[],
            user_text="给我直接做一块石头", reply_text="已完成", picks=[], ref_file=None, ref_cam=None,
            ref_pal=None, executor=executor, tool_events=[{"tool": "run_command", "detail": "blender rock.glb"}],
            system_prompt="", stage_gate_kind="gameplay", workflow_domain="gameplay_system",
            should_critic=False, emit=AsyncMock())
        self.assertEqual(gate["required"], "visual")
        self.assertFalse(self.bridge.mock_calls)
        return gate

    def test_old_explicit_file_is_not_new_evidence(self):
        old = _make_minimal_glb(self.root / "assets/models/rock.glb")
        self.assertIsNone(discover_turn_model_deliverable(
            self.root, time.time() + 60, turn_id="new", session_id=self.sid, explicit_model_paths=[str(old)]))

    async def test_fallback_domain_does_not_launch_playtest(self):
        _make_minimal_glb(self.root / "assets/models/rock.glb")
        self.assertTrue((await self.check_cli(1))["passed"])
        self.agent._invoke_provider.assert_not_called()

    async def test_missing_delivery_fails_and_repaired_delivery_is_reloaded(self):
        self.assertFalse((await self.check_cli(0))["passed"])
        model = self.root / "assets/models/rock.glb"
        model.parent.mkdir(parents=True)
        model.write_bytes(b"bad")
        async def repair(**kwargs):
            _make_minimal_glb(model)
            return "fixed"
        self.agent._invoke_provider.side_effect = repair
        self.assertTrue((await self.check_cli(1))["passed"])
        self.agent._invoke_provider.assert_awaited_once()

    def test_branch_rotation_matches_webgl_y_axis(self):
        for dx, dy, dz in [(1, 2, -3), (-2, -1, 4), (1, 0, 0)]:
            part = _segment_part("b", (0, 0, 0), (dx, dy, dz), 0.1, "#333333")
            x, _, z = part["rot"]
            axis = -math.sin(z), math.cos(x) * math.cos(z), math.sin(x) * math.cos(z)
            for v, expected in zip(axis, (dx, dy, dz)):
                self.assertAlmostEqual(part["size"][1] * v, expected, delta=0.001)
