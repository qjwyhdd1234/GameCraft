"""Tests for Future-Proof Model-Strength Adaptive Tool Strategy (S1-S5+),
Per-Capability Matrix, Universal 2-Level Skill Pruning, Exploration Probe & Dynamic Stage Collapse.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from gas.agent.domain_workflows import (
    MODELING_SUBTOPIC_SKILLS,
    build_domain_stage_plan,
    build_domain_workflow_prompt,
    build_stage_execution_footer,
    classify_workflow_domain,
)
from gas.agent.model_strength import (
    adapt_skill_markdown_for_strength,
    collapse_stages_for_strength,
    infer_base_model_tier,
    record_turn_outcome_to_ledger,
    resolve_capability_matrix,
    resolve_model_strength_profile,
)

ROOT = Path(__file__).resolve().parents[2]


class TestModelStrengthAdaptation(unittest.TestCase):
    def test_base_model_tier_inference_caps_at_s4(self) -> None:
        self.assertEqual(infer_base_model_tier("gemini-2.5-flash"), "S1_S2")
        self.assertEqual(infer_base_model_tier("gpt-4o-mini"), "S1_S2")
        self.assertEqual(infer_base_model_tier("claude-haiku-4-5"), "S1_S2")
        self.assertEqual(infer_base_model_tier("claude-opus-5-5"), "S4")
        self.assertEqual(infer_base_model_tier("gemini-2.5-pro"), "S4")
        self.assertEqual(infer_base_model_tier("gpt-5"), "S4")
        self.assertEqual(infer_base_model_tier("claude-sonnet-4-5", effort="high"), "S4")
        # Unknown / future models start safely at S3 and earn S4/S5_PLUS purely from verified runs
        self.assertEqual(infer_base_model_tier("future-leap-v9"), "S3")
        self.assertEqual(infer_base_model_tier(""), "S3")

    def test_per_capability_independent_unlocking_for_unknown_future_model(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ldir = Path(td)
            model = "future-leap-v9"
            # 4 perfect verified runs in gameplay_system (dimension = code)
            for _ in range(4):
                record_turn_outcome_to_ledger(
                    model_name=model,
                    domain="gameplay_system",
                    strategy="balanced_scaffold",
                    first_pass=True,
                    final_pass=True,
                    rework_count=0,
                    duration_sec=12.0,
                    ledger_dir=ldir,
                )
            # Only 3 shaky runs in scene_prop_foliage (dimension = visual)
            for _ in range(3):
                record_turn_outcome_to_ledger(
                    model_name=model,
                    domain="scene_prop_foliage",
                    strategy="balanced_scaffold",
                    first_pass=False,
                    final_pass=False,
                    rework_count=2,
                    duration_sec=25.0,
                    ledger_dir=ldir,
                )

            matrix = resolve_capability_matrix(model, ledger_dir=ldir)
            self.assertEqual(matrix["code"]["tier"], "S5_PLUS")
            self.assertEqual(matrix["visual"]["tier"], "S1_S2")
            self.assertEqual(matrix["spatial"]["tier"], "S3")
            self.assertEqual(matrix["tool_use"]["tier"], "S3")

            code_prof = resolve_model_strength_profile(model, "gameplay_system", ledger_dir=ldir)
            self.assertEqual(code_prof["tier"], "S5_PLUS")
            self.assertEqual(code_prof["skillMode"], "goal_only")
            self.assertTrue(code_prof["dynamicStageCollapse"])
            self.assertEqual(code_prof["stageMaxSteps"], 24)

            vis_prof = resolve_model_strength_profile(model, "scene_prop_foliage", ledger_dir=ldir)
            self.assertEqual(vis_prof["tier"], "S1_S2")
            self.assertFalse(vis_prof["dynamicStageCollapse"])
            self.assertEqual(vis_prof["stageMaxSteps"], 10)

    def test_controlled_exploration_probe_and_instant_safety_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ldir = Path(td)
            # Frontier S4 model gets 2 perfect zero-rework runs in map_level (spatial) -> triggers S5_PLUS probe
            for _ in range(2):
                record_turn_outcome_to_ledger(
                    model_name="gemini-2.5-pro",
                    domain="map_level",
                    strategy="autonomous_batch",
                    first_pass=True,
                    final_pass=True,
                    rework_count=0,
                    duration_sec=18.0,
                    ledger_dir=ldir,
                )
            probe_prof = resolve_model_strength_profile("gemini-2.5-pro", "map_level", ledger_dir=ldir)
            self.assertEqual(probe_prof["tier"], "S5_PLUS")
            self.assertTrue(probe_prof["explorationProbe"])
            self.assertTrue(probe_prof["dynamicStageCollapse"])

            # If that probe turn encounters rework/failure -> immediate next turn snaps back safely!
            record_turn_outcome_to_ledger(
                model_name="gemini-2.5-pro",
                domain="map_level",
                strategy="exploration_probe",
                first_pass=False,
                final_pass=True,
                rework_count=1,
                duration_sec=30.0,
                ledger_dir=ldir,
            )
            fallback_prof = resolve_model_strength_profile("gemini-2.5-pro", "map_level", ledger_dir=ldir)
            self.assertNotEqual(fallback_prof["tier"], "S5_PLUS")
            self.assertFalse(fallback_prof["explorationProbe"])
            self.assertFalse(fallback_prof["dynamicStageCollapse"])

    def test_universal_two_level_skill_pruning_across_all_12_and_future_skills(self) -> None:
        s3 = resolve_model_strength_profile("unknown-s3-model", "scene_prop_foliage")
        s4 = resolve_model_strength_profile("claude-opus-5-5", "scene_prop_foliage")
        s5 = {**s4, "tier": "S5_PLUS", "skillMode": "goal_only", "dynamicStageCollapse": True}

        for skill in MODELING_SUBTOPIC_SKILLS:
            raw = (ROOT / "knowledge" / skill["file"]).read_text(encoding="utf-8")
            kept_s3 = adapt_skill_markdown_for_strength(raw, s3)
            pruned_s4 = adapt_skill_markdown_for_strength(raw, s4)
            pruned_s5 = adapt_skill_markdown_for_strength(raw, s5)

            # S3 keeps all 5 sections intact
            self.assertIn("## 1. 全流程步骤", kept_s3)
            self.assertIn("## 4. 当前阶段（S1–S3）避坑要点", kept_s3)

            # S4 prunes Section 4 only, keeps Sections 1, 2, 3, 5
            self.assertIn("## 1. 全流程步骤", pruned_s4)
            self.assertIn("## 2. 常青品质与审美标准", pruned_s4)
            self.assertIn("## 3. 量化参数与反模式", pruned_s4)
            self.assertNotIn("## 4. 当前阶段（S1–S3）避坑要点", pruned_s4)
            self.assertIn("## 5. 专属实机验收红线", pruned_s4)
            self.assertLess(len(pruned_s4), len(raw))

            # S5_PLUS prunes BOTH Section 1 AND Section 4, keeps Sections 2, 3, 5 immutable!
            self.assertNotIn("## 1. 全流程步骤", pruned_s5)
            self.assertIn("Goal-Only", pruned_s5)
            self.assertIn("## 2. 常青品质与审美标准", pruned_s5)
            self.assertIn("## 3. 量化参数与反模式", pruned_s5)
            self.assertNotIn("## 4. 当前阶段（S1–S3）避坑要点", pruned_s5)
            self.assertIn("## 5. 专属实机验收红线", pruned_s5)
            self.assertLess(len(pruned_s5), len(pruned_s4))

        # Verify universal pruning on any future domain Skill (e.g. Map/Level)
        future_skill = (
            "# 地图专项 Skill：视线与地标引导\n\n"
            "## 1. 全流程步骤\n1. 先放远景地标\n2. 再切开主路视线走廊\n\n"
            "## 2. 常青品质与审美标准\n- 出生点首屏必须直见主地标。\n\n"
            "## 3. 量化参数与反模式\n- 严禁树墙堵死首屏 15 studs。\n\n"
            "## 4. 当前阶段（S1–S3）避坑要点\n- 防止脚本忘记把摄像头归位 Custom。\n\n"
            "## 5. 专属实机验收红线\n- 首屏截图必须清晰看见主地标。\n"
        )
        p4 = adapt_skill_markdown_for_strength(future_skill, s4)
        p5 = adapt_skill_markdown_for_strength(future_skill, s5)
        self.assertIn("先放远景地标", p4)
        self.assertNotIn("防止脚本忘记把摄像头归位", p4)
        self.assertNotIn("先放远景地标", p5)
        self.assertNotIn("防止脚本忘记把摄像头归位", p5)
        self.assertIn("出生点首屏必须直见主地标", p5)
        self.assertIn("首屏截图必须清晰看见主地标", p5)

    def test_dynamic_stage_collapse_preserves_stage0_and_final_qa_gate(self) -> None:
        dom = classify_workflow_domain("用 Blender 从零建一个重甲守夜人角色模型")
        stages = build_domain_stage_plan(dom, "用 Blender 从零建一个重甲守夜人角色模型", has_reference=False)
        # Stage 0 + 4 intermediate modeling stages + Final assembly/bake QA stage = 6 stages
        self.assertGreaterEqual(len(stages), 5)
        self.assertEqual(stages[0]["id"], "stage_0_concept")
        self.assertEqual(stages[-1]["id"], "final_assembly_bake")

        # S4 does NOT collapse stages
        s4 = resolve_model_strength_profile("claude-opus-5-5", "character_outfit")
        self.assertEqual(len(collapse_stages_for_strength(stages, s4)), len(stages))

        # S5_PLUS collapses intermediate stages into 1 autonomous execution stage, preserving Stage 0 and Final QA!
        s5 = {**s4, "tier": "S5_PLUS", "skillMode": "goal_only", "dynamicStageCollapse": True}
        collapsed = collapse_stages_for_strength(stages, s5)
        self.assertEqual(len(collapsed), 3)
        self.assertEqual(collapsed[0]["id"], "stage_0_concept")
        self.assertEqual(collapsed[1]["id"], "s5_collapsed_autonomous_exec")
        self.assertEqual(collapsed[2]["id"], "final_assembly_bake")
        self.assertEqual([s["index"] for s in collapsed], [1, 2, 3])

    def test_prompt_and_footer_reflect_s1_s4_s5_tiers(self) -> None:
        dom = classify_workflow_domain("用 Blender 做一棵风格化松树模型")
        prompt_light = build_domain_workflow_prompt(dom, user_text="用 Blender 做一棵风格化松树模型", model_name="gemini-2.5-flash")
        prompt_s4 = build_domain_workflow_prompt(dom, user_text="用 Blender 做一棵风格化松树模型", model_name="gemini-2.5-pro")
        s5_prof = {
            **resolve_model_strength_profile("gemini-2.5-pro", "scene_prop_foliage"),
            "tier": "S5_PLUS",
            "label": "未来质变自主档（S5+ Goal-Only）",
            "skillMode": "goal_only",
            "toolStrategy": "goal_only_autonomous",
            "stageMaxSteps": 24,
            "dynamicStageCollapse": True,
        }
        prompt_s5 = build_domain_workflow_prompt(
            dom, user_text="用 Blender 做一棵风格化松树模型", strength_profile=s5_prof
        )

        self.assertIn("轻量稳健档（S1–S2）", prompt_light)
        self.assertIn("强模型快车道（S4）", prompt_s4)
        self.assertIn("S5+ Goal-Only", prompt_s5)

        stage = {"id": "s5_collapsed_autonomous_exec", "title": "合并执行", "readOnlyOrPlanning": False}
        footer_s5 = build_stage_execution_footer(dom, stage, strength_profile=s5_prof)
        self.assertIn("预算 24 步", footer_s5)
        self.assertIn("动态阶段折叠", footer_s5)


if __name__ == "__main__":
    unittest.main()
