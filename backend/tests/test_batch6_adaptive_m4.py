"""Batch 6 (F · M4 小范围试用) acceptance tests."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from gas.engines.adaptive_builder import AdaptiveBuildManager


class TestBatch6AdaptiveM4(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.mgr = AdaptiveBuildManager(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_creative_card_and_expansion_impact_requires_creator_decision(self) -> None:
        card = self.mgr.cards.upsert_card(
            project_id="rainy_camp",
            player_role="迷路的雨夜旅人",
            core_loop="观察灯火方向 -> 选择岔路 -> 抵达营地避雨",
            target_emotion="先紧张后安心",
            unique_rule="只能靠灯笼微光与雨声辨路",
            must_preserve=["雨夜暖光节奏", "三盏营地路灯"],
        )
        self.assertEqual(card["projectId"], "rainy_camp")
        ev = self.mgr.cards.evaluate_expansion(
            "rainy_camp",
            proposal="把场景改成正午晴天强光",
            touches=["雨夜暖光节奏", "天空盒"],
        )
        self.assertTrue(ev["ok"])
        self.assertTrue(ev["requiresCreatorDecision"])
        self.assertIn("雨夜暖光节奏", ev["conflictsWithMustPreserve"])
        self.assertEqual(ev["allowedDecisions"], ["keep", "update", "branch"])

    def test_02_insufficient_samples_falls_back_to_fixed_and_compares_same_budget(self) -> None:
        r0 = self.mgr.select_strategy(
            task_profile="new_project_with_track_record", model_id="gemini-pro", task_type="camp_playable"
        )
        self.assertEqual(r0["strategy"], "fixed_pipeline")

        self.mgr.ledger.record(
            model_id="gemini-pro", dimension="code", task_type="camp_playable",
            strategy="fixed_pipeline", first_pass=False, final_pass=True,
            rework_count=2, duration_sec=90.0, cost_usd=0.80,
        )
        for _ in range(3):
            self.mgr.ledger.record(
                model_id="gemini-pro", dimension="code", task_type="camp_playable",
                strategy="adaptive_pipeline", first_pass=True, final_pass=True,
                rework_count=0, duration_sec=55.0, cost_usd=0.65,
            )

        r1 = self.mgr.select_strategy(
            task_profile="new_project_with_track_record", model_id="gemini-pro", task_type="camp_playable"
        )
        self.assertEqual(r1["strategy"], "adaptive_pipeline")

        cmp = self.mgr.ledger.compare_strategies(task_type="camp_playable", model_id="gemini-pro")
        self.assertTrue(cmp["ok"])
        self.assertEqual(cmp["recommendedStrategy"], "adaptive_pipeline")
        self.assertEqual(cmp["adaptive_pipeline"]["samples"], 3)
        self.assertLess(cmp["adaptive_pipeline"]["avgCostUsd"], cmp["fixed_pipeline"]["avgCostUsd"])

    def test_03_simulation_preserves_passing_modules_without_claiming_real_rollback(self) -> None:
        orig = {"version": "v0.10.2-orig", "lamps": 3, "campHash": "abc123"}
        res = self.mgr.run_timeboxed_build(
            project_id="rainy_camp",
            model_id="gemini-pro",
            task_type="camp_playable",
            task_profile="clear_new_gameplay",
            original_snapshot=orig,
            budget={"maxCostUsd": 1.5, "maxDurationSec": 180.0, "maxReworks": 3},
            modules=[
                {"name": "lighting", "firstPass": True, "costUsd": 0.15, "durationSec": 10.0},
                {"name": "ui", "firstPass": True, "costUsd": 0.15, "durationSec": 10.0},
                {"name": "building", "firstPass": False, "reworkPass": True, "costUsd": 0.20, "durationSec": 15.0},
                {"name": "pathfinding", "firstPass": False, "reworkPass": True, "costUsd": 0.20, "durationSec": 15.0},
            ],
        )
        self.assertTrue(res["ok"])
        run = res["run"]
        self.assertEqual(run["preservedModules"], ["lighting", "ui"])
        self.assertEqual(run["reworkedModules"], ["building", "pathfinding"])
        self.assertEqual(run["failedModules"], [])
        self.assertEqual(run["reworkCount"], 2)
        self.assertTrue(run["simulation"] and run["simulatedPass"])
        self.assertIsNone(run["jointRegressionOk"])
        self.assertIsNone(run["actualCostUsd"])
        self.assertEqual(run["originalSnapshot"], orig)
        self.assertEqual(self.mgr.ledger.summarize()["samples"], 0)

        rb = self.mgr.rollback_to_original(run["runId"])
        self.assertFalse(rb["ok"])
        self.assertFalse(rb["rolledBackToOriginal"])
        self.assertNotIn("restoredSnapshot", rb)

    def test_empty_builds_never_upgrade_routing(self):
        for _ in range(4):
            res = self.mgr.run_timeboxed_build(project_id="p", model_id="offline", task_type="camp",
                                              modules=[], original_snapshot={})
            self.assertFalse(res["ok"])
            self.assertEqual(res["error"], "empty_build")
        self.assertEqual(self.mgr.ledger.summarize()["samples"], 0)
        self.assertEqual(self.mgr.list_runs(), [])
        self.assertEqual(self.mgr.select_strategy(task_profile="new_project_with_track_record",
                                                 model_id="offline", task_type="camp")["strategy"], "fixed_pipeline")

    def test_04_permission_and_budget_guardrails_block_purchase_publish_and_unbounded(self) -> None:
        blk = self.mgr.run_timeboxed_build(
            project_id="rainy_camp",
            model_id="gemini-pro",
            task_type="camp_playable",
            original_snapshot={"version": "v0"},
            modules=[{"name": "store_item", "firstPass": True}],
            requested_actions=["purchase", "publish_public"],
        )
        self.assertFalse(blk["ok"])
        self.assertEqual(blk["error"], "forbidden_autonomous_action")
        self.assertTrue(blk["guardrail"]["blockedRequiresHumanApproval"])
        self.assertEqual(blk["guardrail"]["blockedActions"], ["purchase", "publish_public"])

        unbounded = self.mgr.run_timeboxed_build(
            project_id="rainy_camp",
            model_id="gemini-pro",
            task_type="camp_playable",
            original_snapshot={"version": "v0"},
            modules=[{"name": "lighting", "firstPass": True}],
            budget={"maxCostUsd": 1.0, "maxDurationSec": 9999.0},
        )
        self.assertFalse(unbounded["ok"])
        self.assertEqual(unbounded["error"], "invalid_budget_bounds")


if __name__ == "__main__":
    unittest.main()
