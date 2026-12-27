"""Regression coverage for local chat -> editable draft and CLI gate selection."""
import asyncio
import json
import math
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
from gas.agent.runtime.providers import Provider
from gas.agent.tools import LocalToolExecutor
from gas.agent.workflow import (
    detect_cli_mutations,
    evaluate_hard_finish_gate,
    infer_delivery_target,
    infer_verification_contract,
)
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager
from backend.tests.legacy_tree_fixture import _segment_part


_REAL_PROVIDER_ASK = Provider.ask


def _strict_frame_ack(event: dict, render_rev: str) -> dict:
    return {
        "ok": True,
        "contractVersion": event.get("contractVersion", "2"),
        "frameId": event["frameId"],
        "requestId": event["requestId"],
        "runId": event["runId"],
        "turnId": event["turnId"],
        "callId": event["callId"],
        "projectId": event["projectId"],
        "sessionId": event["sessionId"],
        "draftId": event["draftId"],
        "step": event["step"],
        "seq": event["seq"],
        "editor": event.get("editor", "workbench"),
        "draftVersion": event.get("draftVersion", ""),
        "contentDigest": event["contentDigest"],
        "renderRevision": render_rev,
        "revision": render_rev,
    }


class ModelChat(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name).resolve()
        self.root = self.data / "project"
        self.root.mkdir()
        self.enterContext(patch("gas.config.APP_DATA_DIR", self.data))
        self.enterContext(patch("gas.agent.runtime.delivery.record_turn_diagnostic"))
        cfg = ConfigStore(self.data / "config.json")
        self.pid = cfg.add_project(str(self.root))["activeProjectId"]
        cfg.save({
            **cfg.load(),
            "engine": {"provider": "openai_compat", "model": "gpt-test", "effort": "high"},
        })
        db = StudioDB(self.data / "db.sqlite")
        self.sid = db.create_session(self.pid)["id"]
        self.bridge = MagicMock()
        self.agent = AgentOrchestrator(cfg, db, self.bridge)
        self.ask_mock = AsyncMock(side_effect=AssertionError("unexpected Provider.ask"))
        self.enterContext(patch.object(Provider, "ask", new=self.ask_mock))

    async def test_auto_and_fast_create_real_reopenable_drafts(self):
        cache = workbench_service(AssetWorkbenchManager, self.data)
        ids = set()
        for idx, text in enumerate((
            "直接给我做一个树的模型", "给我直接做一块石头", "做一个木箱", "做个木屋",
            "生成一盏路灯", "做一堆篝火", "做个栅栏", "做个木桶", "做个桌子",
            "做把椅子", "做一堆石头", "请给我做一颗松树。",
        )):
            events = []

            async def respond(system, prompt, images=()):
                self.assertIn(text, prompt)
                events.append("provider")
                decision = {
                    "kind": "call",
                    "tool": "model.create",
                    "args": {
                        "title": f"custom-{idx}",
                        "batches": [
                            [{"name": f"custom-{idx}-1", "shape": "block", "pos": [0, 1, 0], "size": [1, 1, 1], "color": "#778899"}],
                            [{"name": f"custom-{idx}-2", "shape": "block", "pos": [0, 2, 0], "size": [1, 1, 1], "color": "#778899"}],
                        ],
                    },
                    "final": True,
                }
                return {"text": json.dumps(decision), "reported_model": "gpt-test"}

            self.ask_mock.side_effect = respond

            async def emit(event):
                events.append(event["type"])
                if event["type"] == "model_frame":
                    return _strict_frame_ack(event, f"r{event['step']}")

            with self.subTest(prompt=text):
                req_id = f"req_{idx}"
                res = await self.agent.run_turn(
                    session_id=self.sid,
                    user_text=text,
                    request_id=req_id,
                    emit=emit,
                    allow_studio=False,
                    model_frames=True,
                    provider_override="openai_compat",
                    model_override="gpt-test",
                )
                self.assertEqual(res["status"], "completed")
                meta = res["assistantMessage"]["meta"]
                d = meta["deliverable"]
                self.assertFalse(d["placedInStudio"])
                self.assertNotIn(d["draftId"], ids)
                ids.add(d["draftId"])
                current = cache.get_draft(d["draftId"])
                self.assertEqual(current["versionId"], d["draftVersionId"])
                self.assertEqual(len(current["parts"]), d["partCount"])
                self.assertEqual(AssetWorkbenchManager(self.data).get_draft(d["draftId"])["parts"], current["parts"])
                self.assertEqual([e for e in events if e in ("model_frame", "provider")],
                                 ["provider", "model_frame", "model_frame", "model_frame"])
                self.assertEqual([p["name"] for p in current["parts"]], [f"custom-{idx}-1", f"custom-{idx}-2"])
                self.assertIsNotNone(meta["metrics"]["firstPreviewSec"])
                self.assertEqual(res["workflow"]["gate"]["deliveryTargets"], ["model"])
                self.assertFalse(res["workflow"]["gate"]["visualReviewed"])
                # Replaying an already completed request preserves draft reference without auto-opening canvas
                replay = await self.agent.run_turn(
                    session_id=self.sid,
                    user_text=text,
                    request_id=req_id,
                    emit=emit,
                    allow_studio=False,
                    model_frames=True,
                    provider_override="openai_compat",
                    model_override="gpt-test",
                )
                self.assertEqual(replay["deliverable"]["draftId"], d["draftId"])
                self.assertEqual(replay["deliverable"]["draftVersionId"], d["draftVersionId"])
                self.assertTrue(replay["deliverable"]["replayed"])
                self.assertFalse(replay["deliverable"]["autoOpen"])
                replay_meta_d = replay["assistantMessage"]["meta"]["deliverable"]
                self.assertEqual(replay_meta_d["draftId"], d["draftId"])
                self.assertEqual(replay_meta_d["draftVersionId"], d["draftVersionId"])
                self.assertTrue(replay_meta_d["replayed"])
                self.assertFalse(replay_meta_d["autoOpen"])
                self.assertEqual(len(cache.list_drafts()), len(ids))
        self.assertEqual(self.ask_mock.await_count, 12)
        self.assertEqual(len(cache.list_drafts()), 12)
        self.assertFalse(self.bridge.mock_calls)

    async def test_cli_partial_json_and_ack_order(self):
        stages = []

        def part(name):
            return dict(name=name, color="#339966", pos=[0, 1, 0], size=[1, 1, 1], shape="ball")

        async def cli(*args, **kwargs):
            self.assertTrue(kwargs["editor_only"])
            self.assertEqual(kwargs["mode"], "ask")
            decision = {
                "kind": "call",
                "tool": "model.create",
                "args": {"title": "松树", "batches": [[part("first")], [part("second")], [part("third")]]},
                "final": True,
            }
            full = json.dumps(decision)
            # Simulate partial JSON emission: no model_frame may fire before full valid decision completes
            self.assertEqual(stages, [])
            return dict(ok=True, text=full, inner_llm_calls=1, cli_process_started=True)

        async def emit(event):
            if event["type"] == "model_frame":
                stages.append(len(event["parts"]))
                return _strict_frame_ack(event, f"r{event['step']}")

        with patch.object(Provider, "ask", new=_REAL_PROVIDER_ASK), patch(
            "gas.agent.runtime.providers.m.run_local_cli_turn", side_effect=cli
        ):
            res = await self.agent.run_turn(
                session_id=self.sid,
                user_text="做一棵树",
                emit=emit,
                allow_studio=False,
                model_frames=True,
                provider_override="cli_agy",
                model_override="gemini-4-neon-high",
                effort_override="high",
            )
        self.assertEqual(res["status"], "completed")
        self.assertEqual(stages, [0, 1, 2, 3])
        self.assertEqual(res["assistantMessage"]["meta"]["metrics"]["outerCliCalls"], 1)

    async def test_steer_cancels_stale_plan(self):
        calls = []
        frames = []

        async def reply(system, prompt, images=()):
            calls.append(prompt)
            if len(calls) == 1:
                self.agent.steer_broker.push(self.sid, "改成蓝色")
                return {
                    "text": json.dumps({
                        "kind": "call",
                        "tool": "model.create",
                        "args": {"title": "旧方案", "parts": [dict(name="stale", shape="ball", pos=[0, 1, 0], size=[1, 1, 1], color="#ff0000")]},
                        "final": True,
                    })
                }
            self.assertIn("改成蓝色", prompt)
            return {
                "text": json.dumps({
                    "kind": "call",
                    "tool": "model.create",
                    "args": {
                        "title": "蓝树",
                        "batches": [
                            [dict(name="2", shape="ball", pos=[0, 1, 0], size=[1, 1, 1], color="#0000ff")],
                            [dict(name="3", shape="ball", pos=[0, 2, 0], size=[1, 1, 1], color="#0000ff")],
                        ],
                    },
                    "final": True,
                })
            }

        async def emit(e):
            if e["type"] == "model_frame":
                frames.append(e["parts"])
                return _strict_frame_ack(e, f"r{e['step']}")

        self.ask_mock.side_effect = reply
        res = await asyncio.wait_for(
            self.agent.run_turn(
                session_id=self.sid,
                user_text="做个树模型",
                emit=emit,
                allow_studio=False,
                model_frames=True,
                provider_override="openai_compat",
                model_override="gpt-test",
            ),
            timeout=4,
        )
        self.assertEqual(res["status"], "completed")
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
        self.ask_mock.side_effect = [{"text": "bad JSON"}, {"text": "still bad JSON"}]
        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="做一棵树",
            allow_studio=False,
            provider_override="openai_compat",
            model_override="gpt-test",
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "blocked")
        self.assertEqual(res["reply"], "")
        self.assertIsNone(res["assistantMessage"])
        self.assertEqual(res["systemMessage"]["role"], "system")
        self.assertIn("有效", res["error"])
        self.assertIn("有效", res["systemMessage"]["content"])
        self.assertFalse(workbench_service(AssetWorkbenchManager, self.data).list_drafts())

    async def test_edit_uses_canvas_and_rejects_failed_render(self):
        self.ask_mock.side_effect = [{
            "text": json.dumps({
                "kind": "call",
                "tool": "model.patch",
                "args": {"baseRevision": "r1", "edits": [{"index": 0, "name": "Custom", "color": "#123456"}]},
                "final": True,
            })
        }]
        ctx = dict(parts=[dict(name="Custom", shape="block", pos=[0, 1, 0], size=[1, 2, 1], color="#ffffff")],
                   title="Custom", editor="workbench", revision="r1", project=self.pid, session=self.sid, selectedPartName="Custom", ok=True)
        ctrl = AsyncMock()
        ctrl.dispatch_command = AsyncMock(return_value={"ok": True, "result": ctx})
        self.agent.control_plane = ctrl

        async def emit(e):
            if e["type"] == "model_frame" and e["step"]:
                self.assertEqual(e["parts"][0]["color"], "#123456")
                raise ValueError("渲染失败")
            if e["type"] == "model_frame":
                return {
                    "ok": True,
                    "runId": e.get("runId"),
                    "draftId": e.get("draftId"),
                    "step": e.get("step"),
                    "seq": e.get("seq"),
                    "frameId": e.get("frameId"),
                    "requestId": e.get("requestId"),
                    "turnId": e.get("turnId"),
                    "callId": e.get("callId"),
                    "projectId": e.get("projectId"),
                    "sessionId": e.get("sessionId"),
                    "renderRevision": (
                        e.get("baseRevision")
                        if e.get("step") == 0 and e.get("baseRevision")
                        else f"rr_{e.get('step', 0)}"
                    ),
                    "visible": True,
                }
            return {"ok": True}

        res = await self.agent.run_turn(
            session_id=self.sid,
            user_text="把选中的改成蓝色",
            emit=emit,
            allow_studio=False,
            model_frames=True,
            model_context=ctx,
            provider_override="openai_compat",
            model_override="gpt-test",
        )
        self.assertFalse(res["ok"])
        self.assertIn(res["status"], ("blocked", "unknown"))
        self.assertEqual(res["reply"], "")
        self.assertIsNone(res["assistantMessage"])
        self.assertEqual(res["systemMessage"]["role"], "system")
        self.assertIn("渲染失败", res["error"])
        self.assertIn("渲染失败", res["systemMessage"]["content"])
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
                self.ask_mock.side_effect = RuntimeError("model offline")
                self.ask_mock.reset_mock()
                res = await self.agent.run_turn(
                    session_id=self.sid,
                    user_text=text,
                    allow_studio=False,
                    provider_override="openai_compat",
                    model_override="gpt-test",
                )
                self.assertFalse(res["ok"])
                self.assertEqual(res["status"], "blocked")
                self.assertEqual(res["reply"], "")
                self.assertIsNone(res["assistantMessage"])
                self.assertEqual(res["systemMessage"]["role"], "system")
                self.assertIn("model offline", res["error"])
                self.assertIn("model offline", res["systemMessage"]["content"])
                self.ask_mock.assert_awaited_once()
                self.assertIn(text, self.ask_mock.await_args.args[1])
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

    async def check_local_gate(self):
        executor = LocalToolExecutor(self.pid, self.root, self.bridge)
        executor.turn_id = "test"
        executor.turn_started_ts = time.time() - 0.5
        user_text = "给我直接做一块石头"
        contract = infer_verification_contract(
            user_text,
            mode="agent",
            studio_touched=False,
            code_touched_files=[],
            model_touched=True,
            has_picks=False,
            stage_gate_kind="gameplay",
            workflow_domain="gameplay_system",
        )
        self.assertEqual(contract["required"], "visual")
        deliverable = discover_turn_model_deliverable(
            self.root,
            executor.turn_started_ts,
            turn_id="test",
            session_id=self.sid,
        )
        gate = await evaluate_hard_finish_gate(
            contract=contract,
            studio_bridge=self.bridge,
            project_id=self.pid,
            project_root=self.root,
            executor=executor,
            user_text=user_text,
            picks=[],
            reference_camera=None,
            allow_studio=False,
            delivery_target="local_model",
            deliverable=deliverable,
        )
        self.assertFalse(self.bridge.mock_calls)
        return gate

    def test_old_explicit_file_is_not_new_evidence(self):
        old = _make_minimal_glb(self.root / "assets/models/rock.glb")
        self.assertIsNone(discover_turn_model_deliverable(
            self.root, time.time() + 60, turn_id="new", session_id=self.sid, explicit_model_paths=[str(old)]))

    async def test_fallback_domain_does_not_launch_playtest(self):
        _make_minimal_glb(self.root / "assets/models/rock.glb")
        self.assertTrue((await self.check_local_gate())["passed"])
        self.ask_mock.assert_not_called()

    async def test_missing_delivery_fails_and_repaired_delivery_is_reloaded(self):
        self.assertFalse((await self.check_local_gate())["passed"])
        model = self.root / "assets/models/rock.glb"
        model.parent.mkdir(parents=True)
        model.write_bytes(b"bad")
        self.assertFalse((await self.check_local_gate())["passed"])
        _make_minimal_glb(model)
        self.assertTrue((await self.check_local_gate())["passed"])

    def test_branch_rotation_matches_webgl_y_axis(self):
        for dx, dy, dz in [(1, 2, -3), (-2, -1, 4), (1, 0, 0)]:
            part = _segment_part("b", (0, 0, 0), (dx, dy, dz), 0.1, "#333333")
            x, _, z = part["rot"]
            axis = -math.sin(z), math.cos(x) * math.cos(z), math.sin(x) * math.cos(z)
            for v, expected in zip(axis, (dx, dy, dz)):
                self.assertAlmostEqual(part["size"][1] * v, expected, delta=0.001)
