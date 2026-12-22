from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.tests import test_r2_4_luau_console_guard as _warn_mod
from backend.tests import test_r2_7_cross_restart_rebind as _rebind_mod
from gas.agent.tools import LocalToolExecutor, _classify_workbench_mutation
from gas.agent.workflow import evaluate_hard_finish_gate


class TestR28UnifiedMutationGate(unittest.IsolatedAsyncioTestCase):
    async def test_structured_undo_updates_unified_flags_and_passes_gate(self) -> None:
        case = _rebind_mod.TestR27CrossRestartRebind()
        case.setUp()
        try:
            studio, _aw, _vw, _cf, _rep = await case._stage_patched_house()
            studio.write_calls = 0
            ex = LocalToolExecutor(
                project_root=case.data_dir,
                project_id="proj_A",
                studio_bridge=studio,
                read_only=False,
                allow_studio=True,
            )
            with patch("gas.config.APP_DATA_DIR", case.data_dir):
                res = await ex.execute(
                    "creation_flow_action",
                    {"action": "undo_instance_edit", "payload": {"objectId": "j05_live_house_a", "projectId": "proj_A"}},
                )
            self.assertTrue(res.get("ok"), res)
            self.assertEqual(res.get("mutationOutcome"), "confirmed_studio_mutation")
            self.assertTrue(res.get("mutationAttempted"))
            self.assertTrue(res.get("mutationConfirmed"))
            self.assertTrue(res.get("readbackVerified"))
            self.assertEqual(studio.parts["WindowLeft"]["color"], "#93c5fd")
            self.assertTrue(ex.studio_mutated)
            self.assertTrue(ex.studio_mutation_confirmed)
            self.assertFalse(ex.studio_last_mutation_failed)

            verdict = await evaluate_hard_finish_gate(
                contract={"required": "visual"},
                studio_bridge=studio,
                project_id="proj_A",
                project_root=case.data_dir,
                executor=ex,
                user_text="撤销窗户修改",
                picks=[],
                reference_camera=None,
                cli_signals={"visual_verified": True},
                require_mutation=True,
            )
            self.assertTrue(verdict.get("passed"), verdict)
        finally:
            case.tearDown()

    async def test_warn_missing_target_fails_gate_for_both_require_mutation_flags(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bridge = _warn_mod._WarnCapturingStubBridge(None, ["未找到 J05_House_A"])
            ex = LocalToolExecutor(
                project_root=Path(td),
                project_id="iso",
                studio_bridge=bridge,
                read_only=False,
                allow_studio=True,
            )
            res = await ex.execute(
                "studio_execute_luau",
                {
                    "script": (
                        'local house = workspace:FindFirstChild("J05_House_A")\n'
                        'if not house then warn("未找到 J05_House_A"); return nil end\n'
                        "house.Color = Color3.fromRGB(150, 200, 255)\n"
                    )
                },
            )
            self.assertFalse(res.get("mutationVerified"))
            self.assertTrue(ex.studio_last_mutation_failed)
            self.assertFalse(ex.studio_mutated)

            for flag in (True, False):
                verdict = await evaluate_hard_finish_gate(
                    contract={"required": "visual"},
                    studio_bridge=bridge,
                    project_id="iso",
                    project_root=Path(td),
                    executor=ex,
                    user_text="调整窗户颜色",
                    picks=[],
                    reference_camera=None,
                    cli_signals={"visual_verified": True},
                    require_mutation=flag,
                )
                self.assertFalse(verdict.get("passed"), f"Expected gate failure when require_mutation={flag}: {verdict}")

    async def test_readonly_and_offline_workbench_actions_do_not_mark_studio_mutated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            ex = LocalToolExecutor(
                project_root=data_dir,
                project_id="iso",
                studio_bridge=None,
                read_only=False,
                allow_studio=True,
            )
            with patch("gas.config.APP_DATA_DIR", data_dir):
                r_ro = await ex.execute("map_editor_action", {"action": "catalog", "payload": {}})
                r_draft = await ex.execute(
                    "asset_workbench_action",
                    {"action": "create_draft", "payload": {"name": "Lantern", "category": "props", "parts": [
                        dict(name="Light", shape="ball", pos=[0, 1, 0], size=[1, 1, 1], color="#ffffff")]}},
                )
                r_snap = await ex.execute("creation_flow_action", {"action": "world_state_snapshot", "payload": {}})

            self.assertTrue(r_ro.get("ok"))
            self.assertEqual(r_ro.get("mutationOutcome"), "read_only")
            self.assertTrue(r_draft.get("ok"))
            self.assertEqual(r_draft.get("mutationOutcome"), "offline_draft")
            self.assertTrue(r_snap.get("ok"))
            self.assertEqual(r_snap.get("mutationOutcome"), "read_only")

            self.assertFalse(ex.studio_touched)
            self.assertFalse(ex.studio_mutated)
            self.assertFalse(ex.studio_mutation_confirmed)
            self.assertFalse(ex.studio_last_mutation_failed)

    def test_canonical_receipt_classifications(self) -> None:
        self.assertEqual(
            _classify_workbench_mutation("creation_flow_action", "world_state_snapshot", {}, {"ok": True})["outcome"],
            "read_only",
        )
        self.assertEqual(
            _classify_workbench_mutation("creation_flow_action", "writeback_to_map", {}, {"ok": True, "offlineOnly": True})["outcome"],
            "offline_draft",
        )
        self.assertEqual(
            _classify_workbench_mutation("creation_flow_action", "writeback_to_map", {}, {"ok": True, "readbackVerified": False})["outcome"],
            "unknown",
        )
        self.assertEqual(
            _classify_workbench_mutation("map_editor_action", "scatter_apply", {}, {"ok": True, "applied": ["a"], "failed": ["b"]})["outcome"],
            "partial",
        )
        self.assertEqual(
            _classify_workbench_mutation("creation_flow_action", "undo_instance_edit", {}, {"ok": False, "error": "place_file_mismatch"})["outcome"],
            "failed",
        )
        self.assertEqual(
            _classify_workbench_mutation("creation_flow_action", "undo_instance_edit", {}, {"ok": True, "noOp": True})["outcome"],
            "no_op",
        )
        self.assertEqual(
            _classify_workbench_mutation("creation_flow_action", "undo_instance_edit", {}, {"ok": True, "readbackVerified": True})["outcome"],
            "confirmed_studio_mutation",
        )


if __name__ == "__main__":
    unittest.main()
