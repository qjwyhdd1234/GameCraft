"""Tests for the 8 deep Map & Level Design sub-topic Skills, human source citations, strength pruning, and precision routing."""

from __future__ import annotations

import re
import unittest

from gas.agent.domain_workflows import (
    KNOWLEDGE_DIR,
    LEVEL_DESIGN_SUBTOPIC_SKILLS,
    build_domain_workflow_prompt,
    classify_workflow_domain,
    list_level_design_subtopic_skills,
    resolve_level_design_subtopics,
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


class TestLevelDesignSubtopicSkills(unittest.TestCase):
    def test_all_9_playbooks_exist_and_follow_5_plus_1_structure_with_human_sources(self) -> None:
        self.assertEqual(len(LEVEL_DESIGN_SUBTOPIC_SKILLS), 9)
        listed = list_level_design_subtopic_skills()
        self.assertEqual(len(listed), 9)
        for item in listed:
            self.assertTrue(item["exists"], f"Missing level design skill playbook: {item['file']}")
            self.assertGreater(item["sizeBytes"], 2000, f"Skill playbook too thin: {item['file']}")
            content = (KNOWLEDGE_DIR / item["file"]).read_text(encoding="utf-8")
            for heading in REQUIRED_SECTIONS:
                self.assertIn(heading, content, f"{item['file']} missing section {heading}")
            sec6 = content.split("## 6. 人类开发者教学与实战来源", 1)[1]
            urls = re.findall(r"https?://[^\s）)]+", sec6)
            self.assertGreaterEqual(
                len(urls), 4, f"{item['file']} should cite >=4 verified human tutorial URLs, got {len(urls)}"
            )

    def test_precision_routing_covers_all_9_subtopics(self) -> None:
        cases = [
            ("搭建一张新关卡的白盒 blockout，按人类尺标定好门宽、层高和台阶步高", "blockout_metrics_scale"),
            ("优化这张地图的动线引导、远景地标视线构图和起承转合节奏", "spatial_flow_guiding_pacing"),
            ("给这张海岛地图规划悬崖地形高低差、生态群落过渡带和环境叙事细节", "terrain_biomes_environment_storytelling"),
            ("规划一张开放世界地图的主城枢纽、三角法则视线和 40 秒兴趣点密度", "open_world_hubs_towns"),
            ("设计一张地图里的战斗竞技场、半身掩体绕后路线和潜行巡逻盲区", "combat_arenas_stealth_encounters"),
            ("搭建一张多层地牢室内地图，带锁钥单向门捷径回环和垂直立体分层", "dungeons_interiors_verticality"),
            ("做一张平台跳跃 Obby 跑酷关卡地图，配检查点容错和空间解谜依赖图", "platforming_obby_puzzles"),
            ("设计一张多人 PvP 三线对称占点地图，标定卡口到达秒数和防堵门出生点", "pvp_multiplayer_wave_arenas"),
            ("搭建一张合作尸潮波次防守地图，规划风筝回环和塔防出怪路径", "pvp_multiplayer_wave_arenas"),
            ("给这张大地图做 StreamingEnabled 流式加载、碰撞体 CanQuery 和寻路网格优化", "level_optimization_streaming_collision"),
        ]
        for prompt_text, expected_id in cases:
            dom_info = classify_workflow_domain(prompt_text)
            self.assertEqual(dom_info["domain"], "map_level", f"Expected map_level for {prompt_text!r}")
            matched = resolve_level_design_subtopics(dom_info["domain"], prompt_text)
            matched_ids = [m["id"] for m in matched]
            self.assertIn(
                expected_id,
                matched_ids,
                f"Prompt {prompt_text!r} matched={matched_ids}, expected {expected_id}",
            )
            self.assertLessEqual(len(matched_ids), 2)
            rendered = build_domain_workflow_prompt(dom_info, user_text=prompt_text)
            self.assertIn(f"level_design/{expected_id}.md", rendered)

    def test_generic_map_prompt_falls_back_to_blockout_metrics(self) -> None:
        prompt_text = "帮我建一张新的海湾小岛地图"
        dom_info = classify_workflow_domain(prompt_text)
        self.assertEqual(dom_info["domain"], "map_level")
        matched = resolve_level_design_subtopics(dom_info["domain"], prompt_text)
        self.assertEqual([m["id"] for m in matched], ["blockout_metrics_scale"])

    def test_non_map_turns_do_not_bloat_with_level_design_skills(self) -> None:
        for prompt_text in (
            "写一个服务端权威的背包和商店购买系统，用 DataStore 存档",
            "做一个手机横竖屏适配的血条 HUD 和背包界面弹窗",
            "用 Blender 建一棵风格化古松树模型",
        ):
            dom_info = classify_workflow_domain(prompt_text)
            matched = resolve_level_design_subtopics(dom_info["domain"], prompt_text)
            self.assertEqual(matched, [])

    def test_debug_qa_opt_only_pulls_level_optimization_when_relevant(self) -> None:
        opt_prompt = "排查一下地图掉帧和 StreamingEnabled 流式加载卡顿，顺便检查空气墙碰撞盒和寻路网格"
        dom_opt = classify_workflow_domain(opt_prompt)
        self.assertEqual(dom_opt["domain"], "debug_qa_opt")
        self.assertEqual(
            [m["id"] for m in resolve_level_design_subtopics(dom_opt["domain"], opt_prompt)],
            ["level_optimization_streaming_collision"],
        )

        script_bug = "排查为什么商店购买按钮点击后报错 nil value"
        dom_bug = classify_workflow_domain(script_bug)
        self.assertEqual(dom_bug["domain"], "debug_qa_opt")
        self.assertEqual(resolve_level_design_subtopics(dom_bug["domain"], script_bug), [])

    def test_strength_pruning_works_across_all_9_level_design_skills(self) -> None:
        s3 = resolve_model_strength_profile("unknown-s3-model", "map_level")
        s4 = resolve_model_strength_profile("claude-opus-5-5", "map_level")
        s5 = {**s4, "tier": "S5_PLUS", "skillMode": "goal_only", "dynamicStageCollapse": True}
        for item in list_level_design_subtopic_skills():
            raw = (KNOWLEDGE_DIR / item["file"]).read_text(encoding="utf-8")
            out_s3 = adapt_skill_markdown_for_strength(raw, s3)
            out_s4 = adapt_skill_markdown_for_strength(raw, s4)
            out_s5 = adapt_skill_markdown_for_strength(raw, s5)
            self.assertIn("## 4. 当前阶段（S1–S3）避坑要点", out_s3)
            self.assertNotIn("## 4. 当前阶段（S1–S3）避坑要点", out_s4)
            self.assertIn("## 5. 专属实机验收红线", out_s4)
            self.assertNotIn("## 1. 全流程步骤", out_s5)
            self.assertIn("Goal-Only", out_s5)
            self.assertIn("## 5. 专属实机验收红线", out_s5)
            self.assertLess(len(out_s5), len(out_s4))

    def test_knowledge_bundle_exposes_all_9_level_design_subtopic_skills(self) -> None:
        bundle = read_knowledge_bundle()
        skills = bundle.get("levelDesignSubtopicSkills") or []
        self.assertEqual(len(skills), 9)
        self.assertTrue(all(s["exists"] for s in skills))


if __name__ == "__main__":
    unittest.main()
