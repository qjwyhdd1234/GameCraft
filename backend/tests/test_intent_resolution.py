"""Tests for Intent Resolution Engine and voice/chat integration."""
from __future__ import annotations

import asyncio
import unittest
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from gas.engines.intent_resolution import (
    build_intent_turn_block,
    check_constraint_conflicts,
    extract_constraints,
    format_resolution_guidance,
    resolve_intent,
)
from gas.engines.voice_adapter import VoiceAdapterEngine


class TestIntentResolutionUnit(unittest.TestCase):
    def test_extract_constraints_chinese_and_english(self) -> None:
        items = extract_constraints("把树变密一点，但不要动房子，保留池塘")
        targets = [c["target"] for c in items]
        self.assertTrue(any("房子" in t for t in targets), f"expected 房子 in {items}")
        self.assertTrue(any("池塘" in t for t in targets), f"expected 池塘 in {items}")

        en_items = extract_constraints("Make the forest denser, don't touch the cabin")
        self.assertTrue(any("cabin" in c["target"].lower() for c in en_items), f"expected cabin in {en_items}")

    def test_no_self_conflict_on_declared_preservation(self) -> None:
        conflicts = check_constraint_conflicts("把树变密一点，但不要动房子")
        self.assertEqual(conflicts, [])

    def test_detects_must_preserve_and_locked_conflicts(self) -> None:
        conflicts_m4 = check_constraint_conflicts(
            "把主城堡拆掉重新建一个高塔",
            must_preserve=["主城堡"],
        )
        self.assertTrue(len(conflicts_m4) >= 1)
        self.assertEqual(conflicts_m4[0]["source"], "mustPreserve")

        conflicts_locked = check_constraint_conflicts(
            "移动红色木屋到河边",
            locked_objects=["红色木屋"],
        )
        self.assertTrue(len(conflicts_locked) >= 1)
        self.assertEqual(conflicts_locked[0]["source"], "lockedObject")

    def test_strategy_confirm_constraint_conflict(self) -> None:
        res = resolve_intent(
            "把房子改小一点",
            must_preserve=["房子"],
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["strategy"], "confirm_constraint_conflict")
        self.assertEqual(res["errorClass"], "deterministic_engineering")
        self.assertTrue(len(res["constraintConflicts"]) >= 1)
        self.assertIn("房子", res["spokenPlan"])

    def test_strategy_confirm_high_risk(self) -> None:
        res = resolve_intent("清空整个地图并写回 Studio")
        self.assertEqual(res["strategy"], "confirm_high_risk")
        self.assertEqual(res["riskLevel"], "high")
        self.assertFalse(res["reversible"])

    def test_strategy_execute_local_preview(self) -> None:
        res = resolve_intent(
            "把画面拉近一点看看",
            is_local_ui_action=True,
        )
        self.assertEqual(res["strategy"], "execute_local_preview")
        self.assertEqual(res["riskLevel"], "low")
        self.assertTrue(res["reversible"])

    def test_strategy_clarify_target_when_unresolved_deictic(self) -> None:
        res = resolve_intent(
            "把那边改宽一点",
            workbench_ctx={"activeEditor": "map", "selectedPart": ""},
            has_pick=False,
            focused_part_paths=[],
        )
        self.assertEqual(res["strategy"], "clarify_target")
        self.assertFalse(res["targetResolved"])
        self.assertEqual(res["errorClass"], "deterministic_engineering")

    def test_deictic_resolved_when_selected_part_present(self) -> None:
        res = resolve_intent(
            "把那个改宽一点",
            workbench_ctx={"activeEditor": "model", "selectedPart": "RoofMesh"},
            has_pick=False,
        )
        self.assertNotEqual(res["strategy"], "clarify_target")
        self.assertTrue(res["targetResolved"])
        self.assertEqual(res["selectedPart"], "RoofMesh")

    def test_strategy_execute_preview_with_assumption_for_creative_prompt(self) -> None:
        res = resolve_intent(
            "帮我做一个有点神秘感的魔法森林",
            workbench_ctx={"activeEditor": "map"},
        )
        self.assertEqual(res["strategy"], "execute_preview_with_assumption")
        self.assertEqual(res["errorClass"], "creative_preview")
        self.assertTrue(res["reversible"])
        guidance = format_resolution_guidance(res)
        self.assertIn("创意先做再调", guidance)

    def test_strategy_execute_with_checkpoint_for_clear_deterministic_edit(self) -> None:
        res = resolve_intent(
            "给角色帽子改成深蓝色",
            workbench_ctx={"activeEditor": "model", "selectedPart": "Hat"},
        )
        self.assertEqual(res["strategy"], "execute_with_checkpoint")
        self.assertTrue(res["reversible"])


class _DummyControlPlane:
    def __init__(self, ui_state: dict[str, Any] | None = None) -> None:
        self.ui_state = ui_state or {
            "activeProjectId": "proj_test",
            "activeSessionId": "sess_test",
            "creatorWorkbench": {"open": False, "activeEditor": "map", "selectedPart": ""},
        }
        self.dispatched: list[tuple[str, dict[str, Any]]] = []

    async def dispatch_command(self, action: str, payload: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        self.dispatched.append((action, payload))
        if action == "agent.stage_snapshot":
            return {
                "ok": True,
                "acked": True,
                "result": {
                    "ok": True,
                    "editor": payload.get("editor") or "map",
                    "project": "proj_test",
                    "session": "sess_test",
                    "revision": 1,
                    "values": {"theme": "mystic_forest"},
                },
            }
        return {"ok": True, "action": action, "payload": payload, "acked": True, "result": {"ok": True}}


class _DummyCards:
    def __init__(self, preserve: list[str]) -> None:
        self._preserve = preserve

    def get_card(self, project_id: str) -> dict[str, Any]:
        return {"projectId": project_id, "mustPreserve": list(self._preserve)}


class _DummyM4Builder:
    def __init__(self, preserve: list[str]) -> None:
        self.cards = _DummyCards(preserve)


class _DummyMapEditor:
    def __init__(self, locked: dict[str, Any]) -> None:
        self._locked = locked

    def snapshot_state(self) -> dict[str, Any]:
        return {"lockedObjects": dict(self._locked)}


class TestVoiceAdapterIntentIntegration(unittest.TestCase):
    def _make_adapter(
        self,
        *,
        policy: str = "copilot_auto",
        must_preserve: list[str] | None = None,
        locked_objects: dict[str, Any] | None = None,
        ui_state: dict[str, Any] | None = None,
    ) -> VoiceAdapterEngine:
        db = MagicMock()
        db.list_sessions.return_value = [{"id": "sess_test", "title": "Test"}]
        db.create_session.return_value = {"id": "sess_test", "title": "Test"}
        cfg = MagicMock()
        cfg.get_voice_settings.return_value = {
            "executionPolicy": policy,
            "voiceName": "Aoede",
        }
        cfg.get_project.return_value = {"id": "proj_test", "name": "Test", "engine": "roblox"}
        studio_bridge = MagicMock()
        orchestrator = MagicMock()
        orchestrator.run_turn = AsyncMock(return_value={"ok": True, "reply": "done"})

        async def _broadcast(_ev: dict[str, Any]) -> None:
            return None

        adapter = VoiceAdapterEngine(
            db=db,
            config_store=cfg,
            studio_bridge=studio_bridge,
            orchestrator=orchestrator,
            broadcast=_broadcast,
            get_active_session=lambda: "sess_test",
        )
        adapter.get_policy = lambda: policy  # type: ignore[method-assign]
        adapter.control_plane = _DummyControlPlane(ui_state=ui_state)
        if must_preserve is not None:
            adapter.m4_builder = _DummyM4Builder(must_preserve)
        if locked_objects is not None:
            adapter.map_editor = _DummyMapEditor(locked_objects)
        return adapter

    def test_local_view_fast_path_attaches_execute_local_preview(self) -> None:
        # Batch 4 (N16): voice dispatches verbatim through unified async_job without local shortcut;
        # unit-level resolve_intent helper retains execute_local_preview for explicit UI actions.
        adapter = self._make_adapter(policy="copilot_auto")
        adapter._create_auto_checkpoint = AsyncMock(return_value="cp_test")  # type: ignore[method-assign]

        async def _run() -> dict[str, Any]:
            res = await adapter._tool_dispatch({"instruction": "切到正视图"}, caller="voice")
            for task in list(adapter._job_tasks.values()):
                await task
            return res

        res = asyncio.run(_run())
        self.assertTrue(res.get("ok"))
        self.assertEqual(res.get("mode"), "async_job")
        adapter.orchestrator.run_turn.assert_awaited_once()
        ir = resolve_intent("切到正视图", is_local_ui_action=True)
        self.assertEqual(ir["strategy"], "execute_local_preview")

    def test_copilot_auto_gates_when_m4_must_preserve_conflicts(self) -> None:
        # Batch 4 (N02/N04): pre-model voice resolve_intent() gating removed; verbatim text routes
        # as agent_direct while typed authz enforces lockedObjects protection before write.
        from gas.agent.runtime.authz import authorize_operation

        adapter = self._make_adapter(
            policy="copilot_auto",
            must_preserve=["主城堡"],
        )
        adapter._create_auto_checkpoint = AsyncMock(return_value="cp_test")  # type: ignore[method-assign]

        async def _run() -> dict[str, Any]:
            res = await adapter._tool_dispatch({"instruction": "把主城堡拆掉重建成木屋"}, caller="voice")
            for task in list(adapter._job_tasks.values()):
                await task
            return res

        res = asyncio.run(_run())
        self.assertEqual(res.get("mode"), "async_job")
        ir = (res.get("data") or {}).get("intentResolution")
        self.assertEqual(ir["strategy"], "agent_direct")
        verdict = authorize_operation(
            {"mode": "agent", "lockedObjects": ["主城堡"], "context_ok": lambda: True},
            "scene.patch",
            {"changes": [{"id": "主城堡"}]},
        )
        self.assertFalse(verdict["allowed"])
        self.assertEqual(verdict["code"], "locked")

    def test_copilot_auto_gates_when_map_locked_object_conflicts(self) -> None:
        # Batch 4 (N02/N04): pre-model voice resolve_intent() gating removed; typed authz enforces lock.
        from gas.agent.runtime.authz import authorize_operation

        adapter = self._make_adapter(
            policy="copilot_auto",
            locked_objects={"obj_1": {"name": "湖畔灯塔", "objectId": "obj_1"}},
        )
        adapter._create_auto_checkpoint = AsyncMock(return_value="cp_test")  # type: ignore[method-assign]

        async def _run() -> dict[str, Any]:
            res = await adapter._tool_dispatch({"instruction": "删除湖畔灯塔"}, caller="voice")
            for task in list(adapter._job_tasks.values()):
                await task
            return res

        res = asyncio.run(_run())
        self.assertEqual(res.get("mode"), "async_job")
        ir = (res.get("data") or {}).get("intentResolution")
        self.assertEqual(ir["strategy"], "agent_direct")
        verdict = authorize_operation(
            {"mode": "agent", "lockedObjects": ["obj_1"], "context_ok": lambda: True},
            "scene.patch",
            {"changes": [{"id": "obj_1"}]},
        )
        self.assertFalse(verdict["allowed"])
        self.assertEqual(verdict["code"], "locked")

    def test_creative_open_prompt_launches_directly_with_assumption_in_copilot_auto(self) -> None:
        adapter = self._make_adapter(policy="copilot_auto")

        async def _run() -> tuple[dict[str, Any], dict[str, Any]]:
            # Without a ready checkpoint, voice handoff must refuse safely (no fake async job)
            refused = await adapter._tool_dispatch({"instruction": "帮我做一个有点神秘感的魔法森林"}, caller="voice")
            adapter._create_auto_checkpoint = AsyncMock(return_value="cp_test")  # type: ignore[method-assign]
            res = await adapter._tool_dispatch({"instruction": "帮我做一个有点神秘感的魔法森林"}, caller="voice")
            for task in list(adapter._job_tasks.values()):
                task.cancel()
                try:
                    await task
                except BaseException:
                    pass
            return refused, res

        refused, res = asyncio.run(_run())
        self.assertFalse(refused.get("ok"))
        self.assertEqual(refused.get("mode"), "sync")
        self.assertEqual(res.get("mode"), "async_job")
        ir = (res.get("data") or {}).get("intentResolution")
        self.assertIsInstance(ir, dict)
        # Batch 4: voice no longer rewrites prompt strategy pre-model; passes verbatim as agent_direct.
        self.assertEqual(ir["strategy"], "agent_direct")


class TestAppIntentResolveRoute(unittest.TestCase):
    def test_api_intent_resolve_endpoint_via_app_route(self) -> None:
        from gas.app import create_app

        app = create_app()
        route = next(
            (r for r in app.routes if getattr(r, "path", None) == "/api/intent/resolve"),
            None,
        )
        self.assertIsNotNone(route, "/api/intent/resolve route should be registered")

        res = asyncio.run(
            route.endpoint(
                {
                    "message": "帮我做一个有点神秘感的魔法森林",
                    "workbenchContext": {"activeEditor": "map"},
                }
            )
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["resolution"]["strategy"], "execute_preview_with_assumption")

        res_conflict = asyncio.run(
            route.endpoint(
                {
                    "message": "把古老石桥拆掉",
                    "mustPreserve": ["古老石桥"],
                }
            )
        )
        self.assertTrue(res_conflict["ok"])
        self.assertEqual(res_conflict["resolution"]["strategy"], "confirm_constraint_conflict")


class TestOrchestratorIntentPromptInjection(unittest.TestCase):
    def test_build_intent_turn_block_for_creative_conflict_and_routine(self) -> None:
        creative = resolve_intent("帮我做一个有点神秘感的魔法森林", workbench_ctx={"activeEditor": "map"})
        block = build_intent_turn_block(creative)
        self.assertIn("=== 本轮意图决策与交互策略 ===", block)
        self.assertIn("execute_preview_with_assumption", block)
        self.assertIn("1-2句说明首版假设后直接执行", block)
        self.assertIn("建议开场口径", block)

        conflict = resolve_intent("把主城堡拆掉", must_preserve=["主城堡"])
        cblock = build_intent_turn_block(conflict)
        self.assertIn("硬约束冲突", cblock)
        self.assertIn("主城堡", cblock)

        # Routine clear edit without constraints produces zero prompt overhead
        routine = resolve_intent("给角色帽子改成深蓝色", workbench_ctx={"activeEditor": "model", "selectedPart": "Hat"})
        self.assertEqual(build_intent_turn_block(routine), "")

        # High-risk destructive/writeback prompt must inject confirmation guard for chat orchestrator
        high_risk = resolve_intent("清空整个地图并删除所有模型")
        hblock = build_intent_turn_block(high_risk)
        self.assertIn("高风险操作待确认", hblock)
        self.assertIn("confirm_high_risk", hblock)
        self.assertIn("建议开场口径", hblock)

    def test_deictic_incremental_verbs_trigger_clarify_target_without_selection(self) -> None:
        res = resolve_intent("把这个调大一点", workbench_ctx={"activeEditor": "workbench", "selectedPart": ""})
        self.assertEqual(res["strategy"], "clarify_target")
        self.assertFalse(res["targetResolved"])
        res_selected = resolve_intent("把这个调大一点", workbench_ctx={"activeEditor": "workbench", "selectedPart": "Roof"})
        self.assertNotEqual(res_selected["strategy"], "clarify_target")
        self.assertTrue(res_selected["targetResolved"])

    def test_orchestrator_run_turn_signature_accepts_intent_resolution(self) -> None:
        import inspect
        from gas.agent.orchestrator import AgentOrchestrator

        sig = inspect.signature(AgentOrchestrator.run_turn)
        accepts_kw = "intent_resolution" in sig.parameters or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        self.assertTrue(accepts_kw, f"run_turn signature must accept intent_resolution: {sig}")
        bound = sig.bind_partial(object(), session_id="s1", user_text="hi", intent_resolution=None)
        self.assertIn("intent_resolution", bound.arguments.get("options", bound.arguments))

    def test_voice_adapter_forwards_intent_resolution_to_orchestrator(self) -> None:
        helper = TestVoiceAdapterIntentIntegration()
        adapter = helper._make_adapter(policy="copilot_auto")
        adapter._create_auto_checkpoint = AsyncMock(return_value="cp_test")  # type: ignore[method-assign]
        adapter._scene_context = lambda: ["proj_test", "sess_test"]  # type: ignore[method-assign]

        async def _run() -> dict[str, Any]:
            ir = resolve_intent("帮我做一个有点神秘感的魔法森林", workbench_ctx={"activeEditor": "map"})
            res = await adapter._launch_async_job(
                instruction="帮我做一个有点神秘感的魔法森林",
                title="魔法森林",
                caller="voice",
                context=["proj_test", "sess_test"],
                stage=None,
                resolution=ir,
                adjust="",
                epoch=adapter._stop_epoch,
            )
            for task in list(adapter._job_tasks.values()):
                await task
            return res

        asyncio.run(_run())
        adapter.orchestrator.run_turn.assert_awaited()
        kwargs = adapter.orchestrator.run_turn.await_args.kwargs
        self.assertIsInstance(kwargs.get("intent_resolution"), dict)
        self.assertEqual(kwargs["intent_resolution"]["strategy"], "execute_preview_with_assumption")
        self.assertFalse(kwargs["intent_resolution"]["userConfirmed"])


if __name__ == "__main__":
    unittest.main()
