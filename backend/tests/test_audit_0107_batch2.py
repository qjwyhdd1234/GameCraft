import asyncio
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.gas.agent.editor_tasks import (
    _validate_values_constraints_before_apply,
    _validate_workbench_constraints_before_apply,
    edit_stage,
)
from backend.gas.engines.control_plane import ControlPlaneHub, register_control_plane_routes
from backend.gas.engines.intent_resolution import extract_constraints, resolve_intent
from backend.gas.engines.voice_adapter import VoiceAdapterEngine
from backend.gas.engines.voice_navigation import (
    VOICE_CONTENT_PREVIEW_ACTIONS,
    VOICE_GUARDED_WORKBENCH_ACTIONS,
    VOICE_MUTATING_WORKBENCH_ACTIONS,
    VOICE_VIEW_ACTIONS,
    match_navigation,
)
from backend.gas.engines.voice_realtime import VoiceRealtimeEngine, _match_local_ui_control


class _DummyConfigStore:
    def load(self):
        return {"voiceAgent": {"policy": "copilot_safe"}}

    def get_project(self, pid=None):
        return {"id": "p1", "name": "DemoProject", "root": "/tmp/demo_p1", "kind": "roblox"}


class _DummyDB:
    def list_sessions(self, pid, limit=1):
        return [{"id": "s1", "project_id": pid, "title": "Main"}]

    def get_session(self, sid):
        return {"id": sid, "project_id": "p1", "title": "Main"}

    def add_message(self, *args, **kwargs):
        return None


class _FakeControlPlane:
    def __init__(self, ui_state=None, ack_result=None):
        self.ui_state = ui_state or {}
        self.ack_result = ack_result or {"ok": True, "mutated": True, "partCount": 7, "selectedPartName": "Block_1"}
        self.calls = []

    async def dispatch_command(self, action, payload, wait_ack=True, source="voice", **kwargs):
        self.calls.append((action, payload, wait_ack, source))
        if action == "agent.stage_snapshot":
            return {
                "ok": True,
                "result": {
                    "ok": True,
                    "project": "p1",
                    "session": "s1",
                    "editor": payload.get("editor", "workbench"),
                    "revision": "rev1",
                    "title": "Tree",
                    "parts": [{"name": "Trunk", "shape": "cylinder", "pos": [0, 1, 0], "size": [1, 2, 1], "color": "#8b5a2b"}],
                },
            }
        return {"ok": True, "result": self.ack_result}


def _make_adapter(ui_state=None, ack_result=None):
    cp = _FakeControlPlane(ui_state=ui_state, ack_result=ack_result)
    adapter = VoiceAdapterEngine(
        db=_DummyDB(),
        config_store=_DummyConfigStore(),
        studio_bridge=MagicMock(),
        orchestrator=MagicMock(),
        broadcast=AsyncMock(),
        get_active_session=lambda: "s1",
    )
    adapter.control_plane = cp
    return adapter, cp


class TestAudit0107Batch2(unittest.TestCase):
    def test_compound_and_high_risk_utterances_do_not_match_local_shortcut(self):
        # Mutating modeling commands must NEVER match local navigation shortcuts.
        self.assertIsNone(match_navigation("加个方块"))
        self.assertIsNone(match_navigation("镜像部件。"))

        # Pure view command still matches local navigation shortcut.
        self.assertEqual(match_navigation("切到正视图"), ("ui.workbench_action", {"action": "camera", "preset": "front"}))

        # Compound, constrained, or high-risk utterances MUST NOT match local shortcut
        self.assertIsNone(match_navigation("加个方块，然后把它改红色。"))
        self.assertIsNone(match_navigation("清空整个场景，然后来个木屋。"))
        self.assertIsNone(match_navigation("来个木屋，但是保留树干不变。"))
        self.assertTrue(VOICE_CONTENT_PREVIEW_ACTIONS.isdisjoint(VOICE_VIEW_ACTIONS))

    def test_high_risk_compound_enters_awaiting_approval_instead_of_executing_preset(self):
        adapter, cp = _make_adapter(
            ui_state={"openPanels": ["creator_workbench:workbench"], "creatorWorkbench": {"open": True, "activeEditor": "workbench"}},
        )
        res = asyncio.run(adapter.call_tool("gamecraft_voice_dispatch", {"instruction": "清空整个场景，然后来个木屋。"}))
        self.assertEqual(res.get("mode"), "awaiting_approval")
        self.assertFalse(any(c[0] == "ui.workbench_action" and c[1].get("action") == "model_prop_preset" for c in cp.calls))

    def test_no_selection_mirror_returns_needs_clarification_instead_of_fake_done(self):
        adapter, cp = _make_adapter(
            ui_state={
                "openPanels": ["creator_workbench:workbench"],
                "creatorWorkbench": {
                    "open": True,
                    "activeEditor": "workbench",
                    "selectedPart": "",
                    "stageParts": [{"name": "Trunk"}],
                },
            }
        )
        # Direct control_ui shortcut refuses model_mirror_part with zero side effects.
        blocked = asyncio.run(adapter.call_tool("gamecraft_voice_control_ui", {
            "action": "ui.workbench_action", "payload": {"action": "model_mirror_part"},
        }))
        self.assertFalse(blocked.get("ok"))
        self.assertEqual(cp.calls, [])

        # Dispatch path gates into awaiting_approval (never executes ui.workbench_action directly).
        res = asyncio.run(adapter.call_tool("gamecraft_voice_dispatch", {"instruction": "镜像部件。"}))
        self.assertEqual(res.get("mode"), "awaiting_approval")
        self.assertFalse(any(c[0] == "ui.workbench_action" for c in cp.calls))

    def test_honest_ui_ack_rejects_unmutated_or_clarification_ack(self):
        adapter, _ = _make_adapter(
            ui_state={"openPanels": ["creator_workbench:workbench"], "creatorWorkbench": {"open": True, "activeEditor": "workbench", "selectedPart": "Trunk"}},
            ack_result={"ok": False, "mutated": False, "needsClarification": True, "spokenSummary": "你还没有选中需要镜像的部件。"},
        )
        res = asyncio.run(adapter._confirmed_ui("ui.workbench_action", {"action": "camera", "preset": "front"}))
        self.assertFalse(res.get("ok"))
        self.assertEqual(res.get("status"), "needs_clarification")
        self.assertTrue(res.get("needsClarification"))

        adapter2, _ = _make_adapter(
            ui_state={"openPanels": ["creator_workbench:workbench"], "creatorWorkbench": {"open": True, "activeEditor": "workbench"}},
            ack_result={"ok": True, "mutated": False, "spokenSummary": "当前模型已经贴地，无需调整。"},
        )
        res2 = asyncio.run(adapter2._confirmed_ui("ui.workbench_action", {"action": "camera", "preset": "front"}))
        self.assertFalse(res2.get("ok"))
        self.assertEqual(res2.get("error"), "ui_ack_failed")

    def test_control_ui_blocks_content_preview_actions(self):
        adapter, cp = _make_adapter()
        for act in ("model_add_part", "model_prop_preset", "model_mirror_part"):
            res = asyncio.run(
                adapter.call_tool(
                    "gamecraft_voice_control_ui",
                    {"action": "ui.workbench_action", "payload": {"action": act, "shape": "ball"}},
                )
            )
            self.assertFalse(res.get("ok"))
            self.assertIn("gamecraftvoicedispatch", res.get("spokenSummary", "").replace("_",""))
        self.assertEqual(cp.calls, [])

        # Non-content view action still works via control_ui
        ok_res = asyncio.run(
            adapter.call_tool(
                "gamecraft_voice_control_ui",
                {"action": "ui.workbench_action", "payload": {"action": "camera", "preset": "top"}},
            )
        )
        self.assertTrue(ok_res.get("ok"))
        self.assertEqual(len(cp.calls), 1)

    def test_four_editor_protection_constraints_cover_forbid_modify_and_forbid_delete(self):
        # Entity: "不要改跳跃高度" -> forbid_modify
        c_entity = extract_constraints("把移速调到 26，但不要改跳跃高度")
        self.assertTrue(any(c.get("kind") == "forbid_modify" for c in c_entity))
        err_entity = _validate_values_constraints_before_apply(
            "entity",
            {"WalkSpeed": 16, "JumpHeight": 7.2},
            {"WalkSpeed": 26, "JumpHeight": 12.0},
            c_entity,
        )
        self.assertIsNotNone(err_entity)
        self.assertIn("JumpHeight", err_entity)

        # VFX: "别删烟雾层" -> forbid_delete
        c_vfx = extract_constraints("把焰心改亮一点，别删烟雾层")
        err_vfx = _validate_values_constraints_before_apply(
            "vfx",
            {"core.intensity": 1.0, "smoke.enabled": True},
            {"core.intensity": 1.6, "smoke.enabled": False},
            c_vfx,
        )
        self.assertIsNotNone(err_vfx)
        self.assertIn("smoke.enabled", err_vfx)

        # Map: "别改种子" -> forbid_modify
        c_map = extract_constraints("树多放一点，别改种子")
        err_map = _validate_values_constraints_before_apply(
            "map",
            {"maxItems": 20, "seed": 42},
            {"maxItems": 35, "seed": 99},
            c_map,
        )
        self.assertIsNotNone(err_map)
        self.assertIn("seed", err_map)

    def test_edit_stage_validates_final_state_against_initial_snapshot(self):
        orchestrator = MagicMock()
        orchestrator.plan_editor_task = AsyncMock(
            return_value='{"steps":[{"patch":{"WalkSpeed":24,"JumpHeight":9.5}},{"patch":{"WalkSpeed":26}}]}'
        )
        control = _FakeControlPlane()
        snapshot = {
            "project": "p1",
            "session": "s1",
            "editor": "entity",
            "revision": "rev1",
            "title": "Hero",
            "values": {"WalkSpeed": 16, "JumpHeight": 7.2},
            "fields": {"WalkSpeed": {"min": 4, "max": 60}, "JumpHeight": {"min": 1, "max": 30}},
        }
        # Legacy edit_stage is disabled and produces zero control-plane side effects.
        with self.assertRaises(RuntimeError) as ctx:
            asyncio.run(
                edit_stage(
                    orchestrator,
                    control,
                    snapshot,
                    "把移速调到 26，不要改跳跃高度",
                    lambda: ["p1", "s1"],
                    progress=AsyncMock(),
                    steering={"notes": [], "revision": "rev1"},
                    map_editor=MagicMock(),
                )
            )
        self.assertIn("旧执行入口已停用", str(ctx.exception))
        self.assertEqual(control.calls, [])
        # Underlying constraint validator still rejects forbidden JumpHeight edits.
        err = _validate_values_constraints_before_apply(
            "entity",
            {"WalkSpeed": 16, "JumpHeight": 7.2},
            {"WalkSpeed": 26, "JumpHeight": 9.5},
            extract_constraints("把移速调到 26，不要改跳跃高度"),
        )
        self.assertIsNotNone(err)
        self.assertIn("JumpHeight", err)

    # --- Release gate adversarial tests (P1-01..06, P1-13 + P2 edge cases) ---

    def test_p1_01_builtin_voice_routes_mutating_actions_to_dispatch_not_control_ui(self):
        # _match_local_ui_control must only expose pure UI/view actions
        for phrase in ("加个方块", "来个木屋", "镜像部件", "复制部件", "部件贴地", "撤销建模", "重做建模"):
            self.assertIsNone(_match_local_ui_control(phrase), phrase)
        self.assertEqual(
            _match_local_ui_control("切到正视图"),
            ("ui.workbench_action", {"action": "camera", "preset": "front"}),
        )

        vr = VoiceRealtimeEngine.__new__(VoiceRealtimeEngine)
        vr.voice_adapter = MagicMock()
        vr.voice_adapter.call_tool = AsyncMock(return_value={"ok": True, "mode": "sync"})
        vr.voice_adapter.status = MagicMock(return_value={})
        vr.update_settings = AsyncMock()
        vr.classify_route = lambda _t: {"route": "ui_control", "choice": "none"}
        vr._match_local_workspace_or_system = lambda _t: None
        vr._parse_director_voice_command = lambda _t, strict=False: None
        vr._resolve_pending_approval_by_voice = AsyncMock(return_value=None)

        for phrase in ("加个方块", "来个木屋", "镜像部件", "撤销建模"):
            vr.voice_adapter.call_tool.reset_mock()
            asyncio.run(vr.execute_routed_utterance(phrase, {"route": "ui_control", "choice": "none"}))
            vr.voice_adapter.call_tool.assert_awaited_once()
            self.assertEqual(vr.voice_adapter.call_tool.await_args.args[0], "gamecraft_voice_dispatch", phrase)

        # Batch 4 (N16): all non-hardware utterances route verbatim through unified gamecraft_voice_dispatch.
        vr.voice_adapter.call_tool.reset_mock()
        asyncio.run(vr.execute_routed_utterance("切到正视图", {"route": "ui_control", "choice": "none"}))
        vr.voice_adapter.call_tool.assert_awaited_once()
        self.assertEqual(vr.voice_adapter.call_tool.await_args.args[0], "gamecraft_voice_dispatch")

    def test_p1_02_control_command_blocks_mutating_actions_and_ws_blocks_cswsh(self):
        app = FastAPI()
        hub = ControlPlaneHub(MagicMock(), MagicMock())
        hub.watchdog.get_status.return_value = {}
        hub.fleet.get_authorization.return_value = {}
        register_control_plane_routes(app, hub)
        client = TestClient(app)

        for act in sorted(VOICE_MUTATING_WORKBENCH_ACTIONS):
            r = client.post(
                "/api/control/command",
                json={"action": "ui.workbench_action", "payload": {"action": act}, "source": "http_probe"},
            )
            self.assertEqual(r.status_code, 403, f"expected 403 for {act}, got {r.status_code}")
            # Spoofed source must NOT bypass HTTP restriction
            r2 = client.post(
                "/api/control/command",
                json={"action": "ui.workbench_action", "payload": {"action": act}, "source": "voice_adapter_internal"},
            )
            self.assertEqual(r2.status_code, 403, f"spoofed source bypassed {act}")

        # Pure view action is allowed (returns no-UI-connected JSON, not 403)
        r_view = client.post(
            "/api/control/command",
            json={"action": "ui.workbench_action", "payload": {"action": "camera", "preset": "front"}},
        )
        self.assertEqual(r_view.status_code, 200)

        # CSWSH: cross-origin WebSocket rejected before accept
        from starlette.websockets import WebSocketDisconnect

        with self.assertRaises(WebSocketDisconnect):
            with client.websocket_connect("/ws/control", headers={"origin": "https://evil.example"}):
                pass

    def test_p1_03_control_ui_blocks_guarded_workbench_actions(self):
        adapter, cp = _make_adapter()
        for act in sorted(VOICE_GUARDED_WORKBENCH_ACTIONS | VOICE_CONTENT_PREVIEW_ACTIONS):
            res = asyncio.run(
                adapter.call_tool(
                    "gamecraft_voice_control_ui",
                    {"action": "ui.workbench_action", "payload": {"action": act}},
                )
            )
            self.assertFalse(res.get("ok"), act)
        self.assertEqual(cp.calls, [])

    def test_p1_04_high_risk_variants_all_gated_and_negations_safe(self):
        high_risk = [
            "把场景里东西全清了",
            "把地图里的东西全删了",
            "场景全清空",
            "把所有东西都清了",
            "抹掉整个场景",
            "推平整个地图",
            "摧毁所有建筑",
            "麻烦帮我清空一下场景",
            "请问能把场景清空一下吗",
            "帮我重置一下整个舞台吧",
            "帮我把这些都删掉好吗",
            "clear the whole scene",
            "delete everything then build a cabin",
            "wipe everything",
            "clear everything",
            "remove everything in the scene",
        ]
        for q in high_risk:
            ir = resolve_intent(q)
            self.assertEqual(ir["strategy"], "confirm_high_risk", f"missed high-risk: {q} -> {ir['strategy']}")

        for safe in ("别清空场景，先给我看看", "先不要写回实机，只看预览"):
            ir = resolve_intent(safe)
            self.assertEqual(ir["strategy"], "execute_local_preview", f"false-positive: {safe} -> {ir['strategy']}")

    def test_p1_05_transfer_combo_gates_before_side_effects_and_clarify_skips_snapshot(self):
        # Batch 4 (N02/N16): voice dispatch no longer runs pre-model resolve_intent() blocking; it hands off cleanly with 0 direct Studio/UI mutations.
        adapter, cp = _make_adapter(
            ui_state={"openPanels": ["creator_workbench:workbench"], "creatorWorkbench": {"open": True, "activeEditor": "workbench"}},
        )
        adapter.studio_bridge.list_studios = AsyncMock(return_value=[{"id": "s1", "name": "Demo"}])
        adapter.studio_bridge.execute_luau = AsyncMock(return_value={"ok": True, "objects": []})
        res = asyncio.run(adapter.call_tool("gamecraft_voice_dispatch", {"instruction": "把灯拉到建模编辑器然后清空整个场景"}))
        self.assertTrue(res.get("ok"))
        self.assertEqual(res.get("mode"), "awaiting_approval")
        adapter.studio_bridge.execute_luau.assert_not_awaited()
        self.assertNotIn("agent.stage_apply", [c[0] for c in cp.calls])
        self.assertNotIn("ui.workbench_action", [c[0] for c in cp.calls])

        adapter2, cp2 = _make_adapter(
            ui_state={
                "openPanels": ["creator_workbench:workbench"],
                "creatorWorkbench": {"open": True, "activeEditor": "workbench", "selectedPart": "", "stageParts": [{"name": "Trunk"}]},
            }
        )
        res2 = asyncio.run(adapter2.call_tool("gamecraft_voice_dispatch", {"instruction": "把这个调大一点"}))
        self.assertTrue(res2.get("ok"))
        self.assertEqual(res2.get("mode"), "awaiting_approval")
        self.assertNotIn("agent.stage_apply", [c[0] for c in cp2.calls])

    def test_p1_06_compound_view_content_and_interrogatives_blocked(self):
        compounds = [
            "加个圆柱顺便改金色",
            "加个方块再加个球",
            "加个方块顺手贴地",
            "加个方块顺便旋转一下",
            "来个木屋 把屋顶改红",
            "加个方块 把它放大",
            "加个方块 改红色",
            "切到正视图，然后加个方块",
            "切到正视图，顺便改红色",
            "打开线框，并把方块改大",
            "怎么加个方块",
            "为什么镜像部件",
            "能否加个方块",
        ]
        for q in compounds:
            self.assertIsNone(match_navigation(q), f"should not shortcut: {q}")

        self.assertIsNone(match_navigation("来个木屋"))
        # Mutating modeling commands must go through the backend Agent, not local shortcuts.
        for q in ("镜像部件。", "镜像部件", "加个方块", "加个方块。", "部件贴地", "复制部件", "撤销建模"):
            self.assertIsNone(match_navigation(q), f"mutating phrase must not shortcut: {q}")
        # Pure view single command still matches local navigation.
        self.assertEqual(
            match_navigation("切到正视图"),
            ("ui.workbench_action", {"action": "camera", "preset": "front"}),
        )

    def test_p1_13_extended_constraints_and_only_modify_all_four_editors(self):
        # Clean forbid_delete target ("树干", not "除树干")
        c_del = extract_constraints("把树冠改白，禁止删除树干")
        self.assertEqual(c_del, [{"target": "树干", "kind": "forbid_delete", "raw": "禁止删除树干"}])

        # 把字句, 严禁/不准, 锁定, 不要改别的, mixed EN+ZH
        self.assertTrue(any(c["target"] == "树干" for c in extract_constraints("把树冠改白，别把树干改了")))
        self.assertTrue(any(c["target"] == "灯笼" for c in extract_constraints("不要把灯笼动了")))
        self.assertTrue(any(c["target"] == "树干" for c in extract_constraints("严禁修改树干")))
        self.assertTrue(any(c["target"] == "灯笼" for c in extract_constraints("不准碰灯笼")))
        self.assertTrue(any(c["target"] == "树干" for c in extract_constraints("把树冠改白，锁定树干")))
        self.assertTrue(any(c["target"] == "别的" for c in extract_constraints("把树冠改白，不要改别的")))
        c_mix = extract_constraints("paint canopy white, keep the 灯笼")
        self.assertEqual(c_mix[0]["target"], "灯笼")
        err_mix = _validate_workbench_constraints_before_apply(
            [{"name": "LanternGlass", "color": "#fef08a"}, {"name": "Canopy", "color": "#00aa00"}],
            [{"name": "LanternGlass", "color": "#000000"}, {"name": "Canopy", "color": "#ffffff"}],
            c_mix,
        )
        self.assertIsNotNone(err_mix)
        self.assertIn("LanternGlass", err_mix)

        # only_modify whitelist across all 4 editors
        c_wb = extract_constraints("只改树冠颜色为白色")
        self.assertEqual(c_wb[0]["kind"], "only_modify")
        self.assertIsNotNone(
            _validate_workbench_constraints_before_apply(
                [{"name": "Trunk", "color": "#333333"}, {"name": "Canopy", "color": "#00aa00"}],
                [{"name": "Trunk", "color": "#ffffff"}, {"name": "Canopy", "color": "#ffffff"}],
                c_wb,
            )
        )
        self.assertIsNone(
            _validate_workbench_constraints_before_apply(
                [{"name": "Trunk", "color": "#333333"}, {"name": "Canopy", "color": "#00aa00"}],
                [{"name": "Trunk", "color": "#333333"}, {"name": "Canopy", "color": "#ffffff"}],
                c_wb,
            )
        )

        self.assertIsNotNone(
            _validate_values_constraints_before_apply(
                "vfx", {"sparks.rate": 32, "smoke.opacity": 0.2}, {"sparks.rate": 64, "smoke.opacity": 0.95},
                extract_constraints("只改火星发射率到64"),
            )
        )
        self.assertIsNotNone(
            _validate_values_constraints_before_apply(
                "entity", {"WalkSpeed": 16, "JumpHeight": 7}, {"WalkSpeed": 24, "JumpHeight": 12},
                extract_constraints("只改移速为24"),
            )
        )
        self.assertIsNotNone(
            _validate_values_constraints_before_apply(
                "map", {"maxItems": 8, "seed": 42}, {"maxItems": 12, "seed": 43},
                extract_constraints("只改数量为12"),
            )
        )

    def test_p2_english_no_selection_wb_ctx_edges_and_mutated_required(self):
        empty_ctx = {"open": True, "activeEditor": "workbench", "selectedPart": "", "stageParts": [{"name": "Trunk"}]}
        for q in ("mirror part", "duplicate this", "make it bigger", "rotate this", "delete this", "change this to red"):
            self.assertEqual(resolve_intent(q, workbench_ctx=empty_ctx)["strategy"], "clarify_target", q)

        edge_contexts = [
            {"open": True, "activeEditor": "workbench", "selectedPart": {}, "stageParts": [{"name": "Trunk"}]},
            {"open": True, "activeEditor": "workbench", "selectedPart": {"name": ""}, "stageParts": [{"name": "Trunk"}]},
            {"open": False, "activeEditor": "workbench", "selectedPart": "Trunk", "stageParts": [{"name": "Trunk"}]},
            {"open": True, "activeEditor": "workbench"},
            {"open": True, "activeEditor": "workbench", "selectedPart": "NonExistent", "stageParts": [{"name": "Trunk"}]},
        ]
        for wb in edge_contexts:
            adapter, cp = _make_adapter(ui_state={"openPanels": ["creator_workbench:workbench"], "creatorWorkbench": wb})
            res = asyncio.run(adapter.call_tool("gamecraft_voice_dispatch", {"instruction": "镜像部件"}))
            self.assertEqual(res.get("mode"), "awaiting_approval", str(wb))
            self.assertFalse(any(c[0] == "ui.workbench_action" for c in cp.calls), str(wb))

        # Omitted `mutated` field rejected by _confirmed_ui and direct model_mirror_part blocked.
        adapter_m, cp_m = _make_adapter(
            ui_state={"openPanels": ["creator_workbench:workbench"], "creatorWorkbench": {"open": True, "activeEditor": "workbench", "selectedPart": "Trunk"}},
            ack_result={"ok": True, "mutated": False, "partCount": 7},
        )
        res_block = asyncio.run(adapter_m.call_tool("gamecraft_voice_control_ui", {
            "action": "ui.workbench_action", "payload": {"action": "model_mirror_part"},
        }))
        self.assertFalse(res_block.get("ok"))
        self.assertEqual(cp_m.calls, [])
        res_m = asyncio.run(adapter_m._confirmed_ui("ui.workbench_action", {"action": "camera", "preset": "front"}))
        self.assertFalse(res_m.get("ok"))
        self.assertEqual(res_m.get("error"), "ui_ack_failed")


if __name__ == "__main__":
    unittest.main()
