"""Tests for the 6 deep Lighting, Color, Weather & Atmosphere sub-topic Skills, human source citations, strength pruning, and precision routing."""

from __future__ import annotations

import re
import unittest

from gas.agent.domain_workflows import (
    KNOWLEDGE_DIR,
    LIGHTING_ATMOSPHERE_SUBTOPIC_SKILLS,
    build_domain_workflow_prompt,
    classify_workflow_domain,
    list_lighting_atmosphere_subtopic_skills,
    resolve_lighting_atmosphere_subtopics,
)
from gas.agent.knowledge import read_knowledge_bundle
from gas.agent.model_strength import adapt_skill_markdown_for_strength, resolve_model_strength_profile


REQUIRED_SECTIONS = (
    "## 1. 全流程步骤",
    "## 2. 常青品质与审美标准",
    "## 3. 量化参数与反模式",
    "## 4. 当前阶段（S1–S3）避坑要点",
    "## 5. 专属实机验收红线",
    "## 6. 人类开发者教学与实战来源",
)


class TestLightingAtmosphereSubtopicSkills(unittest.TestCase):
    def test_all_6_playbooks_exist_and_follow_5_plus_1_structure_with_human_sources(self) -> None:
        self.assertEqual(len(LIGHTING_ATMOSPHERE_SUBTOPIC_SKILLS), 6)
        listed = list_lighting_atmosphere_subtopic_skills()
        self.assertEqual(len(listed), 6)
        for item in listed:
            self.assertTrue(item["exists"], f"Missing lighting skill playbook: {item['file']}")
            self.assertGreater(item["sizeBytes"], 2000, f"Skill playbook too thin: {item['file']}")
            content = (KNOWLEDGE_DIR / item["file"]).read_text(encoding="utf-8")
            for heading in REQUIRED_SECTIONS:
                self.assertIn(heading, content, f"{item['file']} missing section {heading}")
            sec6 = content.split("## 6. 人类开发者教学与实战来源", 1)[1]
            urls = re.findall(r"https?://[^\s）)]+", sec6)
            self.assertGreaterEqual(
                len(urls), 5, f"{item['file']} should cite >=5 verified human tutorial URLs, got {len(urls)}"
            )

    def test_precision_routing_covers_all_6_subtopics(self) -> None:
        cases = [
            ("调整这张海岛地图的黄昏黄金时刻太阳光、天空盒、大气散射和昼夜循环", "outdoor_daylight_sky_atmosphere"),
            ("给这张地下城地图做室内布光，解决体素漏光并布置火把实用光源与冷暗部补光", "interior_architectural_lighting"),
            ("调一下这张地图的 ACES 色调映射、后处理 Bloom 泛光和 ExposureCompensation 曝光", "color_grading_post_processing_tonemapping"),
            ("给这张海湾地图加暴雨天气、体积雾丁达尔光柱、雨后湿润材质和水下焦散氛围", "weather_fog_volumetrics_mood"),
            ("把这张场景地图改成吉卜力二次元风格化光影、染色阴影和柔和轮廓光", "stylized_anime_lighting_cel_rim"),
            ("优化这张大地图的光影性能、关掉草地 CastShadow 阴影并适配移动端低画质降级", "lighting_performance_shadows_optimization"),
        ]
        for prompt_text, expected_id in cases:
            dom_info = classify_workflow_domain(prompt_text)
            self.assertEqual(dom_info["domain"], "map_level", f"Expected map_level for {prompt_text!r}")
            matched = resolve_lighting_atmosphere_subtopics(dom_info["domain"], prompt_text)
            matched_ids = [m["id"] for m in matched]
            self.assertIn(
                expected_id,
                matched_ids,
                f"Prompt {prompt_text!r} matched={matched_ids}, expected {expected_id}",
            )
            self.assertLessEqual(len(matched_ids), 2)
            rendered = build_domain_workflow_prompt(dom_info, user_text=prompt_text)
            self.assertIn(f"lighting_atmosphere/{expected_id}.md", rendered)

    def test_dry_blockout_and_non_lighting_turns_do_not_bloat(self) -> None:
        for prompt_text in (
            "搭建一张白盒 blockout 关卡，按人类尺标定好门宽和走廊宽度",
            "写一个服务端权威的背包和商店购买系统，用 DataStore 存档",
            "做一个手机横竖屏适配的血条 HUD 和背包界面弹窗",
        ):
            dom_info = classify_workflow_domain(prompt_text)
            matched = resolve_lighting_atmosphere_subtopics(dom_info["domain"], prompt_text)
            self.assertEqual(matched, [], f"Unexpected lighting skill bloat for {prompt_text!r}")

    def test_cross_domain_hooks_for_debug_and_npr_character(self) -> None:
        perf_prompt = "排查为什么这张地图阴影掉帧，检查 CastShadow、Lumen 性能和光源重叠"
        dom_perf = classify_workflow_domain(perf_prompt)
        self.assertEqual(dom_perf["domain"], "debug_qa_opt")
        self.assertEqual(
            [m["id"] for m in resolve_lighting_atmosphere_subtopics(dom_perf["domain"], perf_prompt)],
            ["lighting_performance_shadows_optimization"],
        )

        npr_char = "做一个二次元骑士角色模型，带面部阴影 SDF 和自定义法线轮廓光"
        dom_char = classify_workflow_domain(npr_char)
        self.assertEqual(dom_char["domain"], "character_outfit")
        self.assertEqual(
            [m["id"] for m in resolve_lighting_atmosphere_subtopics(dom_char["domain"], npr_char)],
            ["stylized_anime_lighting_cel_rim"],
        )

    def test_strength_pruning_works_across_all_6_lighting_skills(self) -> None:
        s3 = resolve_model_strength_profile("unknown-s3-model", "map_level")
        s4 = resolve_model_strength_profile("claude-opus-5-5", "map_level")
        s5 = {**s4, "tier": "S5_PLUS", "skillMode": "goal_only", "dynamicStageCollapse": True}
        for item in list_lighting_atmosphere_subtopic_skills():
            raw = (KNOWLEDGE_DIR / item["file"]).read_text(encoding="utf-8")
            out_s3 = adapt_skill_markdown_for_strength(raw, s3)
            out_s4 = adapt_skill_markdown_for_strength(raw, s4)
            out_s5 = adapt_skill_markdown_for_strength(raw, s5)
            self.assertIn("## 4. 当前阶段（S1–S3）避坑要点", out_s3)
            self.assertNotIn("## 6. 人类开发者教学与实战来源", out_s3)
            self.assertNotIn("## 4. 当前阶段（S1–S3）避坑要点", out_s4)
            self.assertNotIn("## 6. 人类开发者教学与实战来源", out_s4)
            self.assertIn("## 5. 专属实机验收红线", out_s4)
            self.assertNotIn("## 1. 全流程步骤", out_s5)
            self.assertNotIn("## 6. 人类开发者教学与实战来源", out_s5)
            self.assertIn("Goal-Only", out_s5)
            self.assertIn("## 5. 专属实机验收红线", out_s5)
            self.assertLess(len(out_s5), len(out_s4))

    def test_global_subtopic_cap_and_golden_luau_snippets(self) -> None:
        from gas.agent.domain_workflows import select_turn_subtopic_skills

        compound = "帮我建一张带瀑布水体、地牢室内布光防漏光、暴雨体积雾和黄昏昼夜循环的大世界地图"
        dom = classify_workflow_domain(compound)
        selected = select_turn_subtopic_skills(dom["domain"], dom["subTrack"], compound, max_total=3)
        total = sum(len(v) for v in selected.values())
        self.assertLessEqual(total, 3)
        prompt = build_domain_workflow_prompt(dom, user_text=compound, model_name="unknown-s3")
        self.assertNotIn("## 6. 人类开发者教学与实战来源", prompt)
        self.assertLess(len(prompt), 26000)

        for rel in (
            "level_design/blockout_metrics_scale.md",
            "level_design/level_optimization_streaming_collision.md",
            "lighting_atmosphere/outdoor_daylight_sky_atmosphere.md",
            "lighting_atmosphere/interior_architectural_lighting.md",
        ):
            raw = (KNOWLEDGE_DIR / rel).read_text(encoding="utf-8")
            self.assertIn("```lua", raw, f"{rel} missing golden Luau snippet")

    def test_knowledge_bundle_exposes_all_6_lighting_subtopic_skills(self) -> None:
        bundle = read_knowledge_bundle()
        skills = bundle.get("lightingAtmosphereSubtopicSkills") or []
        self.assertEqual(len(skills), 6)
        self.assertTrue(all(s["exists"] for s in skills))


if __name__ == "__main__":
    unittest.main()
