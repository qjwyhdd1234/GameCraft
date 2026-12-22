"""Regression suite for 4dd3b51 review fixes (P0-1, P0-2, P1-1, P1-2, P1-3).

Covers:
1. P0-1a: Lost-ack deploy reconciliation never overwrites postDeployLighting with live
   scene state; manual user edits (clockTime=6.0) made during disconnect survive recovery.
2. P0-1b: Confirmed zero-write abort forces fresh baseline capture on retry deploy so
   user edits made after abort survive recovery (clockTime, fogStart, fogEnd, fogColor).
3. P0-2: Generated deploy/recover Luau protects descendants under __GAS_PLAYABLE_RAINY_CAMP__
   against user-added objects, modified managed parts, and foreign ownership.
4. P1-1: Creating 31+ draft sessions never evicts or hides active/pending/conflicted
   playable sessions across manager reload; recovery remains possible.
5. P1-2: Explicit mutation failure (warn/no-op) distinguishes mutationAttempted vs
   mutationConfirmed vs mutationVerified; visual_verified=True cannot override explicit
   failure in evaluate_hard_finish_gate; prior confirmed edits stay preserved.
6. P1-3: Signature probe replaces except TypeError retry — internal TypeError calls
   bridge execute_luau exactly once (never double-sends mutating scripts).
"""
from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from backend.tests.test_r2_0_playable_recovery import _StrictPlayableStudioDouble
from backend.tests.test_r2_4_luau_console_guard import _LegacyBridge, _WarnCapturingStubBridge
from gas.agent.tools import LocalToolExecutor
from gas.agent.workflow import evaluate_hard_finish_gate
from gas.engines.playable_template import (
    PlaytestTuningManager,
    build_rainy_night_wayfinding_luau,
    build_recover_playtest_luau,
)


class _LostAckStudio(_StrictPlayableStudioDouble):
    async def execute_luau(self, *args: Any, **kwargs: Any) -> Any:
        res = await super().execute_luau(*args, **kwargs)
        if self.calls and self.calls[-1] == "deploy":
            raise TimeoutError("lost ack after write")
        return res


class _InternalTypeErrorBridge(_WarnCapturingStubBridge):
    def __init__(self) -> None:
        super().__init__({"changed": 1}, [])
        self.calls = 0

    async def execute_luau(self, script: str, *, capture_warnings: bool = False) -> Any:
        self.calls += 1
        raise TypeError("decode failure after studio executed command")


class TestReview4dd3b51Fixes(unittest.IsolatedAsyncioTestCase):
    async def test_p0_1_lost_ack_reconcile_preserves_manual_edit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mgr = PlaytestTuningManager(root)
            studio = _LostAckStudio()
            sid = mgr.create_session(studio_id=studio.studio_id)["session"]["sessionId"]

            dep = await mgr.deploy_playable(studio, sid)
            self.assertEqual(dep["deployStatus"], "execution_unknown")
            self.assertEqual(studio.lighting["clockTime"], 0.5)

            # User manually adjusts lighting during disconnect
            studio.lighting["clockTime"] = 6.0
            studio.lighting["fogColor"] = [80, 90, 100]

            # Reload manager and reconcile
            mgr2 = PlaytestTuningManager(root)
            retry = await mgr2.deploy_playable(studio, sid)
            self.assertEqual(retry["deployStatus"], "deployed")
            self.assertTrue(retry["reconciled"])
            self.assertFalse(retry["redeployed"])
            self.assertFalse(retry["postDeployLightingConfirmed"])
            self.assertIsNone(retry["postDeployLighting"])
            self.assertEqual(retry["reconciledObservedLighting"]["clockTime"], 6.0)

            sess = mgr2.get_session(sid)
            assert sess is not None
            self.assertEqual(sess["prePlaytestBaseline"]["lighting"]["clockTime"], 14.0)
            self.assertIsNone(sess.get("postDeployLighting"))
            self.assertEqual(sess["reconciledObservedLighting"]["clockTime"], 6.0)

            rec = await mgr2.recover_session(sid, studio)
            self.assertEqual(rec["recoveryStatus"], "conflict_preserved")
            self.assertTrue(rec["readbackVerified"])
            self.assertEqual(studio.lighting["clockTime"], 6.0)
            self.assertEqual(studio.lighting["fogColor"], [80, 90, 100])
            # Untouched fields still restore cleanly to baseline
            self.assertEqual(studio.lighting["fogStart"], 0.0)
            self.assertEqual(studio.lighting["fogEnd"], 500.0)

    async def test_p0_1_aborted_deploy_recaptures_fresh_baseline_on_retry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mgr = PlaytestTuningManager(root)
            studio = _StrictPlayableStudioDouble()
            sid = mgr.create_session(studio_id=studio.studio_id)["session"]["sessionId"]

            studio.deploy_override = {"ok": False, "error": "existing_scene_conflict"}
            dep = await mgr.deploy_playable(studio, sid)
            self.assertEqual(dep["deployStatus"], "aborted")
            self.assertEqual(studio.lighting["clockTime"], 14.0)

            # User edits scene AFTER aborted zero-write attempt
            studio.lighting["clockTime"] = 6.0
            studio.lighting["fogEnd"] = 320.0
            studio.lighting["fogColor"] = [100, 120, 140]
            studio.deploy_override = None

            mgr2 = PlaytestTuningManager(root)
            retry = await mgr2.deploy_playable(studio, sid)
            self.assertEqual(retry["deployStatus"], "deployed")
            self.assertTrue(retry["postDeployLightingConfirmed"])
            sess = mgr2.get_session(sid)
            assert sess is not None
            self.assertEqual(sess["prePlaytestBaseline"]["lighting"]["clockTime"], 6.0)
            self.assertEqual(sess["prePlaytestBaseline"]["lighting"]["fogEnd"], 320.0)
            self.assertEqual(sess["prePlaytestBaseline"]["lighting"]["fogColor"], [100, 120, 140])

            rec = await mgr2.recover_session(sid, studio)
            self.assertEqual(rec["recoveryStatus"], "recovered")
            self.assertTrue(rec["readbackVerified"])
            self.assertEqual(studio.lighting["clockTime"], 6.0)
            self.assertEqual(studio.lighting["fogEnd"], 320.0)
            self.assertEqual(studio.lighting["fogColor"], [100, 120, 140])

    def test_p0_2_descendant_protection_in_generated_luau(self) -> None:
        dep_luau = build_rainy_night_wayfinding_luau({}, "sess_abc")
        self.assertIn('ground:SetAttribute("GameCraftPlayableManaged", true)', dep_luau)
        self.assertIn('ground:SetAttribute("GameCraftOrigSize", ground.Size)', dep_luau)
        self.assertIn('pit:SetAttribute("GameCraftOrigColor", pit.Color)', dep_luau)
        self.assertIn('prompt:SetAttribute("GameCraftPlayableSessionId", sid)', dep_luau)

        rec_luau = build_recover_playtest_luau(
            "sess_abc",
            {"hasServerScript": False, "hasViewScript": False},
        )
        self.assertIn("root:GetDescendants()", rec_luau)
        self.assertIn('"user_added_descendant"', rec_luau)
        self.assertIn('"descendant_modified"', rec_luau)
        self.assertIn('"descendant_ownership_mismatch"', rec_luau)
        self.assertIn("descendant_conflict", rec_luau)
        self.assertIn("GameCraftUserModified", rec_luau)
        self.assertIn("GameCraftOrigSize", rec_luau)
        self.assertIn("GameCraftOrigColor", rec_luau)
        # Ensure balanced Lua block keywords and delimiters
        stripped = re.sub(r'"(?:\\.|[^"\\])*"', '""', rec_luau)
        opens = len(re.findall(r"\b(?:if|function|do)\b", stripped))
        closes = len(re.findall(r"\bend\b", stripped))
        self.assertEqual(opens, closes)
        self.assertEqual(stripped.count("("), stripped.count(")"))
        self.assertEqual(stripped.count("{"), stripped.count("}"))

    async def test_p1_1_active_session_not_evicted_after_31_new_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mgr = PlaytestTuningManager(root)
            studio = _StrictPlayableStudioDouble()
            sid = mgr.create_session(studio_id=studio.studio_id)["session"]["sessionId"]
            dep = await mgr.deploy_playable(studio, sid)
            self.assertEqual(dep["deployStatus"], "deployed")

            for _ in range(31):
                mgr.create_session()

            self.assertTrue(any(s["sessionId"] == sid for s in mgr.list_sessions()))
            reloaded = PlaytestTuningManager(root)
            self.assertIsNotNone(reloaded.get_session(sid))
            self.assertTrue(any(s["sessionId"] == sid for s in reloaded.list_sessions()))

            rec = await reloaded.recover_session(sid, studio)
            self.assertEqual(rec["recoveryStatus"], "recovered")
            self.assertTrue(rec["readbackVerified"])
            self.assertEqual(studio.lighting["clockTime"], 14.0)

    async def test_p1_2_failed_mutation_blocks_visual_gate_and_preserves_prior_confirmed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bridge = _WarnCapturingStubBridge(None, ["未找到 J05_House_A"])
            ex = LocalToolExecutor(
                project_root=root,
                project_id="iso",
                studio_bridge=bridge,
                read_only=False,
                allow_studio=True,
            )
            fail_res = await ex.execute(
                "studio_execute_luau",
                {
                    "script": (
                        'local house = workspace:FindFirstChild("J05_House_A")\n'
                        'if not house then warn("未找到 J05_House_A"); return nil end\n'
                        "house.Color = Color3.fromRGB(150, 200, 255)\n"
                    )
                },
            )
            self.assertTrue(fail_res["mutationAttempted"])
            self.assertFalse(fail_res["mutationConfirmed"])
            self.assertFalse(fail_res["mutationVerified"])
            self.assertFalse(fail_res["mutated"])
            self.assertTrue(ex.studio_mutation_attempted)
            self.assertFalse(ex.studio_mutation_confirmed)
            self.assertFalse(ex.studio_mutated)
            self.assertTrue(ex.studio_last_mutation_failed)

            gate = await evaluate_hard_finish_gate(
                contract={"required": "visual"},
                studio_bridge=bridge,
                project_id="iso",
                project_root=root,
                executor=ex,
                user_text="调整窗户颜色",
                picks=[],
                reference_camera=None,
                cli_signals={"visual_verified": True},
                require_mutation=True,
            )
            self.assertFalse(gate["passed"])
            self.assertTrue(gate["defects"])

            # Confirmed mutation followed by failed mutation keeps studio_mutated=True
            # while still flagging studio_last_mutation_failed=True until fixed.
            bridge2 = _WarnCapturingStubBridge({"changed": 1}, [])
            ex2 = LocalToolExecutor(
                project_root=root,
                project_id="iso",
                studio_bridge=bridge2,
                read_only=False,
                allow_studio=True,
            )
            ok_res = await ex2.execute("studio_execute_luau", {"script": "workspace.Baseplate.Color = Color3.new(1,1,1)"})
            self.assertTrue(ok_res["mutationConfirmed"])
            self.assertTrue(ex2.studio_mutated)

            bridge2._warnings = ["未找到 Roof"]
            bridge2.response = None
            fail_res2 = await ex2.execute(
                "studio_execute_luau",
                {"script": 'warn("未找到 Roof"); workspace.Baseplate.Color = Color3.new(0,0,0)'},
            )
            self.assertFalse(fail_res2["mutationConfirmed"])
            self.assertTrue(ex2.studio_mutated)  # prior confirmed edit preserved
            self.assertTrue(ex2.studio_last_mutation_failed)

            gate2 = await evaluate_hard_finish_gate(
                contract={"required": "visual"},
                studio_bridge=bridge2,
                project_id="iso",
                project_root=root,
                executor=ex2,
                user_text="调整屋顶颜色",
                picks=[],
                reference_camera=None,
                cli_signals={"visual_verified": True},
                require_mutation=True,
            )
            self.assertFalse(gate2["passed"])

    async def test_p1_3_internal_type_error_does_not_double_execute(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            broken = _InternalTypeErrorBridge()
            ex = LocalToolExecutor(
                project_root=root,
                project_id="iso",
                studio_bridge=broken,
                read_only=False,
                allow_studio=True,
            )
            with self.assertRaises(TypeError):
                await ex.execute(
                    "studio_execute_luau",
                    {"script": "workspace.Baseplate.Color = Color3.new(1,1,1)"},
                )
            self.assertEqual(broken.calls, 1)

            # Legacy bridge without capture_warnings kwarg still succeeds in 1 call
            legacy = _LegacyBridge()
            ex_leg = LocalToolExecutor(
                project_root=root,
                project_id="iso",
                studio_bridge=legacy,
                read_only=False,
                allow_studio=True,
            )
            res = await ex_leg.execute(
                "studio_execute_luau",
                {"script": "workspace.Baseplate.Color = Color3.new(1,1,1)"},
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["mutationConfirmed"])


if __name__ == "__main__":
    unittest.main()
