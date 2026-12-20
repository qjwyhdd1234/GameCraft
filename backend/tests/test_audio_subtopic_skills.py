from __future__ import annotations

import re
import unittest

from gas.agent.domain_workflows import (
    AUDIO_SUBTOPIC_SKILLS,
    KNOWLEDGE_DIR,
    build_domain_workflow_prompt,
    classify_workflow_domain,
    list_audio_subtopic_skills,
    resolve_audio_subtopics,
)
from gas.agent.knowledge import read_knowledge_bundle
from gas.agent.model_strength import resolve_model_strength_profile


class TestAudioSubtopicSkills(unittest.TestCase):
    def test_all_6_playbooks_exist_and_follow_5_plus_1_structure_with_human_sources(self) -> None:
        meta = list_audio_subtopic_skills()
        self.assertEqual(len(meta), 6)
        required_sections = [
            "## 1. 全流程步骤",
            "## 2. 常青品质与审美标准",
            "## 3. 量化参数与反模式",
            "## 4. 当前阶段（S1–S3）避坑要点",
            "## 5. 专属实机验收红线",
            "## 6. 人类开发者教学与实战来源",
        ]
        for item in meta:
            self.assertTrue(item["exists"], f"Missing playbook: {item['file']}")
            self.assertGreater(item["sizeBytes"], 4000, f"Playbook too short: {item['file']}")
            text = (KNOWLEDGE_DIR / item["file"]).read_text(encoding="utf-8")
            for heading in required_sections:
                self.assertIn(heading, text, f"{item['file']} missing {heading}")
            urls = re.findall(r"https?://[^\s\)\]>]+", text.split("## 6. 人类开发者教学与实战来源", 1)[1])
            self.assertGreaterEqual(len(urls), 6, f"{item['file']} needs >= 6 verified URLs, got {len(urls)}")
            self.assertIn("```luau", text, f"{item['file']} missing golden Luau snippet")

    def test_precision_routing_covers_all_6_subtopics(self) -> None:
        cases = [
            (
                "gameplay_system",
                "搭一套游戏音频母线架构，用 AudioFader 和 AudioCompressor Sidechain 做对话闪避，目标 -24 LUFS 与 100Hz 高通",
                "audio_architecture_buses_loudness_mixing",
            ),
            (
                "gameplay_system",
                "给近战战斗做三层叠加打击音效，加 Shuffle-Bag 反疲劳变体、PlaybackSpeed 微随机和射线地面材质脚步声",
                "combat_foley_sfx_layering_variation",
            ),
            (
                "map_level",
                "做 3D 空间声场，配置 AudioEmitter SetDistanceAttenuation 衰减曲线、隔墙 AudioFilter 低通遮挡和区域 AudioReverb 混响",
                "spatial_3d_audio_attenuation_occlusion_reverb",
            ),
            (
                "gameplay_system",
                "实现自适应动态配乐系统，垂直分层多轨分茎用 GetMixerTime 锁相起播、LoopRegion 无缝循环和等功率交叉淡化",
                "adaptive_interactive_music_bgm_systems",
            ),
            (
                "map_level",
                "给开放世界地图加环境声景、河流伪样条声源、雨天室内躲雨低通和闪电声速延迟雷声",
                "ambient_soundscapes_weather_environmental_audio",
            ),
            (
                "debug_qa_opt",
                "排查多人混战音频卡顿和削波爆音，加客户端复音对象池、AudioLimiter 防爆音和 PreloadAsync 私有音频权限检查",
                "audio_performance_voice_budget_streaming_memory",
            ),
        ]
        for dom, prompt, expected_id in cases:
            picked = resolve_audio_subtopics(dom, prompt)
            picked_ids = [s["id"] for s in picked]
            self.assertIn(expected_id, picked_ids, f"Prompt {prompt!r} routed to {picked_ids}, expected {expected_id}")

    def test_non_audio_turns_do_not_bloat_with_audio_skills(self) -> None:
        for prompt in (
            "用 Blender 精雕一棵松树模型并烘焙贴图",
            "设计一个带有背包网格和商店弹窗的四端响应式 HUD",
            "写一个服务端权威的 DataStore 存档会话锁模块",
        ):
            info = classify_workflow_domain(prompt)
            self.assertEqual(resolve_audio_subtopics(info["domain"], prompt), [])

    def test_strength_pruning_works_across_all_6_audio_skills(self) -> None:
        s3 = resolve_model_strength_profile("claude-sonnet-4", "gameplay_system")
        s5 = resolve_model_strength_profile("gemini-3.1-pro-preview", "gameplay_system", effort="high")
        self.assertEqual(s3["tier"], "S3")
        self.assertIn(s5["tier"], ("S4", "S5_PLUS"))

        sample_prompts = {
            "audio_architecture_buses_loudness_mixing": ("gameplay_system", "音频母线 AudioCompressor Sidechain 闪避 -24 LUFS"),
            "combat_foley_sfx_layering_variation": ("gameplay_system", "战斗打击音效三层叠加 Shuffle-Bag 脚步声"),
            "spatial_3d_audio_attenuation_occlusion_reverb": ("map_level", "3D 空间声场 AudioEmitter 隔墙遮挡低通 AudioReverb"),
            "adaptive_interactive_music_bgm_systems": ("gameplay_system", "自适应动态配乐 垂直分层 GetMixerTime 等功率交叉淡化"),
            "ambient_soundscapes_weather_environmental_audio": ("map_level", "环境声景 河流伪样条 雨天室内躲雨 雷声延迟"),
            "audio_performance_voice_budget_streaming_memory": ("debug_qa_opt", "排查音频卡顿 复音对象池 AudioLimiter PreloadAsync"),
        }
        for skill in AUDIO_SUBTOPIC_SKILLS:
            dom, prompt = sample_prompts[skill["id"]]
            dom_info = classify_workflow_domain(prompt, requested_domain=dom)
            p_s3 = build_domain_workflow_prompt(dom_info, user_text=prompt, strength_profile=s3)
            p_s5 = build_domain_workflow_prompt(dom_info, user_text=prompt, strength_profile=s5)
            self.assertIn(skill["file"], p_s3)
            self.assertIn("## 4. 当前阶段（S1–S3）避坑要点", p_s3)
            self.assertNotIn("## 6. 人类开发者教学与实战来源", p_s3)
            self.assertNotIn("## 4. 当前阶段（S1–S3）避坑要点", p_s5)
            self.assertNotIn("## 6. 人类开发者教学与实战来源", p_s5)

    def test_knowledge_bundle_exposes_all_6_audio_subtopic_skills(self) -> None:
        bundle = read_knowledge_bundle()
        self.assertIn("audioSubtopicSkills", bundle)
        self.assertEqual(len(bundle["audioSubtopicSkills"]), 6)
        self.assertTrue(all(s["exists"] for s in bundle["audioSubtopicSkills"]))


if __name__ == "__main__":
    unittest.main()
