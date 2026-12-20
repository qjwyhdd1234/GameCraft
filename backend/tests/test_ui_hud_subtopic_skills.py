"""Tests for the 6 deep Game UI/UX sub-topic Skills, human source citations, strength pruning, and precision routing."""

from __future__ import annotations

import re
import unittest

from gas.agent.domain_workflows import (
    KNOWLEDGE_DIR,
    UI_HUD_SUBTOPIC_SKILLS,
    build_domain_workflow_prompt,
    classify_workflow_domain,
    list_ui_hud_subtopic_skills,
    resolve_ui_hud_subtopics,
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


class TestUiHudSubtopicSkills(unittest.TestCase):
    def test_all_6_playbooks_exist_and_follow_5_plus_1_structure_with_human_sources(self) -> None:
        self.assertEqual(len(UI_HUD_SUBTOPIC_SKILLS), 6)
        listed = list_ui_hud_subtopic_skills()
        self.assertEqual(len(listed), 6)
        for item in listed:
            self.assertTrue(item["exists"], f"Missing ui_hud skill playbook: {item['file']}")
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
            ("设计战斗 HUD 信息架构，按 DisplayOrder 分层，ResetOnSpawn 设为 false 并加 BillboardGui 头顶血条", "hud_information_architecture_clarity"),
            ("做四端响应式 UI 布局，适配 iPhone 刘海安全区 CoreUISafeInsets、UITextSizeConstraint 和 UIFlexItem", "responsive_multiscreen_safearea_layout"),
            ("给血条加上延迟扣血残影、按钮 UIScale 微弹微交互 Juice、TweenService 缓动和等宽字体金币滚动", "ui_juice_microinteractions_feedback"),
            ("实现背包网格 ScrollingFrame、商店弹窗模态栈、第一人称 GuiButton.Modal 解锁鼠标和 MaxVisibleGraphemes 中文打字机", "inventory_shop_dialog_modals_ux"),
            ("用 UserInputService.PreferredInput 做三端切换，加手柄 SelectionGroup 焦点锁、WCAG 无障碍和 FormatByKey 本地化", "gamepad_touch_accessibility_localization"),
            ("优化 UI 渲染性能，排查 CanvasGroup 离屏纹理黑块、给 500 物品列表做虚拟化滚动槽位池并清理 Destroying 连接泄漏", "ui_rendering_performance_state_management"),
        ]
        for prompt_text, expected_id in cases:
            dom_info = classify_workflow_domain(prompt_text)
            matched = resolve_ui_hud_subtopics(dom_info["domain"], prompt_text)
            matched_ids = [m["id"] for m in matched]
            self.assertIn(
                expected_id,
                matched_ids,
                f"Prompt {prompt_text!r} (domain={dom_info['domain']}) matched={matched_ids}, expected {expected_id}",
            )
            self.assertLessEqual(len(matched_ids), 2)
            rendered = build_domain_workflow_prompt(dom_info, user_text=prompt_text)
            self.assertIn(f"ui_hud/{expected_id}.md", rendered)

    def test_non_ui_turns_do_not_bloat_with_ui_skills(self) -> None:
        for prompt_text in (
            "用 Blender 建一棵风格化古松树模型",
            "搭建一张带悬崖地形和生态群落过渡带的海湾地图",
            "做一套近战战斗状态机和 Blockcast 判定盒",
        ):
            dom_info = classify_workflow_domain(prompt_text)
            matched = resolve_ui_hud_subtopics(dom_info["domain"], prompt_text)
            self.assertEqual(matched, [])

    def test_strength_pruning_works_across_all_6_ui_hud_skills(self) -> None:
        s3 = resolve_model_strength_profile("unknown-s3-model", "ui_hud")
        s4 = resolve_model_strength_profile("claude-opus-5-5", "ui_hud")
        s5 = {**s4, "tier": "S5_PLUS", "skillMode": "goal_only", "dynamicStageCollapse": True}
        for item in list_ui_hud_subtopic_skills():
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

    def test_knowledge_bundle_exposes_all_6_ui_hud_subtopic_skills(self) -> None:
        bundle = read_knowledge_bundle()
        skills = bundle.get("uiHudSubtopicSkills") or []
        self.assertEqual(len(skills), 6)
        self.assertTrue(all(s["exists"] for s in skills))


if __name__ == "__main__":
    unittest.main()
