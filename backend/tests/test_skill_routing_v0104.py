"""v0.10.4 Regression Suite: Cross-domain Skill routing, colloquial Chinese recall, negation & micro-fast gating."""

from __future__ import annotations

import unittest

from gas.agent.domain_workflows import (
    _strip_negated_clauses,
    build_domain_workflow_prompt,
    classify_workflow_domain,
    extract_negative_constraints,
    select_turn_subtopic_skills,
)
from gas.agent.workflow import is_micro_fast_task


COLLOQUIAL_51_CASES: list[tuple[str, str]] = [
    # Modeling (12)
    ("帮我做几棵树冠饱满、树干自然分叉的松树和灌木", "trees_foliage"),
    ("在山坡旁边建几块带层次的悬崖巨石和碎石堆", "rocks_terrain_props"),
    ("搭一座带拱门、走廊和屋顶的中世纪石质酒馆建筑", "modular_architecture"),
    ("做一个可以拉动拉杆打开的铁门机关和木质宝箱", "scene_props_mechanisms"),
    ("造一把带护手雕花的大剑和一面金属圆盾", "weapons_gear"),
    ("做一个穿披风和分件铠甲的人形骑士主角", "humanoid_characters_outfits"),
    ("设计一只四足爬行、张开大嘴的异形BOSS怪物", "creatures_monsters"),
    ("做一个有波光反光的清澈湖泊水面和金属粗糙度贴图", "water_stylized_materials_pbr"),
    ("建一辆能单独转动车轮的越野车模型", "vehicles_mechs"),
    ("精修一下主角的五官、瞳孔眼神和双马尾发型", "faces_hair_eyes"),
    ("做一个低多边形卡通风、带三渲二描边的体素小屋", "stylized_lowpoly_npr_voxel"),
    ("做一个砍一刀就会裂开砸碎、掉出木头碎片的木箱", "destructibles_damage_states"),
    # Level Design (9)
    ("先拉一个白盒粗模把门多宽和台阶高度的尺寸规范定好", "blockout_metrics_scale"),
    ("玩家在地图里老是迷路找不到路，帮我加地标和视线引导", "spatial_flow_guiding_pacing"),
    ("把雪山到沙漠的地形过渡和战后废墟环境叙事做好", "terrain_biomes_environment_storytelling"),
    ("规划一个有中心广场、商业街和安全区的大世界主城小镇", "open_world_hubs_towns"),
    ("设计一个有掩体和绕后暗杀路线的Boss房战斗场地", "combat_arenas_stealth_encounters"),
    ("做一个上下多层、有单向门捷径绕回起点的地下城地牢", "dungeons_interiors_verticality"),
    ("做一个带移动平台、推箱子和存档点的跳跳乐跑酷关卡", "platforming_obby_puzzles"),
    ("搭一张红蓝对抗占点夺旗的多人对战地图", "pvp_multiplayer_wave_arenas"),
    ("大地图跑起来掉帧卡顿，而且怪物经常卡墙过不去", "level_optimization_streaming_collision"),
    # Lighting & Atmosphere (6)
    ("调一个从白天到黄昏日落再切黑夜星空的户外阳光昼夜交替", "outdoor_daylight_sky_atmosphere"),
    ("这个室内房间和地牢太暗了，把走廊壁灯和吊灯调暖补亮", "interior_architectural_lighting"),
    ("画面整体发灰泛白还有点过曝，帮我做电影感调色和暗角", "color_grading_post_processing_tonemapping"),
    ("加一个暴雨打雷起大雾、树林里透出丁达尔光束的天气系统", "weather_fog_volumetrics_mood"),
    ("把画面改成二次元清新明亮的卡通光照并加上角色轮廓光", "stylized_anime_lighting_cel_rim"),
    ("场景里光源太多阴影闪烁，手机开灯掉帧太卡了帮我优化", "lighting_performance_shadows_optimization"),
    # Gameplay (6)
    ("角色转身太生硬，把第三人称镜头跟随和移动手感调顺", "character_movement_camera_3c_feel"),
    ("给普攻加上三段连招、格挡弹反、受击硬直和打击感顿帧", "combat_state_machines_hitboxes_juice"),
    ("小怪老是发呆，做个巡逻视野发现、追击和脱战回血的敌人AI", "enemy_ai_fsm_behavior_pathfinding"),
    ("搭一套金币商店物价、抽卡掉率保底和升级经验数值曲线表", "economy_progression_loot_configs"),
    ("防一下穿墙挂和刷钱作弊，把多人同步改成服务端校验", "multiplayer_server_authority_anticheat"),
    ("玩家切服老是丢档回档丢装备，把云存档和离线保存修稳", "persistence_datastore_session_locking"),
    # Animation & VFX (6)
    ("给角色重新绑骨刷蒙皮权重，修复抬手关节拧巴和武器绑手", "rigging_skinning_weights_motor6d"),
    ("走路动作切跑步动画有滑步太生硬，把上半身挥剑动作融合顺", "locomotion_combat_animation_blending"),
    ("敌人死后做成布娃娃软倒物理，顺便让披风和头发自然飘动", "physics_ragdoll_secondary_motion"),
    ("给拔刀斩加一个火焰拖尾刀光和爆炸冲击波粒子特效", "vfx_particles_flipbooks_trails_beams"),
    ("做一个受击闪白、能量护盾波纹和死亡溶解消失的特效材质", "stylized_shader_vfx_materials_decals"),
    ("满屏放技能粒子太多导致手机掉帧，加上对象池优化特效内存", "vfx_animation_performance_pooling"),
    # UI/HUD (6)
    ("战斗界面太乱看不清血量，重排血条、蓝条、小地图和技能栏", "hud_information_architecture_clarity"),
    ("手机刘海屏挡住按钮而且平板错位，做一下多端安全区屏幕适配", "responsive_multiscreen_safearea_layout"),
    ("按钮按下时缩小，松开时回弹，领奖时弹出提示并让血条残影掉血", "ui_juice_microinteractions_feedback"),
    ("做一个支持拖拽道具的背包网格、商店购买确认和防穿透对话框", "inventory_shop_dialog_modals_ux"),
    ("加上手柄焦点导航、色盲模式和英文多语言本地化防字长爆框", "gamepad_touch_accessibility_localization"),
    ("打开几百项背包列表滑动卡顿掉帧，优化UI渲染批次和虚拟列表", "ui_rendering_performance_state_management"),
    # Audio (6)
    ("背景音盖过说话声音太吵了，做个音量分组和语音闪避混音", "audio_architecture_buses_loudness_mixing"),
    ("挥剑声和脚步声太单调重复，给打击音效加上拟音和随机变体", "combat_foley_sfx_layering_variation"),
    ("我想让玩家隔着墙听脚步声的时候，声音闷一点并带山洞回音", "spatial_3d_audio_attenuation_occlusion_reverb"),
    ("进战斗切歌太生硬了，把背景音乐做成按节拍平滑过渡的Boss战配乐", "adaptive_interactive_music_bgm_systems"),
    ("给森林加风声雨声鸟叫和恐怖氛围的环境音", "ambient_soundscapes_weather_environmental_audio"),
    ("同时播太多音效出现爆音破音和声音截断，限制复音上限防爆音", "audio_performance_voice_budget_streaming_memory"),
]


class TestSkillRoutingV0104(unittest.TestCase):
    def test_colloquial_51_recall_and_zero_false_anticheat(self) -> None:
        hits = 0
        missed: list[tuple[str, str, list[str]]] = []
        false_anticheat: list[str] = []

        for prompt, expected_id in COLLOQUIAL_51_CASES:
            info = classify_workflow_domain(prompt)
            selected = select_turn_subtopic_skills(
                info["domain"],
                info.get("subTrack") or "",
                prompt,
                max_total=3,
            )
            chosen_ids = [s["id"] for items in selected.values() for s in items]
            if expected_id in chosen_ids:
                hits += 1
            else:
                missed.append((expected_id, prompt, chosen_ids))
            if (
                expected_id != "multiplayer_server_authority_anticheat"
                and "multiplayer_server_authority_anticheat" in chosen_ids
            ):
                false_anticheat.append(prompt)

        recall = hits / len(COLLOQUIAL_51_CASES)
        self.assertGreaterEqual(
            recall,
            0.85,
            f"Colloquial recall {hits}/{len(COLLOQUIAL_51_CASES)} ({recall:.1%}) < 85%; missed={missed}",
        )
        self.assertEqual(
            false_anticheat,
            [],
            f"False multiplayer_server_authority_anticheat hits: {false_anticheat}",
        )

    def test_cross_domain_compound_routing(self) -> None:
        prompt = "做一个带火焰刀光粒子特效和挥剑打击音效的拔刀斩"
        info = classify_workflow_domain(prompt)
        selected = select_turn_subtopic_skills(info["domain"], info.get("subTrack") or "", prompt, max_total=3)
        chosen_ids = {s["id"] for items in selected.values() for s in items}
        self.assertIn("vfx_particles_flipbooks_trails_beams", chosen_ids)
        self.assertIn("combat_foley_sfx_layering_variation", chosen_ids)

    def test_punctuation_free_voice_negation_and_negative_constraints(self) -> None:
        s1 = "不要特效只要灯光"
        stripped1 = _strip_negated_clauses(s1)
        self.assertNotIn("特效", stripped1)
        self.assertIn("灯光", stripped1)
        self.assertEqual(extract_negative_constraints(s1), ["不要特效"])

        s2 = "不要加粒子特效 只要把房间灯调暖"
        stripped2 = _strip_negated_clauses(s2)
        self.assertNotIn("粒子特效", stripped2)
        self.assertIn("房间灯调暖", stripped2)

        # Must preserve 非人 / 非PBR / 非写实
        s3 = "做一个非人怪物，采用非PBR非写实风格"
        stripped3 = _strip_negated_clauses(s3)
        self.assertIn("非人怪物", stripped3)
        self.assertIn("非PBR", stripped3)
        self.assertIn("非写实", stripped3)

        # Negative constraints injected into domain workflow prompt
        info = classify_workflow_domain(s2)
        self.assertTrue(info.get("negativeConstraints"))
        prompt_out = build_domain_workflow_prompt(info, user_text=s2)
        self.assertIn("本轮明确排除项", prompt_out)
        self.assertIn("不要加粒子特效", prompt_out)

    def test_micro_fast_gating_blocks_complex_requests(self) -> None:
        complex_prompts = [
            "建一辆能单独转动车轮的越野车模型",
            "角色转身太生硬，把第三人称镜头跟随和移动手感调顺",
            "按钮按下时缩小，松开时回弹，领奖时弹出提示",
        ]
        for p in complex_prompts:
            self.assertFalse(is_micro_fast_task(p), f"Should NOT be micro_fast: {p}")

        # Simple micro tweak should still be allowed
        self.assertTrue(is_micro_fast_task("把第二盏灯调暖一点"))


if __name__ == "__main__":
    unittest.main()
