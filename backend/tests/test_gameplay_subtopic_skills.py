"""Tests for the 6 deep Gameplay sub-topic Skills, human source citations, strength pruning, and precision routing."""

from __future__ import annotations

import re
import unittest

from gas.agent.domain_workflows import (
    GAMEPLAY_SUBTOPIC_SKILLS,
    KNOWLEDGE_DIR,
    build_domain_workflow_prompt,
    classify_workflow_domain,
    list_gameplay_subtopic_skills,
    resolve_gameplay_subtopics,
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


class TestGameplaySubtopicSkills(unittest.TestCase):
    def test_all_6_playbooks_exist_and_follow_5_plus_1_structure_with_human_sources(self) -> None:
        self.assertEqual(len(GAMEPLAY_SUBTOPIC_SKILLS), 6)
        listed = list_gameplay_subtopic_skills()
        self.assertEqual(len(listed), 6)
        for item in listed:
            self.assertTrue(item["exists"], f"Missing gameplay skill playbook: {item['file']}")
            self.assertGreater(item["sizeBytes"], 2000, f"Skill playbook too thin: {item['file']}")
            content = (KNOWLEDGE_DIR / item["file"]).read_text(encoding="utf-8")
            for heading in REQUIRED_SECTIONS:
                self.assertIn(heading, content, f"{item['file']} missing section {heading}")
            sec6 = content.split("## 6. 人类开发者教学与实战来源", 1)[1]
            urls = re.findall(r"https?://[^\s）)]+", sec6)
            self.assertGreaterEqual(
                len(urls), 6, f"{item['file']} should cite >=6 verified human tutorial URLs, got {len(urls)}"
            )
            self.assertIn("```luau", content, f"{item['file']} should include a golden Luau snippet in Section 4")

    def test_precision_routing_covers_all_6_subtopics(self) -> None:
        cases = [
            ("优化角色移动和跳跃的 3C 操控手感，加土狼时间、输入缓冲和防穿墙弹簧臂相机", "character_movement_camera_3c_feel"),
            ("做一套近战战斗状态机，含前摇活跃帧后摇、弹反无敌帧、Blockcast 判定盒去重和顿帧震屏", "combat_state_machines_hitboxes_juice"),
            ("实现敌人 AI 行为树、攻击令牌防围攻和 PathfindingService 节流寻路", "enemy_ai_fsm_behavior_pathfinding"),
            ("设计商店经济系统、经验升级曲线、加权掉落表保底 PRD 和 ConfigService 热调配置表", "economy_progression_loot_configs"),
            ("给联机 RemoteEvent 加上服务端权威防外挂校验、math.isfinite 防 NaN 和 SetNetworkOwner 归属权控制", "multiplayer_server_authority_anticheat"),
            ("写一套 DataStoreService 存档系统，用 UpdateAsync 会话锁、ProfileStore 防复制和 BindToClose 并发关服", "persistence_datastore_session_locking"),
        ]
        for prompt_text, expected_id in cases:
            dom_info = classify_workflow_domain(prompt_text)
            matched = resolve_gameplay_subtopics(dom_info["domain"], prompt_text)
            matched_ids = [m["id"] for m in matched]
            self.assertIn(
                expected_id,
                matched_ids,
                f"Prompt {prompt_text!r} (domain={dom_info['domain']}) matched={matched_ids}, expected {expected_id}",
            )
            self.assertLessEqual(len(matched_ids), 2)
            rendered = build_domain_workflow_prompt(dom_info, user_text=prompt_text)
            self.assertIn(f"gameplay/{expected_id}.md", rendered)

    def test_non_gameplay_turns_do_not_bloat_with_gameplay_skills(self) -> None:
        for prompt_text in (
            "用 Blender 建一棵风格化古松树模型",
            "搭建一张带悬崖地形和生态群落过渡带的海湾地图",
            "做一个手机横竖屏适配的血条 HUD 界面",
        ):
            dom_info = classify_workflow_domain(prompt_text)
            matched = resolve_gameplay_subtopics(dom_info["domain"], prompt_text)
            self.assertEqual(matched, [])

    def test_strength_pruning_works_across_all_6_gameplay_skills(self) -> None:
        s3 = resolve_model_strength_profile("unknown-s3-model", "gameplay_system")
        s4 = resolve_model_strength_profile("claude-opus-5-5", "gameplay_system")
        s5 = {**s4, "tier": "S5_PLUS", "skillMode": "goal_only", "dynamicStageCollapse": True}
        for item in list_gameplay_subtopic_skills():
            raw = (KNOWLEDGE_DIR / item["file"]).read_text(encoding="utf-8")
            out_s3 = adapt_skill_markdown_for_strength(raw, s3)
            out_s4 = adapt_skill_markdown_for_strength(raw, s4)
            out_s5 = adapt_skill_markdown_for_strength(raw, s5)
            self.assertIn("## 4. 当前阶段（S1–S3）避坑要点", out_s3)
            self.assertNotIn("## 6. 人类开发者教学与实战来源", out_s3)
            self.assertNotIn("## 4. 当前阶段（S1–S3）避坑要点", out_s4)
            self.assertIn("## 5. 专属实机验收红线", out_s4)
            self.assertNotIn("## 1. 全流程步骤", out_s5)
            self.assertIn("Goal-Only", out_s5)
            self.assertIn("## 5. 专属实机验收红线", out_s5)
            self.assertLess(len(out_s5), len(out_s4))

    def test_knowledge_bundle_exposes_all_6_gameplay_subtopic_skills(self) -> None:
        bundle = read_knowledge_bundle()
        skills = bundle.get("gameplaySubtopicSkills") or []
        self.assertEqual(len(skills), 6)
        self.assertTrue(all(s["exists"] for s in skills))


if __name__ == "__main__":
    unittest.main()
