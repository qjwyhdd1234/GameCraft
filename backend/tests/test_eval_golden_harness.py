"""Unit & integration tests for the repeatable 10-case Golden Eval harness & comparator."""

from __future__ import annotations

import copy
import unittest

from gas.evals import (
    GOLDEN_CASE_IDS,
    compare_reports,
    format_comparison_markdown,
    measure_aci_and_cache_profile,
    run_offline_golden_suite,
)


class TestGoldenEvalHarness(unittest.TestCase):
    def test_offline_golden_cases_all_pass(self) -> None:
        report = run_offline_golden_suite(label="test_baseline")
        expected_total = len(GOLDEN_CASE_IDS)
        self.assertEqual(expected_total, 26)
        for must_have in (
            "E15_creative_question_card_dual_mode",
            "E16_stage2_to_4_vertical_closure",
            "E17_cross_turn_discovery_and_asset_reuse",
            "E18_mixed_read_batch_barrier_and_cancel",
            "E19_mcp_image_ingest_zero_host_path_leak",
            "E20_pixelspec_and_sfx_ergonomics_guards",
            "E21_godot4_cas_conflict_and_restart_recovery",
            "E22_ten_turn_marathon_human_collab_continuity",
            "E23_exec_run_sandbox_rejection",
            "E24_native_multimodal_image_passthrough",
            "E25_godot4_project_create_and_readback",
            "E26_locked_project_file_rejection",
        ):
            self.assertIn(must_have, GOLDEN_CASE_IDS)
        self.assertEqual(report["summary"]["total"], expected_total)
        self.assertEqual(set(report["cases"].keys()), set(GOLDEN_CASE_IDS))
        failed = {cid: r for cid, r in report["cases"].items() if not r.get("passed")}
        self.assertEqual(failed, {}, f"Golden cases failed: {failed}")
        self.assertTrue(report["cases"]["E15_creative_question_card_dual_mode"]["passed"])
        self.assertTrue(report["cases"]["E16_stage2_to_4_vertical_closure"]["passed"])
        self.assertTrue(report["cases"]["E22_ten_turn_marathon_human_collab_continuity"]["passed"])
        self.assertEqual(report["summary"]["passed"], expected_total)
        self.assertEqual(report["summary"]["failed"], 0)

        # ACI profile captures all 4 platforms and all 3 native adapters
        aci = report["aciProfile"]
        for ek in ("roblox", "web", "mini_wx", "mini_tt"):
            self.assertIn(ek, aci["platforms"])
            self.assertGreater(aci["platforms"][ek]["toolCount"], 0)
            self.assertGreater(aci["platforms"][ek]["openaiResponsesEstTokens"], 0)
        for ad in ("anthropic", "openai_responses", "gemini_native"):
            self.assertIn(ad, aci["adapterPrefixStability"])
        self.assertTrue(aci["adapterPrefixStability"]["anthropic"]["hasRollingHistoryBreakpoint"])
        self.assertLessEqual(aci["adapterPrefixStability"]["anthropic"]["cacheControlCount"], 3)

    def test_comparator_computes_tool_token_cache_and_regression_deltas(self) -> None:
        base = {
            "label": "before",
            "summary": {"total": 10, "passed": 10, "failed": 0},
            "aciProfile": {
                "platforms": {
                    "web": {"toolCount": 69, "openaiResponsesEstTokens": 7000},
                    "roblox": {"toolCount": 60, "openaiResponsesEstTokens": 6000},
                },
                "adapterPrefixStability": {
                    "anthropic": {"systemPrefixStable": False, "hasExplicitCacheControl": False},
                    "openai_responses": {"systemPrefixStable": False, "hasPromptCacheKey": False},
                    "gemini_native": {"systemPrefixStable": False},
                },
            },
            "cases": {cid: {"passed": True} for cid in GOLDEN_CASE_IDS},
        }
        cand = copy.deepcopy(base)
        cand["label"] = "after"
        cand["aciProfile"]["platforms"]["web"] = {"toolCount": 16, "openaiResponsesEstTokens": 2100}
        cand["aciProfile"]["platforms"]["roblox"] = {"toolCount": 16, "openaiResponsesEstTokens": 2000}
        cand["aciProfile"]["adapterPrefixStability"]["anthropic"] = {
            "systemPrefixStable": True,
            "hasExplicitCacheControl": True,
        }
        cand["aciProfile"]["adapterPrefixStability"]["openai_responses"] = {
            "systemPrefixStable": True,
            "hasPromptCacheKey": True,
        }
        cand["aciProfile"]["adapterPrefixStability"]["gemini_native"] = {"systemPrefixStable": True}

        delta = compare_reports(base, cand)
        self.assertEqual(delta["regressions"], [])
        self.assertEqual(delta["platforms"]["web"]["toolCountDelta"], -53)
        self.assertEqual(delta["platforms"]["web"]["schemaTokensDeltaPct"], -70.0)
        self.assertFalse(delta["adapters"]["anthropic"]["prefixStableBefore"])
        self.assertTrue(delta["adapters"]["anthropic"]["prefixStableAfter"])
        self.assertTrue(delta["adapters"]["anthropic"]["cacheHintAfter"])

        md = format_comparison_markdown(delta)
        self.assertIn("`before` → `after`", md)
        self.assertIn("-70.0%", md)

    def test_measure_aci_profile_deterministic(self) -> None:
        a = measure_aci_and_cache_profile()
        b = measure_aci_and_cache_profile()
        self.assertEqual(a["platforms"], b["platforms"])


if __name__ == "__main__":
    unittest.main()
