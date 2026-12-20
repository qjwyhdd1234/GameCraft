"""Tests for the 12 deep Modeling & Material sub-topic Skills, golden bpy snippets, and precision routing."""

from __future__ import annotations

import ast
import re
import textwrap
import unittest

from gas.agent.domain_workflows import (
    KNOWLEDGE_DIR,
    MODELING_SUBTOPIC_SKILLS,
    build_domain_workflow_prompt,
    classify_workflow_domain,
    list_modeling_subtopic_skills,
    resolve_modeling_subtopics,
)
from gas.agent.knowledge import read_knowledge_bundle


REQUIRED_SECTIONS = (
    "## 1. 全流程步骤",
    "## 2. 常青品质与审美标准",
    "## 3. 量化参数与反模式",
    "## 4. 当前阶段（S1–S3）避坑要点",
    "## 5. 专属实机验收红线",
    "## 6. 人类开发者教学与实战来源",
)

GOLDEN_SNIPPET_SKILLS = (
    "trees_foliage",
    "rocks_terrain_props",
    "humanoid_characters_outfits",
    "water_stylized_materials_pbr",
    "vehicles_mechs",
    "faces_hair_eyes",
    "stylized_lowpoly_npr_voxel",
    "destructibles_damage_states",
)


class TestModelingSubtopicSkills(unittest.TestCase):
    def test_all_12_playbooks_exist_and_follow_5_plus_1_structure_with_human_sources(self) -> None:
        self.assertEqual(len(MODELING_SUBTOPIC_SKILLS), 12)
        listed = list_modeling_subtopic_skills()
        self.assertEqual(len(listed), 12)
        for item in listed:
            self.assertTrue(item["exists"], f"Missing skill playbook: {item['file']}")
            self.assertGreater(item["sizeBytes"], 2000, f"Skill playbook too thin: {item['file']}")
            content = (KNOWLEDGE_DIR / item["file"]).read_text(encoding="utf-8")
            for heading in REQUIRED_SECTIONS:
                self.assertIn(heading, content, f"{item['file']} missing section {heading}")
            sec6 = content.split("## 6. 人类开发者教学与实战来源", 1)[1]
            urls = re.findall(r"https?://[^\s）)]+", sec6)
            self.assertGreaterEqual(
                len(urls), 3, f"{item['file']} should cite >=3 verified human tutorial URLs, got {len(urls)}"
            )
            for code in re.findall(r"```python\n(.*?)```", content, re.S):
                ast.parse(textwrap.dedent(code))

    def test_key_skills_embed_blender_golden_python_snippets(self) -> None:
        for sid in GOLDEN_SNIPPET_SKILLS:
            content = (KNOWLEDGE_DIR / f"modeling/{sid}.md").read_text(encoding="utf-8")
            self.assertIn("```python", content, f"modeling/{sid}.md missing Blender golden python snippet")
            self.assertIn("import bpy", content, f"modeling/{sid}.md snippet should import bpy")

    def test_overarching_playbooks_are_slimmed_and_non_redundant(self) -> None:
        m_size = (KNOWLEDGE_DIR / "modeling_experience.md").stat().st_size
        sp_size = (KNOWLEDGE_DIR / "scene_prop_modeling_experience.md").stat().st_size
        self.assertLess(m_size, 6000, "modeling_experience.md should stay slim (<6KB)")
        self.assertLess(sp_size, 5000, "scene_prop_modeling_experience.md should stay slim (<5KB)")

    def test_precision_routing_covers_all_12_subtopics(self) -> None:
        cases = [
            ("帮我用 Blender 建一棵风格化古松树，带参数化枝干和叶簇", "trees_foliage"),
            ("用 Blender 雕刻一组风格化悬崖岩石和山石巨石", "rocks_terrain_props"),
            ("制作一套中世纪模块化建筑墙体、拱门和石桥套件", "modular_architecture"),
            ("做一个可打开的宝箱和拉杆机关道具模型", "scene_props_mechanisms"),
            ("精雕一把双手巨剑武器和骑士盾牌模型", "weapons_gear"),
            ("做一个穿重甲披风的守夜人骑士人形角色模型", "humanoid_characters_outfits"),
            ("制作一只四足巨龙怪物生物模型，带实体口腔和骨刺", "creatures_monsters"),
            ("给这个模型做风格化水体材质和 PBR 通道打包烘焙", "water_stylized_materials_pbr"),
            ("用 Blender 建一辆带独立车轮和驾驶舱的越野车载具与机甲模型", "vehicles_mechs"),
            ("做一个二次元主角的人脸头雕、五官眼球和发束头发模型", "faces_hair_eyes"),
            ("用 Low-Poly 调色板 UV 和体素 Voxel 风格做一套三渲二资产模型", "stylized_lowpoly_npr_voxel"),
            ("做一个可破坏木箱和石墙破碎态碎块，带内部断面材质", "destructibles_damage_states"),
        ]
        for prompt_text, expected_id in cases:
            dom_info = classify_workflow_domain(prompt_text)
            matched = resolve_modeling_subtopics(dom_info["domain"], dom_info["subTrack"], prompt_text)
            matched_ids = [m["id"] for m in matched]
            self.assertIn(
                expected_id,
                matched_ids,
                f"Prompt {prompt_text!r} routed domain={dom_info['domain']} matched={matched_ids}, expected {expected_id}",
            )
            self.assertLessEqual(len(matched_ids), 2)
            rendered = build_domain_workflow_prompt(dom_info, user_text=prompt_text)
            self.assertIn(f"modeling/{expected_id}.md", rendered)

    def test_non_modeling_turns_do_not_bloat_with_modeling_skills(self) -> None:
        for prompt_text in (
            "写一个服务端权威的背包和商店购买系统，用 DataStore 存档",
            "做一个手机横竖屏适配的血条 HUD 和背包界面弹窗",
        ):
            dom_info = classify_workflow_domain(prompt_text)
            matched = resolve_modeling_subtopics(dom_info["domain"], dom_info["subTrack"], prompt_text)
            self.assertEqual(matched, [])

    def test_map_level_only_injects_water_pbr_when_water_mentioned(self) -> None:
        water_map = "搭建一张带瀑布河道和风格化水体的岛屿地图"
        dom_w = classify_workflow_domain(water_map)
        self.assertEqual(dom_w["domain"], "map_level")
        matched_w = resolve_modeling_subtopics(dom_w["domain"], dom_w["subTrack"], water_map)
        self.assertEqual([m["id"] for m in matched_w], ["water_stylized_materials_pbr"])

        dry_map = "搭建一张沙漠遗迹地图并调整夕阳光影"
        dom_d = classify_workflow_domain(dry_map)
        self.assertEqual(dom_d["domain"], "map_level")
        self.assertEqual(resolve_modeling_subtopics(dom_d["domain"], dom_d["subTrack"], dry_map), [])

    def test_knowledge_bundle_exposes_all_12_modeling_subtopic_skills(self) -> None:
        bundle = read_knowledge_bundle()
        skills = bundle.get("modelingSubtopicSkills") or []
        self.assertEqual(len(skills), 12)
        self.assertTrue(all(s["exists"] for s in skills))


if __name__ == "__main__":
    unittest.main()
