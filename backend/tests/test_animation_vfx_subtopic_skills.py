"""Tests for the 6 deep Animation & VFX sub-topic Skills, human source citations, strength pruning, and precision routing."""

from __future__ import annotations

import re
import unittest

from gas.agent.domain_workflows import (
    ANIMATION_VFX_SUBTOPIC_SKILLS,
    KNOWLEDGE_DIR,
    build_domain_workflow_prompt,
    classify_workflow_domain,
    list_animation_vfx_subtopic_skills,
    resolve_animation_vfx_subtopics,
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


class TestAnimationVfxSubtopicSkills(unittest.TestCase):
    def test_all_6_playbooks_exist_and_follow_5_plus_1_structure_with_human_sources(self) -> None:
        self.assertEqual(len(ANIMATION_VFX_SUBTOPIC_SKILLS), 6)
        listed = list_animation_vfx_subtopic_skills()
        self.assertEqual(len(listed), 6)
        for item in listed:
            self.assertTrue(item["exists"], f"Missing animation_vfx skill playbook: {item['file']}")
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
            ("给自定义怪物做骨骼绑定、SkinnedMesh 蒙皮权重 4 骨骼清理和 Motor6D/Bone 导出", "rigging_skinning_weights_motor6d"),
            ("做角色步态循环、AnimationPriority 上半身混合、GetMarkerReachedSignal 事件标记和脚部 IKControl", "locomotion_combat_animation_blending"),
            ("实现角色击飞布娃娃 Ragdoll、BallSocketConstraint 关节限位、NoCollisionConstraint 和披风次级弹簧运动", "physics_ragdoll_secondary_motion"),
            ("制作三层结构技能特效、ParticleEmitter Flipbook 序列帧、武器刀光 Trail 和能量 Beam", "vfx_particles_flipbooks_trails_beams"),
            ("制作风格化溶解材质、UV 滚屏能量护盾、地面焦痕 Decal 和池化 Highlight 受击闪白", "stylized_shader_vfx_materials_decals"),
            ("优化粒子特效 GPU 过绘填充率、PartCache 对象池视距剔除、Debris 上限和 Animator 256 轨泄漏", "vfx_animation_performance_pooling"),
        ]
        for prompt_text, expected_id in cases:
            dom_info = classify_workflow_domain(prompt_text)
            matched = resolve_animation_vfx_subtopics(dom_info["domain"], dom_info.get("subTrack") or "", prompt_text)
            matched_ids = [m["id"] for m in matched]
            self.assertIn(
                expected_id,
                matched_ids,
                f"Prompt {prompt_text!r} (domain={dom_info['domain']}) matched={matched_ids}, expected {expected_id}",
            )
            self.assertLessEqual(len(matched_ids), 2)
            rendered = build_domain_workflow_prompt(dom_info, user_text=prompt_text)
            self.assertIn(f"animation_vfx/{expected_id}.md", rendered)

    def test_non_animation_vfx_turns_do_not_bloat_with_animation_vfx_skills(self) -> None:
        for prompt_text in (
            "用 Blender 建一棵风格化古松树模型",
            "搭建一张带悬崖地形和生态群落过渡带的海湾地图",
            "做一个手机横竖屏适配的血条 HUD 界面",
        ):
            dom_info = classify_workflow_domain(prompt_text)
            matched = resolve_animation_vfx_subtopics(dom_info["domain"], dom_info.get("subTrack") or "", prompt_text)
            self.assertEqual(matched, [])

    def test_strength_pruning_works_across_all_6_animation_vfx_skills(self) -> None:
        s3 = resolve_model_strength_profile("unknown-s3-model", "animation_vfx")
        s4 = resolve_model_strength_profile("claude-opus-5-5", "animation_vfx")
        s5 = {**s4, "tier": "S5_PLUS", "skillMode": "goal_only", "dynamicStageCollapse": True}
        for item in list_animation_vfx_subtopic_skills():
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

    def test_knowledge_bundle_exposes_all_6_animation_vfx_subtopic_skills(self) -> None:
        bundle = read_knowledge_bundle()
        skills = bundle.get("animationVfxSubtopicSkills") or []
        self.assertEqual(len(skills), 6)
        self.assertTrue(all(s["exists"] for s in skills))


if __name__ == "__main__":
    unittest.main()
