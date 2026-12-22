from __future__ import annotations

import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.tests import test_r2_4_luau_console_guard as _warn_mod
from gas.agent.tools import LocalToolExecutor
from gas.agent.workflow import evaluate_hard_finish_gate
from gas.engines.creation_flow import CreationFlowManager


def _make_tree_map() -> dict[str, dict]:
    return {
        "tree_1": {
            "objectId": "tree_1",
            "name": "MapleTree_1",
            "pivot": [-10.0, 0.0, 0.0],
            "rotY": 0.0,
            "parts": [
                {"name": "Trunk", "color": "#6b4423", "size": [1.5, 6.0, 1.5], "localPos": [0, 3, 0]},
                {"name": "CanopyLower", "color": "#2e7d32", "size": [6.0, 2.0, 6.0], "localPos": [0, 6, 0]},
                {"name": "CanopyUpper", "color": "#388e3c", "size": [4.5, 2.0, 4.5], "localPos": [0, 8, 0]},
                {"name": "CanopyTip", "color": "#4caf50", "size": [2.5, 1.8, 2.5], "localPos": [0, 9.8, 0]},
            ],
            "lights": [],
        },
        "tree_2": {
            "objectId": "tree_2",
            "name": "MapleTree_2",
            "pivot": [10.0, 0.0, 0.0],
            "rotY": 0.0,
            "parts": [
                {"name": "Trunk", "color": "#6b4423", "size": [1.5, 6.0, 1.5], "localPos": [0, 3, 0]},
                {"name": "CanopyLower", "color": "#2e7d32", "size": [6.0, 2.0, 6.0], "localPos": [0, 6, 0]},
                {"name": "CanopyUpper", "color": "#388e3c", "size": [4.5, 2.0, 4.5], "localPos": [0, 8, 0]},
                {"name": "CanopyTip", "color": "#4caf50", "size": [2.5, 1.8, 2.5], "localPos": [0, 9.8, 0]},
            ],
            "lights": [],
        },
    }


class _SpatialDiffStubBridge:
    supports_spatial_diff = True

    def __init__(self, initial_objects: dict[str, dict]):
        self.objects = copy.deepcopy(initial_objects)
        self.calls: list[str] = []
        self._next_mut: callable | None = None

    def set_next_mutation(self, fn) -> None:
        self._next_mut = fn

    def has_live_connection(self) -> bool:
        return True

    async def list_studios(self, *args, **kwargs):
        return [{"id": "sid_live", "name": "123.rbxl", "mode": "Edit", "responsive": True}]

    async def resolve_studio_id(self):
        return "sid_live", {}

    async def execute_luau(self, script: str, timeout: int = 30, capture_warnings: bool = False):
        self.calls.append(script)
        if "GetDescendants" in script and "GameCraftObjectId" in script:
            return {"ok": True, "objects": copy.deepcopy(self.objects)}
        if self._next_mut is not None:
            fn = self._next_mut
            self._next_mut = None
            fn(self.objects)
        return {"ok": True, "changed": 1}

    def consume_last_console_warnings(self) -> list[str]:
        return []

    async def capture_image(self, out_path: Path):
        raise RuntimeError("Viewport capture disabled in headless mode")


class TestR29LLMGapClosure(unittest.IsolatedAsyncioTestCase):
    async def test_non_spatial_stub_makes_zero_extra_execute_luau_calls(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            stub = _warn_mod._WarnCapturingStubBridge({"ok": True, "changed": 1}, [])
            call_count = 0
            orig_exec = stub.execute_luau

            async def _counting_exec(script: str, *, capture_warnings: bool = False):
                nonlocal call_count
                call_count += 1
                return await orig_exec(script, capture_warnings=capture_warnings)

            stub.execute_luau = _counting_exec  # type: ignore[method-assign]
            ex = LocalToolExecutor(
                project_id="iso",
                project_root=Path(td),
                studio_bridge=stub,
                read_only=False,
                allow_studio=True,
                user_text="把窗户颜色改成暖黄色",
            )
            r = await ex.execute("studio_execute_luau", {"script": "workspace.Win.Color = Color3.new(1,1,0)"})
            self.assertTrue(r.get("ok"))
            self.assertEqual(call_count, 1)
            self.assertFalse(ex.spatial_readback_verified)

    async def test_silent_noop_luau_caught_by_live_spatial_diff(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            bridge = _SpatialDiffStubBridge(_make_tree_map())
            # No mutation applied to bridge.objects -> zero_live_studio_diff
            ex = LocalToolExecutor(
                project_id="iso",
                project_root=data_dir,
                studio_bridge=bridge,
                read_only=False,
                allow_studio=True,
                user_text="窗户颜色还是原来那个好看，帮我改回去",
            )
            with patch("gas.config.APP_DATA_DIR", data_dir):
                res = await ex.execute(
                    "studio_execute_luau",
                    {"script": "workspace.Win.Color = Color3.fromRGB(150,200,255); return {ok=true, changed=1}"},
                )
            self.assertFalse(res.get("mutationVerified"))
            self.assertEqual(res.get("warning"), "zero_live_studio_diff")
            self.assertFalse(res.get("mutationConfirmed"))
            self.assertTrue(ex.studio_last_mutation_failed)
            self.assertTrue(ex.spatial_readback_verified)

            verdict = await evaluate_hard_finish_gate(
                contract={"required": "visual"},
                studio_bridge=bridge,
                project_id="iso",
                project_root=data_dir,
                executor=ex,
                user_text=ex.user_text,
                picks=[],
                reference_camera=None,
                require_mutation=False,
            )
            self.assertFalse(verdict.get("passed"))

    async def test_over_mutation_detected_recorded_and_cleared_after_restore(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            bridge = _SpatialDiffStubBridge(_make_tree_map())
            ex = LocalToolExecutor(
                project_id="iso",
                project_root=data_dir,
                studio_bridge=bridge,
                read_only=False,
                allow_studio=True,
                user_text="把左边这棵枫树最上面两层树冠改成秋天的红橙色，树干和底层树叶别动，右边那棵树也别动。",
            )

            # Step 1: over-mutate CanopyLower along with CanopyUpper & CanopyTip
            def _over_mut(objs: dict) -> None:
                for p in objs["tree_1"]["parts"]:
                    if p["name"].startswith("Canopy"):
                        p["color"] = "#c85014"

            bridge.set_next_mutation(_over_mut)
            with patch("gas.config.APP_DATA_DIR", data_dir):
                res1 = await ex.execute(
                    "studio_execute_luau",
                    {"script": "for _,p in pairs(tree:GetDescendants()) do if p.Name:find('Canopy') then p.Color = c end end"},
                )
            self.assertTrue(res1.get("preservationViolations"))
            self.assertTrue(ex.studio_over_mutation_defects)
            # Raw edit history must have been persisted for future revert turns
            hist = CreationFlowManager(data_dir).get_instance_edit_history(object_id="tree_1")
            self.assertTrue(hist.get("hasExactHistory"), hist)

            gate_fail = await evaluate_hard_finish_gate(
                contract={"required": "visual"},
                studio_bridge=bridge,
                project_id="iso",
                project_root=data_dir,
                executor=ex,
                user_text=ex.user_text,
                picks=[],
                reference_camera=None,
                cli_signals={"visual_verified": True},
                require_mutation=False,
            )
            self.assertFalse(gate_fail.get("passed"))

            # Step 2: restore CanopyLower back to #2e7d32 -> cumulative turn_diff clears defect!
            def _restore_lower(objs: dict) -> None:
                for p in objs["tree_1"]["parts"]:
                    if p["name"] == "CanopyLower":
                        p["color"] = "#2e7d32"

            bridge.set_next_mutation(_restore_lower)
            with patch("gas.config.APP_DATA_DIR", data_dir):
                res2 = await ex.execute(
                    "studio_execute_luau",
                    {"script": "tree.CanopyLower.Color = Color3.fromHex('#2e7d32')"},
                )
            self.assertFalse(res2.get("preservationViolations"))
            self.assertEqual(ex.studio_over_mutation_defects, [])

    async def test_headless_capture_failure_falls_back_to_live_spatial_readback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            bridge = _SpatialDiffStubBridge(_make_tree_map())
            ex = LocalToolExecutor(
                project_id="iso",
                project_root=data_dir,
                studio_bridge=bridge,
                read_only=False,
                allow_studio=True,
                user_text="把左边这棵枫树最上面两层树冠改成秋天的红橙色",
            )

            def _valid_mut(objs: dict) -> None:
                for p in objs["tree_1"]["parts"]:
                    if p["name"] in ("CanopyUpper", "CanopyTip"):
                        p["color"] = "#c85014"

            bridge.set_next_mutation(_valid_mut)
            with patch("gas.config.APP_DATA_DIR", data_dir):
                await ex.execute("studio_execute_luau", {"script": "tree.CanopyUpper.Color = c"})
                cap = await ex.execute("studio_capture_snapshot", {"preset": "current"})
            self.assertFalse(cap.get("ok"))
            self.assertTrue(cap.get("captureUnavailable"))
            self.assertIn("inspect_instance_spatial", cap.get("guidance", ""))
            self.assertTrue(ex.capture_unavailable)

            with patch(
                "gas.agent.workflow.capture_studio_spatial_snapshot",
                side_effect=RuntimeError("headless capture disabled"),
            ):
                verdict = await evaluate_hard_finish_gate(
                    contract={"required": "visual"},
                    studio_bridge=bridge,
                    project_id="iso",
                    project_root=data_dir,
                    executor=ex,
                    user_text=ex.user_text,
                    picks=[],
                    reference_camera=None,
                    require_mutation=True,
                )
            self.assertTrue(verdict.get("passed"), verdict)
            self.assertEqual(verdict.get("evidenceKind"), "live_spatial_readback")


if __name__ == "__main__":
    unittest.main()
