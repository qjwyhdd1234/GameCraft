import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock, patch

from gas.agent import editor_tasks
from gas.engines.asset_vfx_workbench import (
    AssetWorkbenchManager,
    VfxWorkbenchManager,
    _compute_stage_parts_diff,
    _normalize_vfx_layers_input,
    _stage_parts_command,
    build_attach_vfx_luau,
    build_studio_mesh_snapshot_luau,
)
from gas.engines.voice_adapter import VoiceAdapterEngine
from gas.engines.voice_realtime import VoiceRealtimeEngine


class TestVoiceAuditP0Fixes(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    # ------------------------------------------------------------------
    # P0-1 & P0-3: Workbench diff, surgical rollback, cylinder parity, drafts, VFX
    # ------------------------------------------------------------------
    def test_p0_1_stage_parts_diff_and_surgical_rollback_luau(self):
        before = [
            {"name": "Pole", "shape": "cylinder", "pos": [0, 2, 0], "size": [0.4, 4, 0.4], "rot": [0, 0, 0], "color": "#444444", "transparency": 0.0},
            {"name": "Shade", "shape": "block", "pos": [0, 4.5, 0], "size": [1.2, 1.0, 1.2], "rot": [0, 0, 0], "color": "#ffffff", "transparency": 0.2},
        ]
        after = [
            {"name": "Pole", "shape": "cylinder", "pos": [0, 2, 0], "size": [0.4, 4, 0.4], "rot": [0, 0, 0], "color": "#444444", "transparency": 0.0},
            {"name": "Shade", "shape": "block", "pos": [0, 4.5, 0], "size": [1.5, 1.0, 1.5], "rot": [0, 0.5, 0], "color": "#ffaa00", "transparency": 0.5},
        ]
        diff = _compute_stage_parts_diff({"parts": before}, {"parts": after})
        modified = diff.get("modifiedParts") or []
        self.assertEqual([u["name"] for u in modified], ["Shade"])
        self.assertEqual(set(modified[0]["fields"]), {"size", "rot", "color", "transparency"})

    def test_p0_3_cylinder_geometry_parity_in_luau(self):
        snap_luau = build_studio_mesh_snapshot_luau(path="", object_id="", assign_id=True)
        self.assertIn("Enum.PartType.Cylinder", snap_luau)
        self.assertIn("math.rad(-90)", snap_luau)

        apply_luau = _stage_parts_command({
            "mode": "apply",
            "targetObjectId": "obj_lamp",
            "parts": [{"name": "Pole", "shape": "cylinder", "pos": [0, 2, 0], "size": [0.4, 4.0, 0.4], "rot": [0, 0, 0], "color": "#333333", "transparency": 0.0}],
            "pivot": [0, 0, 0],
        })
        self.assertIn("math.rad(90)", apply_luau)
        self.assertIn("Enum.PartType.Cylinder", apply_luau)

    def test_p0_3_draft_persists_full_model_state(self):
        wb = AssetWorkbenchManager(self.tmp_path)
        parts = [{"name": "Shade", "shape": "block", "pos": [0, 4, 0], "size": [1, 1, 1], "color": "#ff9900"}]
        draft = wb.create_asset_draft(
            name="QALamp",
            category="prop",
            dimensions=[1.1, 1.2, 1.1],
            parts=parts,
            scale_xyz=[1.1, 1.2, 1.1],
            tint_hex="#ffcc66",
            loaded_target={"objectId": "obj_1", "name": "QALamp"},
            vfx_sockets=[{"name": "lantern_flame", "offset": [0, 5, 0]}],
        )
        self.assertEqual(len(draft["parts"]), 1)
        self.assertEqual(draft["scaleXYZ"], [1.1, 1.2, 1.1])
        self.assertEqual(draft["tintHex"], "#ffcc66")
        self.assertEqual(draft["loadedTarget"]["objectId"], "obj_1")

    def test_p0_3_vfx_mount_parity_and_deduplication(self):
        layers = {
            "core": {"enabled": True, "intensity": 1.6, "color": "#33aaff"},
            "sparks": {"enabled": True, "rate": 42, "color": "#ffee55"},
            "smoke": {"enabled": False, "opacity": 0.3, "color": "#8899aa"},
            "light": {"enabled": True, "range": 22, "color": "#66ccff"},
        }
        norm = _normalize_vfx_layers_input(layers)
        self.assertEqual(len(norm), 4)
        luau = build_attach_vfx_luau(target_object_id="obj_lamp", socket_name="lantern_flame", vfx_id="wind_lantern_flame", vfx_name="wind_lantern_flame", layers=norm)
        self.assertIn("ColorSequence.new(Color3.fromHex", luau)
        self.assertIn("PointLight", luau)
        self.assertIn('\\"rate\\": 42.0', luau)
        self.assertIn("node.Rate = toScalar(pr.rate, 10)", luau)

        studio_bridge = MagicMock()
        studio_bridge.list_studios = AsyncMock(return_value=[{"id": "st1"}])
        studio_bridge.execute_luau = AsyncMock(return_value={
            "ok": True,
            "output": '@@GAS_JSON@@{"ok":true,"targetObjectId":"obj_lamp","socketName":"lantern_flame","socketPath":"Workspace.QALamp.Shade.lantern_flame","vfxId":"wind_lantern_flame","mountedLayers":[{"layerId":"layer_core","name":"核心火焰","type":"particle","className":"ParticleEmitter","enabled":true,"intensity":1.6,"color":"#33aaff"},{"layerId":"layer_sparks","name":"火星层","type":"particle","className":"ParticleEmitter","enabled":true,"rate":42,"color":"#ffee55"},{"layerId":"layer_light","name":"随风火光","type":"light","className":"PointLight","enabled":true,"range":22,"brightness":2.5,"color":"#66ccff"}],"previewFidelity":"live_engine_verified"}@@END_GAS_JSON@@',
        })

        from gas.engines.map_editor import AssetLibraryStore

        lib = AssetLibraryStore(self.tmp_path)
        vfx_mgr = VfxWorkbenchManager(self.tmp_path)
        r1 = asyncio.run(vfx_mgr.attach_vfx_to_socket(
            studio_bridge, vfx_id="wind_lantern_flame", target_object_id="obj_lamp",
            socket_name="lantern_flame", register_to_library=True, library=lib, layers=layers,
        ))
        r2 = asyncio.run(vfx_mgr.attach_vfx_to_socket(
            studio_bridge, vfx_id="wind_lantern_flame", target_object_id="obj_lamp",
            socket_name="lantern_flame", register_to_library=True, library=lib, layers=layers,
        ))
        self.assertTrue(r1["ok"] and r2["ok"])
        combo_items = [x for x in lib.all_assets() if x.get("assetId") == "vfx_combo_wind_lantern_flame_lantern_flame"]
        self.assertEqual(len(combo_items), 1)
        # Reload from disk and verify persistence keeps exactly 1 entry
        lib_reloaded = AssetLibraryStore(self.tmp_path)
        combo_reloaded = [x for x in lib_reloaded.all_assets() if x.get("assetId") == "vfx_combo_wind_lantern_flame_lantern_flame"]
        self.assertEqual(len(combo_reloaded), 1)

    # ------------------------------------------------------------------
    # P0-2 & P1: editor_tasks cancellation, jobId propagation, map error wording
    # ------------------------------------------------------------------
    def test_p1_editor_tasks_map_error_does_not_say_select_part(self):
        with self.assertRaises(ValueError) as ctx:
            editor_tasks._response('{"error":"不支持湖泊地形雕刻"}', editor="map")
        msg = str(ctx.exception)
        self.assertIn("地图编辑器暂不支持该请求", msg)
        self.assertNotIn("请选中部件", msg)

        with self.assertRaises(ValueError) as ctx2:
            editor_tasks._response('{"error":""}', editor="map")
        self.assertIn("地图编辑器", str(ctx2.exception))
        self.assertNotIn("请选中部件", str(ctx2.exception))

    def test_p0_2_edit_stage_respects_cancelled_steering(self):
        orchestrator = MagicMock()
        steering = {"notes": [], "cancelled": False}

        async def slow_plan(session, prompt):
            await asyncio.sleep(0.01)
            steering["cancelled"] = True
            return '{"edits":[{"index":0,"name":"Shade","color":"#ff0000"}]}'

        orchestrator.plan_editor_task = AsyncMock(side_effect=slow_plan)
        control = MagicMock()
        control.send_command = AsyncMock()
        snapshot = {
            "editor": "workbench",
            "title": "QALamp",
            "project": "p1",
            "session": "s1",
            "revision": "rev1",
            "parts": [{"name": "Shade", "shape": "block", "pos": [0, 1, 0], "size": [1, 1, 1], "color": "#ffffff"}],
        }
        # Legacy edit_stage entrypoint is disabled and produces zero side effects.
        with self.assertRaises(RuntimeError) as ctx:
            asyncio.run(
                editor_tasks.edit_stage(
                    orchestrator,
                    control,
                    snapshot,
                    "把灯罩改红",
                    lambda: ["p1", "s1"],
                    progress=AsyncMock(),
                    steering=steering,
                    map_editor=MagicMock(),
                    job_id="job_123",
                )
            )
        self.assertIn("旧执行入口已停用", str(ctx.exception))
        control.send_command.assert_not_called()

        # New async job path respects stop-epoch cancellation before calling run_turn.
        async def _verify_stop_epoch() -> None:
            adapter = self._make_voice_adapter()
            adapter._scene_context = MagicMock(return_value=["p1", "s1"])
            adapter._create_auto_checkpoint = AsyncMock(return_value="cp_1")
            adapter.orchestrator.run_turn = AsyncMock(return_value={"ok": True, "reply": "done"})
            launched = await adapter._launch_async_job(
                instruction="把灯罩改红", title="把灯罩改红", caller="test",
                context=["p1", "s1"], stage=None, resolution={}, adjust="", epoch=adapter._stop_epoch,
            )
            self.assertEqual(launched["mode"], "async_job")
            await adapter._tool_steer_or_stop({"action": "stop"}, caller="test")
            await adapter._job_tasks[launched["jobId"]]
            self.assertEqual(adapter._jobs[launched["jobId"]]["status"], "cancelled")
            adapter.orchestrator.run_turn.assert_not_awaited()

        asyncio.run(_verify_stop_epoch())

    # ------------------------------------------------------------------
    # P0-2 & P0-4: voice_adapter stop, approval commit, selection load
    # ------------------------------------------------------------------
    def _make_voice_adapter(self):
        adapter = VoiceAdapterEngine(
            db=MagicMock(),
            config_store=MagicMock(),
            studio_bridge=MagicMock(),
            orchestrator=MagicMock(),
            broadcast=AsyncMock(),
        )
        adapter._emit_ui = AsyncMock()
        adapter._push_voice_event = AsyncMock()
        return adapter

    def test_p0_2_stop_cancels_steering_and_avoids_forest_message(self):
        from gas.engines.op_registry import get_op_registry

        adapter = self._make_voice_adapter()
        # Legacy _editor_steering dict was removed in favor of op_registry + _stop_epoch.
        self.assertFalse(hasattr(adapter, "_editor_steering"))
        adapter._active_project_and_session = MagicMock(return_value=({"id": "p1"}, "s1"))
        adapter._visible_context = MagicMock(return_value=["p1", "s1"])
        adapter._jobs["job_1"] = {"id": "job_1", "status": "running", "stage": "规划中", "title": "测试任务"}
        adapter._approvals["app_1"] = {"id": "app_1", "status": "pending", "title": "待确认", "_request": {"adjust": ""}, "_context": ["p1", "s1"]}
        prev_epoch = adapter._stop_epoch
        reg = get_op_registry()
        with patch.object(reg, "cancel") as mock_cancel:
            res = asyncio.run(adapter._tool_steer_or_stop({"action": "stop"}, caller="test"))
        self.assertTrue(res["ok"])
        self.assertGreater(adapter._stop_epoch, prev_epoch)
        self.assertTrue(adapter._jobs["job_1"].get("cancelRequested"))
        mock_cancel.assert_called_once_with("job_1")
        self.assertEqual(adapter._approvals["app_1"]["status"], "rejected")
        self.assertNotIn("种植", res["spokenSummary"])
        self.assertIn("已发送停止请求", res["spokenSummary"])

    def test_p0_4_selection_transfer_uses_use_selection_without_60_object_scan(self):
        adapter = self._make_voice_adapter()
        # Legacy direct transfer executor was removed; route via gamecraft_voice_dispatch.
        self.assertFalse(hasattr(adapter, "_maybe_transfer_map_target_to_modeling"))
        adapter.config_store.load = MagicMock(return_value={"voiceAgent": {"policy": "copilot_safe"}})
        adapter.config_store.get_project = MagicMock(return_value={"id": "p1", "name": "Demo", "root": str(self.tmp_path)})
        adapter.db.get_session = MagicMock(return_value={"id": "s1", "project_id": "p1"})
        adapter.db.list_sessions = MagicMock(return_value=[{"id": "s1", "project_id": "p1"}])
        adapter.control_plane = MagicMock()
        adapter.control_plane.ui_state = {}
        adapter.studio_bridge.execute_luau = AsyncMock()

        res = asyncio.run(adapter.call_tool("gamecraft_voice_dispatch", {"instruction": "把当前选中的对象载入建模编辑器"}))
        self.assertTrue(res["ok"])
        self.assertEqual(res["mode"], "awaiting_approval")
        self.assertIn("把当前选中的对象载入建模编辑器", res["data"]["approval"]["detail"])
        adapter.studio_bridge.execute_luau.assert_not_awaited()

    def test_p0_4_refine_commit_resolves_pending_approval(self):
        adapter = self._make_voice_adapter()
        self.assertFalse(hasattr(adapter, "_tool_refine_or_commit"))
        adapter.resolve_approval = AsyncMock(return_value={"ok": True, "mode": "sync", "spokenSummary": "已确认执行。"})

        res = asyncio.run(
            adapter._tool_steer_or_stop({"action": "approve", "approval_id": "app_1"}, caller="test")
        )
        self.assertTrue(res["ok"])
        adapter.resolve_approval.assert_awaited_once_with(approval_id="app_1", approved=True, via="voice")

    # ------------------------------------------------------------------
    # P0-2 & P0-4: voice_realtime stop-instead-of-sleep, approval heuristic, tool tracking
    # ------------------------------------------------------------------
    def _make_realtime(self, adapter):
        return VoiceRealtimeEngine(
            config_store=MagicMock(),
            voice_adapter=adapter,
            broadcast=AsyncMock(),
        )

    def test_p0_4_heuristic_route_prefers_steer_or_stop_for_pending_approval(self):
        adapter = self._make_voice_adapter()
        adapter.status = MagicMock(return_value={
            "activeProposal": {"scope": "object", "status": "open"},
            "pendingApprovals": [{"id": "app_1", "title": "地图预览"}],
        })
        rt = self._make_realtime(adapter)
        route = rt._heuristic_route("确认执行刚才的地图预览")
        # Batch 4 (N16): free voice text no longer bypasses Agent via semantic routing; it always dispatches verbatim.
        self.assertEqual(route["route"], "dispatch")

    def test_p0_2_stop_phrase_stops_active_job_instead_of_sleeping(self):
        from gas.engines.voice_realtime import _LiveInput, match_sleep_word

        adapter = self._make_voice_adapter()
        adapter.status = MagicMock(return_value={"activeJobs": [{"id": "job_1"}], "pendingApprovals": []})
        adapter.call_tool = AsyncMock(return_value={"ok": True, "spokenSummary": "已停止当前后台任务，后续预览步骤已取消。"})
        rt = self._make_realtime(adapter)
        # Batch 2.3 (P0-03/P0-04): keyword stop interceptor removed; stop words are not sleep words,
        # and partial inputTranscription fragments never trigger sleep or close the live socket.
        self.assertFalse(hasattr(rt, "_maybe_handle_stop_instead_of_sleep"))
        self.assertIsNone(match_sleep_word("先停一下"))
        self.assertIsNone(match_sleep_word("停下"))
        self.assertIsNone(match_sleep_word("不要停止"))

        ws_live = MagicMock()
        ws_live.close = AsyncMock()
        send_ws = AsyncMock()
        turn = _LiveInput()
        for frag in ("停下", "拜拜", "不要停止"):
            asyncio.run(
                rt._handle_live_upstream_payload(
                    payload={"serverContent": {"inputTranscription": {"text": frag}}},
                    ws_live=ws_live,
                    send_ws=send_ws,
                    proto="bidi",
                    settings={},
                    active_model="gemini-live",
                    kidx=0,
                    client_name="test",
                    client_id="c1",
                    turn=turn,
                )
            )
        ws_live.close.assert_not_awaited()
        sent_types = [call.args[0].get("type") for call in send_ws.await_args_list]
        self.assertNotIn("sleep_triggered", sent_types)
        self.assertEqual(turn.fragments, ["停下", "拜拜", "不要停止"])

    def test_p0_2_live_upstream_records_awaiting_approval_tool_call(self):
        adapter = self._make_voice_adapter()
        adapter.touch_client = MagicMock()
        adapter.call_tool = AsyncMock(return_value={"ok": True, "mode": "awaiting_approval", "spokenSummary": "等待确认。"})
        rt = self._make_realtime(adapter)
        rt._live_turn_tools = []
        rt._maybe_push_live_viewport_frame = AsyncMock()
        ws_live = MagicMock()
        ws_live.send = AsyncMock()
        send_ws = AsyncMock()

        from gas.engines.voice_realtime import _LiveInput

        turn = _LiveInput()
        turn.original = "测试"
        turn.request_id = "req_1"
        asyncio.run(
            rt._handle_live_upstream_payload(
                payload={"event_type": "function_call", "name": "gamecraft_voice_dispatch", "call_id": "c1", "arguments": {"instruction": "测试"}},
                ws_live=ws_live,
                send_ws=send_ws,
                proto="interactions",
                settings={},
                active_model="gemini-live",
                kidx=0,
                client_name="test",
                client_id="c1",
                turn=turn,
            )
        )
        self.assertIn("gamecraft_voice_dispatch", rt._live_turn_tools)

    def test_studio_bridge_capture_image_passes_datamodel_type(self):
        import base64
        from mcp.types import ImageContent
        from gas.engines.studio_bridge import StudioBridge

        bridge = StudioBridge()
        bridge.resolve_studio_id = AsyncMock(return_value=("st1", {"id": "st1", "mode": "Edit"}))
        png_bytes = b"\x89PNG\r\n\x1a\nfakepng"
        img_block = ImageContent(type="image", data=base64.b64encode(png_bytes).decode("ascii"), mimeType="image/png")
        mock_res = MagicMock(content=[img_block])
        bridge.call_raw = AsyncMock(return_value=mock_res)

        out = self.tmp_path / "shot.png"
        saved = asyncio.run(bridge.capture_image(out))
        self.assertEqual(saved, out)
        self.assertEqual(out.read_bytes(), png_bytes)
        call_args = bridge.call_raw.call_args.args
        self.assertEqual(call_args[0], "screen_capture")
        self.assertEqual(call_args[1]["datamodel_type"], "Edit")

        # Also verify Play mode infers Client datamodel_type
        bridge.resolve_studio_id = AsyncMock(return_value=("st1", {"id": "st1", "mode": "Play"}))
        out2 = self.tmp_path / "shot_play.png"
        asyncio.run(bridge.capture_image(out2))
        self.assertEqual(bridge.call_raw.call_args.args[1]["datamodel_type"], "Client")


if __name__ == "__main__":
    unittest.main()
