"""R2.3 regression suite: silent no-op Luau mutation guard, world_state_snapshot counts, errorCode clarity.

Covers:
1. studio_execute_luau static warnings (additive, never hard-blocks valid Luau):
   - WorldPosition set before Parent on Attachment
   - PointLight.Position assignment
   - ChangeHistoryService:GetRecordingIds()
   - Bare pcall(...) wrapping a mutation
   - Clean mutation script emits zero warnings
2. studio_execute_luau silent no-op detection:
   - Explicit zero count dict ({"changed": 0}) -> mutationVerified=False, warning="no_confirmed_mutations"
   - Text containing "Windows not found" / "0 parts changed" -> mutationVerified=False
   - Positive mutation count ({"changed": 2}) -> mutationVerified=True, no warning
   - Read-only script -> no mutationVerified/no_confirmed_mutations noise
   - Bridge error dict preserves errorCode
3. build_world_state_snapshot top-level summary fields:
   - engineObjectCount, computedActiveCount, computedMountCount, lockedCount, counts dict
   - All existing nested keys (engineFacts, computed, constraints, envelope) preserved
4. StudioBridge.execute_luau errorCode clarity:
   - isError=True string -> dict with ok=False, isError=True, errorCode="luau_error"
   - isError=True None -> dict with ok=False, isError=True, errorCode="mcp_error"
   - isError=True unreachable -> errorCode="studio_unreachable"
   - Normal user Luau dict {"ok": False, "error": "not_found"} with isError=False -> NO errorCode added
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mcp.types import TextContent

from gas.agent.tools import LocalToolExecutor
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager, VfxWorkbenchManager
from gas.engines.creation_flow import CreationFlowManager
from gas.engines.map_editor import MapEditorEngine
from gas.engines.studio_bridge import StudioBridge


def _mcp_text(text: str, *, is_error: bool = False) -> SimpleNamespace:
    return SimpleNamespace(content=[TextContent(type="text", text=text)], isError=is_error)


class _StubStudioBridge:
    def __init__(self, response: Any = "ok", *, studio_id: str = "s1") -> None:
        self.response = response
        self.studio_id = studio_id
        self.models: dict[str, dict[str, Any]] = {}

    def has_live_connection(self) -> bool:
        return True

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [{"id": self.studio_id, "name": "123.rbxl", "mode": "Edit", "responsive": True}]

    async def execute_luau(self, script: str, studio_id: str | None = None, timeout: float = 15.0) -> Any:
        if callable(self.response):
            return self.response(script)
        return self.response

    async def capture_image(self, *args: Any, **kwargs: Any) -> Path:
        raise RuntimeError("not used in unit test")


class TestR23MutationGuard(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_exec(self, bridge: Any) -> LocalToolExecutor:
        return LocalToolExecutor(
            project_root=self.root,
            project_id="proj_r23",
            studio_bridge=bridge,
            read_only=False,
            allow_studio=True,
        )

    async def test_static_warnings_for_classic_luau_pitfalls(self) -> None:
        src = (
            "local att = Instance.new('Attachment')\n"
            "att.WorldPosition = Vector3.new(-18, 3, 0)\n"
            "att.Parent = workspace.Baseplate\n"
            "local light = Instance.new('PointLight')\n"
            "light.Position = Vector3.new(0, 2, 0)\n"
            "local ids = game:GetService('ChangeHistoryService'):GetRecordingIds()\n"
            "pcall(function() workspace.Baseplate.Color = Color3.new(1, 1, 1) end)\n"
        )
        ex = self._make_exec(_StubStudioBridge({"changed": 1}))
        res = await ex.execute("studio_execute_luau", {"script": src})
        self.assertTrue(res["ok"])
        joined = "\n".join(res.get("warnings") or [])
        self.assertIn("world_position_before_parent", joined)
        self.assertIn("light_has_no_position", joined)
        self.assertIn("nonexistent_api_get_recording_ids", joined)
        self.assertIn("silent_pcall_mutation", joined)

    async def test_clean_mutation_script_has_no_warnings(self) -> None:
        src = (
            "local att = Instance.new('Attachment')\n"
            "att.Parent = workspace.Baseplate\n"
            "att.WorldPosition = Vector3.new(0, 3, 0)\n"
            "local light = Instance.new('PointLight')\n"
            "light.Parent = att\n"
            "return {changed = 2}\n"
        )
        ex = self._make_exec(_StubStudioBridge({"changed": 2}))
        res = await ex.execute("studio_execute_luau", {"script": src})
        self.assertTrue(res["ok"])
        self.assertTrue(res["mutationVerified"])
        self.assertNotIn("warnings", res)
        self.assertNotIn("warning", res)

    async def test_silent_noop_detection_dict_and_text(self) -> None:
        src = "local w = house:FindFirstChild('Windows', true); if w then w.Color = Color3.new(1,1,0) end"
        ex1 = self._make_exec(_StubStudioBridge({"changed": 0}))
        r1 = await ex1.execute("studio_execute_luau", {"script": src})
        self.assertTrue(r1["ok"])
        self.assertFalse(r1["mutationVerified"])
        self.assertEqual(r1["warning"], "no_confirmed_mutations")
        self.assertTrue(any("no_confirmed_mutations" in w for w in r1["warnings"]))

        ex2 = self._make_exec(_StubStudioBridge("0 parts changed; Windows not found"))
        r2 = await ex2.execute("studio_execute_luau", {"script": src})
        self.assertTrue(r2["ok"])
        self.assertFalse(r2["mutationVerified"])
        self.assertEqual(r2["warning"], "no_confirmed_mutations")

    async def test_readonly_script_skips_mutation_warnings(self) -> None:
        ex = self._make_exec(_StubStudioBridge("Windows not found"))
        r = await ex.execute("studio_execute_luau", {"script": "return workspace:FindFirstChild('Windows')"})
        self.assertTrue(r["ok"])
        self.assertFalse(r["mutated"])
        self.assertNotIn("mutationVerified", r)
        self.assertNotIn("warning", r)

    async def test_bridge_error_preserves_error_code(self) -> None:
        err_resp = {"ok": False, "isError": True, "errorCode": "studio_unreachable", "error": "Target is not reachable"}
        ex = self._make_exec(_StubStudioBridge(err_resp))
        r = await ex.execute("studio_execute_luau", {"script": "workspace.Baseplate.Color = Color3.new(1,0,0)"})
        self.assertFalse(r["ok"])
        self.assertEqual(r["errorCode"], "studio_unreachable")

    async def test_world_state_snapshot_top_level_summary_fields(self) -> None:
        data_dir = self.root / "data"
        me = MapEditorEngine(data_dir)
        aw = AssetWorkbenchManager(data_dir)
        vw = VfxWorkbenchManager(data_dir)
        cf = CreationFlowManager(data_dir)
        bridge = _StubStudioBridge({"ok": True, "objects": {}})
        snap = await cf.build_world_state_snapshot(
            map_editor=me,
            asset_wb=aw,
            vfx_wb=vw,
            bridge=bridge,
            project_id="proj_r23",
        )
        self.assertTrue(snap["ok"])
        for key in ("engineObjectCount", "computedActiveCount", "computedMountCount", "lockedCount", "counts"):
            self.assertIn(key, snap)
        self.assertEqual(snap["engineObjectCount"], len(snap["engineFacts"]["objects"]))
        self.assertEqual(snap["computedActiveCount"], snap["computed"]["activeInstanceCount"])
        self.assertEqual(snap["computedMountCount"], snap["computed"]["activeVfxMountCount"])
        self.assertEqual(snap["lockedCount"], len(snap["constraints"]["lockedObjectIds"]))
        self.assertEqual(snap["counts"]["activeInstances"], snap["computedActiveCount"])
        self.assertEqual(snap["counts"]["engineObjects"], snap["engineObjectCount"])

    async def test_studio_bridge_explicit_error_codes_vs_user_luau_dict(self) -> None:
        bridge = StudioBridge()

        async def fake_list(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            return [{"id": "s1", "name": "123.rbxl", "mode": "Edit", "responsive": True}]

        bridge.list_studios = fake_list  # type: ignore[method-assign]

        # isError=True plain text -> luau_error
        async def call_err_text(*args: Any, **kwargs: Any) -> SimpleNamespace:
            return _mcp_text("attempt to index nil with 'Name'", is_error=True)

        bridge.call_raw = call_err_text  # type: ignore[method-assign]
        r1 = await bridge.execute_luau("return nil.Name")
        self.assertIsInstance(r1, dict)
        self.assertFalse(r1["ok"])
        self.assertTrue(r1["isError"])
        self.assertEqual(r1["errorCode"], "luau_error")

        # isError=True empty -> mcp_error
        async def call_err_empty(*args: Any, **kwargs: Any) -> SimpleNamespace:
            return SimpleNamespace(content=[], isError=True)

        bridge.call_raw = call_err_empty  # type: ignore[method-assign]
        r2 = await bridge.execute_luau("return 1")
        self.assertIsInstance(r2, dict)
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["errorCode"], "mcp_error")

        # isError=False user Luau JSON returning {ok: false, error: "not_found"} -> NO errorCode added
        async def call_user_dict(*args: Any, **kwargs: Any) -> SimpleNamespace:
            return _mcp_text('{"ok": false, "error": "not_found"}', is_error=False)

        bridge.call_raw = call_user_dict  # type: ignore[method-assign]
        r3 = await bridge.execute_luau("return '{\"ok\":false,\"error\":\"not_found\"}'")
        self.assertIsInstance(r3, dict)
        self.assertFalse(r3["ok"])
        self.assertNotIn("errorCode", r3)
        self.assertNotIn("isError", r3)


if __name__ == "__main__":
    unittest.main()
