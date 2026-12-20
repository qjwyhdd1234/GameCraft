"""Workbench selection, write acknowledgement and one-step undo, without a live place."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from backend.gas.engines.entity_inspector import EntityInspector
from backend.gas.engines.evolution_runner import EvolutionRunner
from backend.gas.engines.studio_bridge import StudioBridge
from backend.gas.engines.viewport_stream import ViewportStreamManager, _extract_luau_json
from backend.gas.engines.voice_navigation import match_navigation


def observed(speed=16, **extra):
    entity = dict(path="Workspace.Pilot", className="Model", id="actor", name="Pilot",
                  objectId="", component="humanoid",
                  fields={"WalkSpeed": dict(label="速度", value=speed, min=0, max=500),
                          "AutoRotate": dict(label="自动朝向", value=True)})
    return dict(ok=True, entity={**entity, **extra})


class InspectorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.studio = dict(id="studio", placeId=123, mode="Edit")
        self.bridge = Mock()
        self.bridge.list_studios = AsyncMock(return_value=[self.studio])
        self.execute = self.bridge.execute_luau = AsyncMock(return_value=observed())
        self.scope = ("project", "session")
        self.view = Mock()
        self.inspector = EntityInspector(self.bridge, lambda: self.scope, self.view)

    async def run_op(self, op, **args):
        return await self.inspector.handle({"op": op, **args})

    async def test_verified_apply_and_undo(self):
        ack = {"ok": True, "written": True}
        self.execute.side_effect = [observed(), ack, observed(27), ack, observed()]
        a = await self.run_op("inspect")
        self.view.follow_workbench_selection.assert_called_with(a["entity"])
        b = await self.run_op("apply", token=a["token"], changes={"WalkSpeed": 27})
        self.assertTrue(b["canUndo"])
        self.assertFalse((await self.run_op("undo", token=a["token"]))["ok"])
        c = await self.run_op("undo", token=b["token"])
        self.assertFalse(c["canUndo"])
        self.assertEqual(c["entity"]["fields"]["WalkSpeed"]["value"], 16)
        self.assertIn('"before": {"WalkSpeed": 27}', self.execute.await_args_list[3].args[0])
        self.assertIn('"changes": {"WalkSpeed": 16}', self.execute.await_args_list[3].args[0])
        self.assertEqual(self.execute.await_count, 5)

    async def test_stale_undo_rejected(self):
        self.execute.side_effect = [observed(), {"ok": True, "written": True}, observed(24),
                                    {"ok": False, "error": "数值已变化"}]
        a = await self.run_op("inspect")
        b = await self.run_op("apply", token=a["token"], changes={"WalkSpeed": 24})
        c = await self.run_op("undo", token=b["token"])
        self.assertFalse(c["ok"])
        self.assertIn("数值已变化", c["error"])

    async def test_readback_must_match_target_and_value(self):
        for wrong in [observed(18), observed(20, id="other"), observed(20, component="other")]:
            self.execute.side_effect = [observed(), {"ok": True, "written": True}, wrong]
            a = await self.run_op("inspect")
            b = await self.run_op("apply", token=a["token"], changes={"WalkSpeed": 20})
            self.assertFalse(b["ok"])
            self.assertNotIn(a["token"], self.inspector.snapshots)

    async def test_invalid_deltas_never_sent(self):
        token = (await self.run_op("inspect"))["token"]
        for change in ({}, {"Unknown": 1}, {"WalkSpeed": True}, {"AutoRotate": 1},
                       {"WalkSpeed": float("nan")}, {"WalkSpeed": 501}, {"WalkSpeed": -1}):
            self.assertFalse((await self.run_op("apply", token=token, changes=change))["ok"])
        self.assertEqual(self.execute.await_count, 1)

    async def test_scope_changes_block_operations(self):
        token = (await self.run_op("inspect"))["token"]
        for studios in ([], [dict(self.studio, mode="Unavailable")], [self.studio, dict(id="second")],
                        [dict(self.studio, mode="Play")], [dict(self.studio, placeId=456)]):
            self.bridge.list_studios.return_value = studios
            self.assertFalse((await self.run_op("apply", token=token, changes={"WalkSpeed": 20}))["ok"])
        self.bridge.list_studios.return_value = [self.studio]
        for scope in [("project", "new"), ("other", "session"), ("", "")]:
            self.scope = scope
            self.assertFalse((await self.run_op("apply", token=token, changes={"WalkSpeed": 20}))["ok"])
        self.assertEqual(self.execute.await_count, 1)

    async def test_list_selection_and_explicit_binding(self):
        self.execute.side_effect = [{"ok": True, "items": []}, observed(), observed(objectId="pilot-1")]
        listing = await self.run_op("list")
        self.assertFalse((await self.run_op("select", studioId="other"))["ok"])
        chosen = await self.run_op("select", studioId=listing["studioId"], path="Workspace.Pilot", id="actor")
        self.view.follow_workbench_selection.assert_called_with(chosen["entity"])
        marked = await self.run_op("bind", token=chosen["token"])
        self.assertEqual(marked["entity"]["objectId"], "pilot-1")
        self.assertFalse((await self.run_op("bind", token=marked["token"]))["ok"])

    def test_voice_target(self):
        for name in ("实体配置器", "角色编辑器", "角色属性"):
            self.assertEqual(match_navigation("打开" + name), ("ui.toggle_panel", {
                "panel": "creator_workbench", "open": True, "tab": "entity"}))

    async def test_viewport_handles_decoded_and_wrapped_selections(self):
        view = ViewportStreamManager(self.bridge)
        box = {"u1": 0.2, "v1": 0.1, "u2": 0.5, "v2": 0.6}
        target = dict(ok=True, name="Pilot", fullName="Workspace.Pilot", className="Model", box=box)
        self.execute.side_effect = [target, [box], {"output": '[{"u1":0.3}]'}, []]
        pick = await view.pick_at_uv(0.4, 0.3)
        self.assertEqual(pick["pick"], target)
        self.assertEqual(await view.refresh_tracking_boxes(), [box])
        self.assertEqual(await view.refresh_tracking_boxes(), [{"u1": 0.3}])
        self.assertEqual(await view.refresh_tracking_boxes(), [])
        self.assertEqual(_extract_luau_json('logged: {"ok":true}'), {"ok": True})
        view.follow_workbench_selection(observed(name="Next", path="Workspace.Next")["entity"])
        self.assertEqual(view.status()["activeFocus"]["fullName"], "Workspace.Next")

    async def test_viewport_skips_unavailable_studio(self):
        idle = dict(id="idle", mode="Unavailable")
        self.bridge.list_studios.return_value = [idle, self.studio]
        self.assertEqual(await StudioBridge.resolve_studio_id(self.bridge), ("studio", self.studio))
        self.bridge.list_studios.return_value = [idle]
        with self.assertRaises(RuntimeError):
            await StudioBridge.resolve_studio_id(self.bridge)

    async def test_console_proposal_always_waits_for_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            watchdog = Mock(evo_dir=root)
            watchdog.get_status.return_value = {}
            fleet = Mock()
            auth = {"authorized": True, "policy": "autonomous"}
            fleet.get_authorization.return_value = auth
            fleet.discover.return_value = {"availableIds": ["cli:test"], "authorization": auth}
            notify = AsyncMock()
            runner = EvolutionRunner(root, watchdog, fleet, notify)
            runner.confirm = AsyncMock()
            result = await runner.propose("修改面板的颜色", executor_id="cli:test", source="console",
                                          auto_execute_if_allowed=False)
            self.assertTrue(result["proposal"]["requires_confirmation"])
            self.assertEqual(result["status"], "pending_confirm")
            runner.confirm.assert_not_awaited()
            notify.assert_not_awaited()
            self.assertTrue(runner.cancel(result["proposal"]["proposal_id"])["ok"])
            self.assertEqual(runner.list_proposals()[0]["status"], "cancelled")

    async def test_native_studio_preview_preserves_full_viewport(self):
        import cv2
        import numpy as np
        from mcp.types import ImageContent
        import base64

        _, png = cv2.imencode(".png", np.zeros((128, 240, 3), dtype=np.uint8))
        image = ImageContent(type="image", mimeType="image/png", data=base64.b64encode(png).decode())
        self.bridge.call_raw = AsyncMock(return_value=Mock(content=[image]))
        raw = await StudioBridge.capture_edit_viewport(self.bridge)
        self.assertEqual(self.bridge.call_raw.await_args.args[1]["datamodel_type"], "Edit")
        self.bridge.capture_edit_viewport = AsyncMock(return_value=raw)
        view = ViewportStreamManager(self.bridge)
        await view._studio_preview_frame()
        status = view.status()
        self.assertEqual(status["backend"], "studio_preview")
        self.assertEqual((status["frameWidth"], status["frameHeight"]), (240, 128))
        self.bridge.list_studios.return_value = [self.studio, dict(self.studio, id="other")]
        with self.assertRaises(RuntimeError):
            await StudioBridge.capture_edit_viewport(self.bridge)
        self.bridge.call_raw.assert_awaited_once()
