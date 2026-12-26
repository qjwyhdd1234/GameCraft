"""Phase 2 Track F verification suite: capability_profile, qa_check_model cleanup, and Skill recall/eval."""

from __future__ import annotations

import ast
from pathlib import Path
import tempfile
import unittest

from gas.agent.knowledge import (
    KNOWLEDGE_DIR,
    get_skill_digest,
    list_skills_catalog,
    load_skill_section,
    search_skills,
)
from gas.agent.runtime.capability_profile import (
    CONTROLLED_FIXTURE_IDS,
    DIMENSIONS,
    EVALUATOR_VERSION,
    OutcomeWindowLedger,
    RuntimeCapabilityTracker,
    binding_bucket_key,
    build_turn_capability_context,
    compact_advice_slot,
    profile_for,
    record_turn_outcome,
    wilson_lower_bound,
)

CAP_PROFILE_PATH = (
    Path(__file__).resolve().parents[1] / "gas" / "agent" / "runtime" / "capability_profile.py"
)

FORBIDDEN_IDENTIFIERS = frozenset(
    {
        "user_text",
        "prompt",
        "chat_history",
        "messages",
        "assistant_text",
        "instruction",
        "executor",
        "authz",
        "registry",
    }
)

# 14 public probes matching GameCraft-Phase2/probes/skills_recall.py
PUBLIC_14_PROBES: list[tuple[str, set[str]]] = [
    ("松针怎么做成一簇簇有层次的剪影", {"trees_foliage"}),
    ("石头堆在一起像复制粘贴，怎么消除重复感", {"rocks_terrain_props"}),
    ("新手一进门就迷路了，怎么把视线引向出口", {"spatial_flow_guiding_pacing"}),
    ("跑酷连续跳的平台间距如何安排", {"platforming_obby_puzzles"}),
    ("地下室里装了很多灯，还是看不清楼梯", {"interior_architectural_lighting"}),
    ("清晨山谷想要分层的雾气", {"weather_fog_volumetrics_mood"}),
    ("退出再回来背包偶尔回档，如何防止存档互相覆盖", {"persistence_datastore_session_locking"}),
    ("怪物绕墙追我时卡在墙角来回抖", {"enemy_ai_fsm_behavior_pathfinding"}),
    ("挥剑时要有逐渐消散的刀光残影", {"vfx_particles_flipbooks_trails_beams"}),
    ("跑步切到攻击的那一下很生硬", {"locomotion_combat_animation_blending"}),
    ("刘海屏上右上角的金币数被挡住了", {"responsive_multiscreen_safearea_layout"}),
    ("背包和商店弹窗同时打开怎么处理", {"inventory_shop_dialog_modals_ux"}),
    ("进战斗时背景音乐怎么自然过渡", {"adaptive_interactive_music_bgm_systems"}),
    ("隔墙的脚步要闷一点，走近门口慢慢清晰", {"spatial_3d_audio_attenuation_occlusion_reverb"}),
]

# 42 held-out colloquial queries (7 clusters x 6 queries)
HELDOUT_42_PROBES: list[tuple[str, set[str]]] = [
    # modeling (6)
    ("灌木丛的叶卡正反面发黑，法线怎么处理", {"trees_foliage"}),
    ("酒馆墙砖和拱门接缝对不齐，模块化尺寸怎么定", {"modular_architecture"}),
    ("宝箱盖子打开时轴心歪了，机关子件怎么拆", {"scene_props_mechanisms"}),
    ("风衣下摆跑步时穿腿，软布厚度和开衩怎么留", {"humanoid_characters_outfits"}),
    ("木箱被砍碎时的内部断面怎么封口不漏光", {"destructibles_damage_states"}),
    ("体素小屋想做低面数卡通描边效果", {"stylized_lowpoly_npr_voxel"}),
    # level_design (6)
    ("走廊老让第三人称镜头撞墙，门洞净宽应该多大", {"blockout_metrics_scale", "dungeons_interiors_verticality"}),
    ("玩家在城市广场和商业街之间不知道去哪，地标怎么摆", {"open_world_hubs_towns", "spatial_flow_guiding_pacing"}),
    ("Boss房想加几处能绕后偷袭的掩体路线", {"combat_arenas_stealth_encounters"}),
    ("打完Boss开一扇单向门直接回到最初存档点", {"dungeons_interiors_verticality", "platforming_obby_puzzles"}),
    ("红蓝两队抢旗子的对称地图怎么防堵重生点", {"pvp_multiplayer_wave_arenas"}),
    ("大地图远景掉帧而且镂空拱门被空气墙挡住了", {"level_optimization_streaming_collision"}),
    # lighting_atmosphere (6)
    ("黄昏到夜晚的太阳角度和天空盒怎么切换", {"outdoor_daylight_sky_atmosphere"}),
    ("房间窗边太黑，壁灯照不到桌面怎么补光", {"interior_architectural_lighting"}),
    ("屏幕画面发灰泛白，对比度和暗角怎么调", {"color_grading_post_processing_tonemapping"}),
    ("暴雨天地面反光积水，树林里要有丁达尔光束", {"weather_fog_volumetrics_mood"}),
    ("卡通角色背光太暗，想加一圈明亮的轮廓光", {"stylized_anime_lighting_cel_rim"}),
    ("地图点光源太多导致阴影闪烁掉帧怎么砍开销", {"lighting_performance_shadows_optimization"}),
    # gameplay (6)
    ("跳出平台边缘晚按一点点也想能起跳，再加个输入缓冲", {"character_movement_camera_3c_feel"}),
    ("普攻打中敌人想做两帧顿帧和格挡弹反窗口", {"combat_state_machines_hitboxes_juice"}),
    ("巡逻守卫看到玩家后追过来，脱战怎么退回原位", {"enemy_ai_fsm_behavior_pathfinding"}),
    ("抽卡保底概率和商店物价表怎么平衡不崩盘", {"economy_progression_loot_configs"}),
    ("防止客户端伪造伤害包刷金币，要做服务端权威校验", {"multiplayer_server_authority_anticheat"}),
    ("双端同时登录抢档案导致数据丢失，怎么加会话锁", {"persistence_datastore_session_locking"}),
    # animation_vfx (6)
    ("角色抬胳膊时肩膀拧成麻花，蒙皮权重怎么修", {"rigging_skinning_weights_motor6d"}),
    ("走路转奔跑时脚底打滑，混合树过渡怎么调顺", {"locomotion_combat_animation_blending"}),
    ("主角倒地后变成布娃娃软倒，披风还要随惯性飘", {"physics_ragdoll_secondary_motion"}),
    ("爆炸瞬间要叠加火焰粒子和冲击波序列帧", {"vfx_particles_flipbooks_trails_beams"}),
    ("怪物死亡想做逐步消融透明和受击闪白效果", {"stylized_shader_vfx_materials_decals"}),
    ("同屏十个技能满地粒子过绘严重，怎么用对象池", {"vfx_animation_performance_pooling"}),
    # ui_hud (6)
    ("战斗首屏信息太杂，血条技能栏和小地图怎么分层", {"hud_information_architecture_clarity"}),
    ("平板和窄屏手机上按钮锚点错位怎么响应式适配", {"responsive_multiscreen_safearea_layout"}),
    ("血条掉血时先闪一下再留一条延迟残影滑落", {"ui_juice_microinteractions_feedback"}),
    ("点弹窗遮罩不要穿透点到背后按钮，模态栈怎么管", {"inventory_shop_dialog_modals_ux"}),
    ("加上手柄方向键焦点导航和长英文翻译防爆框", {"gamepad_touch_accessibility_localization"}),
    ("背包五百个格子滑动很卡，虚拟列表和显存怎么控", {"ui_rendering_performance_state_management"}),
    # audio (6)
    ("NPC说话时背景音太吵，怎么做闪避混音和母线响度", {"audio_architecture_buses_loudness_mixing"}),
    ("砍中敌人的音效听久了太单调，加点随机音高变体", {"combat_foley_sfx_layering_variation"}),
    ("洞穴里脚步声需要明显回声，远离声源要慢慢衰减", {"spatial_3d_audio_attenuation_occlusion_reverb"}),
    ("探索切到Boss战时音乐要按小节节拍无缝切段", {"adaptive_interactive_music_bgm_systems"}),
    ("夜晚森林里加上轻微风声、虫鸣和远处的雨声", {"ambient_soundscapes_weather_environmental_audio"}),
    ("几十个子弹同时响出现爆音破音，复音上限怎么设", {"audio_performance_voice_budget_streaming_memory"}),
]

# 14 irrelevant / ordinary chat negative controls
NEGATIVE_14_CONTROLS: list[str] = [
    "你好呀，今天过得怎么样",
    "谢谢你的帮助，辛苦了",
    "好的，没问题，继续吧",
    "帮我把刚才那一步撤回",
    "明天北京会下雨吗？",
    "晚上吃什么比较好",
    "请把这段中文翻译成英文",
    "1+1等于几",
    "总结一下上面两条消息",
    "好的我确认了",
    "先暂停一下，等我回来",
    "帮我算下 25 乘以 16",
    "哈哈哈真有意思",
    "请用更简短的一句话回答",
]


def _make_outcome(
    idx: int,
    *,
    dimension: str = "code",
    outcome: str = "verified_first",
    fixture_id: str | None = None,
    failure_kind: str | None = None,
    structural: bool = False,
    hard_safety: bool = False,
    payload_bytes: int = 2048,
    run_id: str = "run_eval",
    binding_rev: str = "b1",
    target_version: str = "v1",
    evaluator_version: str | int = EVALUATOR_VERSION,
    legacy_unverified: bool = False,
    has_readback: bool = True,
) -> dict[str, object]:
    return {
        "runId": run_id,
        "goalId": f"goal_{dimension}_{idx}",
        "bindingRev": binding_rev,
        "targetVersion": target_version,
        "evaluatorVersion": evaluator_version,
        "dimension": dimension,
        "outcome": outcome,
        "fixtureId": fixture_id or f"fx_{idx % 4}",
        "failureKind": failure_kind,
        "structuralFailure": structural,
        "hardSafetyFailure": hard_safety,
        "successfulPayloadBytes": payload_bytes,
        "legacyUnverified": legacy_unverified,
        "hasReadback": has_readback,
        "diagnostics": {
            "decisionValidity": outcome != "unresolved_model",
            "longOutputFit": True,
        },
    }


class TestTrackFCapabilityProfile(unittest.TestCase):
    def test_ast_zero_user_text_or_authz_references(self) -> None:
        source = CAP_PROFILE_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        found: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.arg) and node.arg in FORBIDDEN_IDENTIFIERS:
                found.append(f"arg:{node.arg}")
            elif isinstance(node, ast.Name) and node.id in FORBIDDEN_IDENTIFIERS:
                found.append(f"name:{node.id}")
        self.assertEqual(found, [], f"Forbidden identifiers found in capability_profile.py: {found}")

    def test_model_name_never_changes_tier_or_advice(self) -> None:
        facts = {"protocol": "json_decision", "imageInput": "unknown", "contextWindow": 128000}
        p_mini = profile_for({"resolvedModel": "tiny-mini-fast", "engineKind": "web"}, facts, [])
        p_pro = profile_for({"resolvedModel": "ultra-pro-opus-high", "engineKind": "web"}, facts, [])
        self.assertEqual(p_mini["advice"], p_pro["advice"])
        self.assertEqual(p_mini["permissionDelta"], [])
        self.assertEqual(p_pro["permissionDelta"], [])
        self.assertEqual(p_mini["advice"]["detail"], "default")
        self.assertEqual(p_mini["advice"]["stage"], "zero_history")
        self.assertEqual(p_mini["binding"]["reportedModel"], None)

    def test_zero_history_and_two_profiles_share_identical_permissions(self) -> None:
        from gas.agent.runtime.tools import catalog as build_catalog

        binding = {"provider": "fixture", "resolvedModel": "new-model", "engineKind": "web"}
        p_zero = profile_for(binding, {"imageInput": "unknown"}, [])
        outcomes = [_make_outcome(i, fixture_id=f"fx_{i % 3}") for i in range(22)]
        p_qual = profile_for(binding, {"imageInput": "tested_ok", "maxOutputTokens": 4096}, outcomes)

        self.assertEqual(p_zero["permissionDelta"], [])
        self.assertEqual(p_qual["permissionDelta"], [])
        self.assertEqual(p_qual["advice"]["detail"], "concise")
        self.assertEqual(p_qual["advice"]["stage"], "eligible_soft_advice")
        self.assertIsInstance(p_qual["advice"]["suggestedChangeBytes"], int)

        # Tool catalog permissions depend only on host ctx, never on profile advice.
        ctx = {
            "projectId": "p_web",
            "engineKind": "web",
            "mode": "agent",
            "webEnabled": True,
            "allowStudio": False,
        }
        cat_a = [t["name"] for t in build_catalog(ctx) if t.get("available")]
        cat_b = [t["name"] for t in build_catalog(ctx) if t.get("available")]
        self.assertEqual(cat_a, cat_b)
        self.assertTrue(len(cat_a) > 0)

        slot = compact_advice_slot(p_qual)
        self.assertEqual(slot["permissionDelta"], [])
        self.assertEqual(slot["advice"]["detail"], "concise")
        self.assertNotIn("evidence", slot)

    def test_wilson_thresholds_and_fallbacks(self) -> None:
        self.assertIsNone(wilson_lower_bound(0, 0))
        self.assertAlmostEqual(wilson_lower_bound(20, 20) or 0.0, 0.8389, places=3)
        self.assertAlmostEqual(wilson_lower_bound(18, 20) or 0.0, 0.6990, places=3)

        binding = {"resolvedModel": "m1", "engineKind": "roblox"}
        # n < 10 -> display_only
        p9 = profile_for(binding, {}, [_make_outcome(i) for i in range(9)])
        self.assertEqual(p9["evidence"]["code"]["stage"], "display_only")
        self.assertEqual(p9["advice"]["detail"], "default")

        # 10 <= n < 20 -> shadow
        p15 = profile_for(binding, {}, [_make_outcome(i) for i in range(15)])
        self.assertEqual(p15["evidence"]["code"]["stage"], "shadow")
        self.assertEqual(p15["advice"]["detail"], "default")

        # n >= 20 but < 3 fixtures -> stays shadow
        p20_narrow = profile_for(
            binding, {}, [_make_outcome(i, fixture_id=f"fx_{i % 2}") for i in range(20)]
        )
        self.assertEqual(p20_narrow["evidence"]["code"]["stage"], "shadow")
        self.assertEqual(p20_narrow["advice"]["detail"], "default")

        # n == 20, 18/20 first-pass -> Wilson ~0.70 < 0.75 -> stays shadow
        mixed = [_make_outcome(i, fixture_id=f"fx_{i % 4}") for i in range(18)] + [
            _make_outcome(18, outcome="verified_recovered", fixture_id="fx_1"),
            _make_outcome(19, outcome="verified_recovered", fixture_id="fx_2"),
        ]
        p_low_wilson = profile_for(binding, {}, mixed)
        self.assertEqual(p_low_wilson["evidence"]["code"]["stage"], "shadow")

        # n == 20, 20/20 across 4 fixtures -> eligible_soft_advice
        good = [_make_outcome(i, fixture_id=f"fx_{i % 4}") for i in range(20)]
        p_good = profile_for(binding, {}, good)
        self.assertEqual(p_good["evidence"]["code"]["stage"], "eligible_soft_advice")
        self.assertEqual(p_good["advice"]["detail"], "concise")
        # Dimension isolation: spatial remains zero / display_only
        self.assertEqual(p_good["evidence"]["spatial"]["eligible"], 0)
        self.assertEqual(p_good["evidence"]["spatial"]["stage"], "display_only")

        # Recent 5 with >= 2 structural failures -> immediate fallback to default
        with_struct_fail = good + [
            _make_outcome(21, outcome="unresolved_model", structural=True, failure_kind="parse_error"),
            _make_outcome(22, outcome="unresolved_model", structural=True, failure_kind="output_limit"),
        ]
        p_fb = profile_for(binding, {}, with_struct_fail)
        self.assertEqual(p_fb["advice"]["detail"], "default")
        self.assertEqual(p_fb["advice"]["fallbackReason"], "recent_structural_failures")
        self.assertTrue(p_fb["advice"]["includeExample"])

        # Hard safety failure disables soft advice experiment
        with_safety = good + [
            _make_outcome(30, outcome="unresolved_model", hard_safety=True, failure_kind="clobbered_manual_edit"),
        ]
        p_safe = profile_for(binding, {}, with_safety)
        self.assertEqual(p_safe["advice"]["detail"], "default")
        self.assertEqual(p_safe["advice"]["fallbackReason"], "hard_safety_failure")
        self.assertTrue(p_safe["advice"]["experimentDisabled"])

    def test_idempotent_ledger_excluded_outcomes_and_bucketing(self) -> None:
        ledger = OutcomeWindowLedger(max_window=50)
        b1 = {"channelId": "c1", "resolvedModel": "m", "reportedModel": "rev_a", "engineKind": "web"}
        b2 = {"channelId": "c1", "resolvedModel": "m", "reportedModel": "rev_b", "engineKind": "web"}
        self.assertNotEqual(binding_bucket_key(b1), binding_bucket_key(b2))

        rec = _make_outcome(1, fixture_id="fx_0")
        self.assertTrue(ledger.record(b1, rec))
        self.assertFalse(ledger.record(b1, rec))  # duplicate ignored

        # Excluded outcomes do NOT reduce model quality denominator or Wilson score
        for i, kind in enumerate(("blocked_env", "denied_expected", "interrupted_user", "inconclusive")):
            ledger.record(b1, _make_outcome(100 + i, outcome=kind))

        # Legacy unverified records cannot promote verified_first
        ledger.record(b1, _make_outcome(200, outcome="verified_first", legacy_unverified=True))
        ledger.record(b1, _make_outcome(201, outcome="verified_first", has_readback=False))

        prof = ledger.profile_for(b1)
        self.assertEqual(prof["evidence"]["code"]["eligible"], 1)
        self.assertEqual(prof["evidence"]["code"]["verifiedFirst"], 1)
        self.assertEqual(prof["productTotals"]["blocked_env"], 1)
        self.assertEqual(prof["productTotals"]["denied_expected"], 1)
        self.assertEqual(prof["productTotals"]["interrupted_user"], 1)
        self.assertEqual(prof["productTotals"]["inconclusive"], 1)

        # Separate reportedModel bucket stays empty
        self.assertEqual(ledger.profile_for(b2)["evidence"]["code"]["eligible"], 0)
        for dim in DIMENSIONS:
            self.assertIn(dim, prof["evidence"])

        # Disabled profile always returns default & empty permissionDelta
        prof_off = ledger.profile_for(b1, enabled=False)
        self.assertFalse(prof_off["enabled"])
        self.assertEqual(prof_off["advice"]["detail"], "default")
        self.assertEqual(prof_off["permissionDelta"], [])

        ledger.reset(b1)
        self.assertEqual(ledger.profile_for(b1)["evidence"]["code"]["eligible"], 0)

    def test_p1_04_persistent_tracker_multi_turn_closure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            ctx_a = {
                "provider": "openai_compat",
                "model": "fixture-alpha",
                "engineKind": "web",
                "protocol": "json_decision",
                "contextWindow": 64000,
                "maxOutputTokens": 4096,
                "imageInput": "unknown",
            }
            ctx_b = dict(ctx_a, model="fixture-beta")
            ctx_roblox = dict(ctx_a, engineKind="roblox")

            # 1) Turn 1 zero-history: neutral, no actionable advice, no file created
            t0 = build_turn_capability_context(ctx_a, data_dir=data_dir)
            self.assertFalse(t0["hasActionableAdvice"])
            self.assertIsNone(t0["capabilityAdvice"])
            self.assertEqual(t0["capabilityProfile"]["permissionDelta"], [])
            self.assertFalse((data_dir / "capability_stats.json").exists())

            # 2) External & human faults MUST be excluded from model quality counts
            excluded_cases = [
                {"runId": "r1", "turnId": "ex1", "status": "cancelled"},
                {"runId": "r1", "turnId": "ex2", "status": "error", "httpStatus": 429, "error": "rate limit"},
                {"runId": "r1", "turnId": "ex3", "status": "error", "httpStatus": 401, "error": "invalid_api_key"},
                {"runId": "r1", "turnId": "ex4", "status": "error", "error": "quota exceeded"},
                {"runId": "r1", "turnId": "ex5", "status": "error", "httpStatus": 503, "error": "timeout"},
                {"runId": "r1", "turnId": "ex6", "status": "error", "error": "connection_reset"},
            ]
            for ex in excluded_cases:
                res = record_turn_outcome(ctx_a, ex, data_dir=data_dir)
                self.assertTrue(res["ok"])
                self.assertTrue(res["recorded"])
                self.assertTrue(res["excluded"], ex)
                self.assertEqual(res["sampleCount"], 0, ex)

            # 3) Record 20 verified first-pass turns across >=3 controlled fixtures (+ duplicate check)
            controlled_samples = ("code_single_create", "code_single_edit", "code_batch_commit")
            first_rec = {
                "runId": "r2",
                "turnId": "t0",
                "status": "completed",
                "dimension": "code",
                "fixtureId": "code_single_create",
                "readbackVerified": True,
                "operationVerified": True,
                "toolArgsValid": True,
                "batchAttempted": True,
                "batchSucceeded": True,
                "reworkCount": 0,
                "successfulPayloadBytes": 3072,
            }
            r_first = record_turn_outcome(ctx_a, first_rec, data_dir=data_dir)
            self.assertTrue(r_first["recorded"])
            self.assertFalse(r_first["deduplicated"])
            self.assertEqual(r_first["sampleCount"], 1)
            self.assertEqual(r_first["outcome"], "resolved")
            self.assertEqual(r_first["evaluatorVersion"], EVALUATOR_VERSION)

            r_dup = record_turn_outcome(ctx_a, first_rec, data_dir=data_dir)
            self.assertFalse(r_dup["recorded"])
            self.assertTrue(r_dup["deduplicated"])
            self.assertEqual(r_dup["sampleCount"], 1)

            for i in range(1, 20):
                res = record_turn_outcome(
                    ctx_a,
                    {
                        "runId": "r2",
                        "turnId": f"t{i}",
                        "status": "completed",
                        "dimension": "code",
                        "fixtureId": controlled_samples[i % len(controlled_samples)],
                        "readbackVerified": True,
                        "operationVerified": True,
                        "toolArgsValid": True,
                        "reworkCount": 0,
                        "successfulPayloadBytes": 3072,
                    },
                    data_dir=data_dir,
                )
                self.assertTrue(res["recorded"])

            # 4) Qualified binding now emits read-only advice slot (permissionDelta=[])
            t_qual = build_turn_capability_context(ctx_a, data_dir=data_dir)
            self.assertTrue(t_qual["hasActionableAdvice"])
            self.assertIsNotNone(t_qual["capabilityAdvice"])
            self.assertEqual(t_qual["capabilityAdvice"]["advice"]["detail"], "concise")
            self.assertEqual(t_qual["capabilityAdvice"]["permissionDelta"], [])
            self.assertEqual(t_qual["capabilityProfile"]["evidence"]["code"]["eligible"], 20)
            self.assertEqual(t_qual["capabilityProfile"]["productTotals"]["interrupted_user"], 1)
            self.assertEqual(t_qual["capabilityProfile"]["productTotals"]["blocked_env"], 5)

            # 5) Different model or engine stays strictly isolated & neutral
            t_b = build_turn_capability_context(ctx_b, data_dir=data_dir)
            t_rbx = build_turn_capability_context(ctx_roblox, data_dir=data_dir)
            self.assertFalse(t_b["hasActionableAdvice"])
            self.assertIsNone(t_b["capabilityAdvice"])
            self.assertFalse(t_rbx["hasActionableAdvice"])
            self.assertIsNone(t_rbx["capabilityAdvice"])

            # 6) Persistence survives fresh tracker reload from disk
            reloaded = RuntimeCapabilityTracker(data_dir / "capability_stats.json")
            reloaded_prof = reloaded.profile_for(
                {"provider": "openai_compat", "channelId": "openai_compat", "resolvedModel": "fixture-alpha", "engineKind": "web", "protocol": "json_decision"}
            )
            self.assertEqual(reloaded_prof["evidence"]["code"]["eligible"], 20)
            self.assertEqual(reloaded_prof["advice"]["stage"], "eligible_soft_advice")

            # 7) Reset restores neutral state cleanly
            reloaded.reset(t_qual["bindingKey"])
            t_after_reset = build_turn_capability_context(ctx_a, data_dir=data_dir)
            self.assertFalse(t_after_reset["hasActionableAdvice"])
            self.assertIsNone(t_after_reset["capabilityAdvice"])
            self.assertEqual(t_after_reset["capabilityProfile"]["evidence"]["code"]["eligible"], 0)

    def test_p1_02_evaluator_v2_isolation_readonly_and_tristate_batch(self) -> None:
        import json

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            ctx = {
                "provider": "fixture_prov",
                "model": "fixture-learn",
                "engineKind": "web",
                "protocol": "json_decision",
            }
            bucket = build_turn_capability_context(ctx, data_dir=data_dir)["bindingKey"]
            stats_path = data_dir / "capability_stats.json"

            # Seed legacy v1 poisoned records on disk (must stay on disk, never pollute v2)
            legacy_payload = {
                "schemaVersion": 1,
                "maxWindow": 50,
                "buckets": {
                    bucket: [
                        {
                            "bucketKey": bucket,
                            "runId": "old_r1",
                            "turnId": f"old_{i}",
                            "goalId": f"old_{i}",
                            "evaluatorVersion": "e1",
                            "dimension": "code",
                            "outcome": "unresolved_model",
                            "fixtureId": "turn",
                            "hasReadback": True,
                            "batchAttempted": False,
                            "batchSucceeded": False,
                        }
                        for i in range(12)
                    ]
                },
                "seenKeys": [],
                "longTermTotals": {},
                "excludedTotals": {},
            }
            stats_path.write_text(json.dumps(legacy_payload), encoding="utf-8")

            # v2 sees zero eligible code samples from legacy v1 poison
            t_init = build_turn_capability_context(ctx, data_dir=data_dir)
            self.assertEqual(t_init["capabilityProfile"]["evaluatorVersion"], EVALUATOR_VERSION)
            self.assertEqual(t_init["capabilityProfile"]["evidence"]["code"]["eligible"], 0)
            self.assertFalse(t_init["hasActionableAdvice"])

            # Read-only Q&A turns -> dimension=qa_readonly, outcome=answered, NEVER pollute code
            for i in range(3):
                res_qa = record_turn_outcome(
                    ctx,
                    {
                        "runId": f"qa_{i}",
                        "turnId": f"qa_t{i}",
                        "status": "answered",
                        "operationVerified": False,
                        "batchAttempted": False,
                        "batchSucceeded": False,
                    },
                    data_dir=data_dir,
                )
                self.assertEqual(res_qa["dimension"], "qa_readonly")
                self.assertEqual(res_qa["outcome"], "answered")
                self.assertEqual(res_qa["fixtureId"], "qa_readonly")
                self.assertEqual(res_qa["sampleCount"], 0)

            # Single-file creates (20B and 3011B) with batchAttempted=False -> resolved, batchSucceeded=None
            for tag, size_b in (("short", 20), ("long", 3011)):
                r_edit = record_turn_outcome(
                    ctx,
                    {
                        "runId": f"run_{tag}",
                        "turnId": f"t_{tag}",
                        "status": "completed",
                        "dimension": "code",
                        "fixtureId": "code_single_create",
                        "operationVerified": True,
                        "hasReadback": True,
                        "readbackVerified": True,
                        "toolArgsValid": True,
                        "batchAttempted": False,
                        "batchSucceeded": False,
                        "writtenBytes": size_b,
                    },
                    data_dir=data_dir,
                )
                self.assertEqual(r_edit["outcome"], "resolved")
                self.assertEqual(r_edit["dimension"], "code")
                self.assertEqual(r_edit["fixtureId"], "code_single_create")

            # Verify persisted disk rows: legacy v1 preserved, new v2 rows clean
            saved = json.loads(stats_path.read_text(encoding="utf-8"))
            rows = saved["buckets"][bucket]
            legacy_rows = [r for r in rows if r.get("evaluatorVersion") == "e1"]
            v2_rows = [r for r in rows if r.get("evaluatorVersion") == EVALUATOR_VERSION]
            self.assertEqual(len(legacy_rows), 12)
            self.assertEqual(len(v2_rows), 5)

            by_run = {r["runId"]: r for r in v2_rows}
            for i in range(3):
                qr = by_run[f"qa_{i}"]
                self.assertEqual(qr["dimension"], "qa_readonly")
                self.assertEqual(qr["outcome"], "answered")
                self.assertIsNone(qr["batchSucceeded"])
                self.assertIsNone(qr["successfulPayloadBytes"])
                self.assertNotIn("independentBatchUse", qr.get("diagnostics") or {})

            for tag, size_b in (("short", 20), ("long", 3011)):
                er = by_run[f"run_{tag}"]
                self.assertEqual(er["outcome"], "resolved")
                self.assertEqual(er["dimension"], "code")
                self.assertEqual(er["successfulPayloadBytes"], size_b)
                self.assertFalse(er["batchAttempted"])
                self.assertIsNone(er["batchSucceeded"])
                self.assertNotIn("independentBatchUse", er.get("diagnostics") or {})

            # Synthetic arbitrary fixture IDs (like random run IDs) must be clamped to CONTROLLED_FIXTURE_IDS
            for i in range(25):
                record_turn_outcome(
                    ctx,
                    {
                        "runId": f"syn_{i}",
                        "turnId": f"syn_t{i}",
                        "status": "completed",
                        "dimension": "code",
                        "fixtureId": f"random_user_word_{i}",
                        "operationVerified": True,
                        "readbackVerified": True,
                    },
                    data_dir=data_dir,
                )
            t_clamped = build_turn_capability_context(ctx, data_dir=data_dir)
            # Only code_single_create + turn -> 2 controlled fixtures (< 3), MUST stay shadow!
            self.assertEqual(t_clamped["capabilityProfile"]["evidence"]["code"]["fixtureCount"], 2)
            self.assertFalse(t_clamped["hasActionableAdvice"])
            self.assertIsNone(t_clamped["capabilityAdvice"])
            self.assertIn("code_single_create", CONTROLLED_FIXTURE_IDS)
            self.assertIn("code_single_edit", CONTROLLED_FIXTURE_IDS)
            self.assertIn("code_batch_commit", CONTROLLED_FIXTURE_IDS)

            # Adding a 3rd genuine controlled fixture unlocks soft advice (permissionDelta=[])
            record_turn_outcome(
                ctx,
                {
                    "runId": "real_batch_1",
                    "turnId": "tb1",
                    "status": "completed",
                    "dimension": "code",
                    "fixtureId": "code_batch_commit",
                    "operationVerified": True,
                    "readbackVerified": True,
                    "batchAttempted": True,
                    "batchSucceeded": True,
                    "writtenBytes": 4096,
                },
                data_dir=data_dir,
            )
            t_ok = build_turn_capability_context(ctx, data_dir=data_dir)
            self.assertEqual(t_ok["capabilityProfile"]["evidence"]["code"]["fixtureCount"], 3)
            self.assertTrue(t_ok["hasActionableAdvice"])
            self.assertEqual(t_ok["capabilityAdvice"]["permissionDelta"], [])

            # Batch attempted and failed -> unresolved_model with batchSucceeded=False
            r_bf = record_turn_outcome(
                ctx,
                {
                    "runId": "real_batch_fail",
                    "turnId": "tbf",
                    "status": "completed",
                    "dimension": "code",
                    "fixtureId": "code_batch_commit",
                    "operationVerified": True,
                    "readbackVerified": True,
                    "batchAttempted": True,
                    "batchSucceeded": False,
                },
                data_dir=data_dir,
            )
            self.assertEqual(r_bf["outcome"], "unresolved_model")


class TestTrackFKnowledgeAndRecall(unittest.TestCase):
    def test_zero_stale_qa_check_model_in_knowledge(self) -> None:
        leftovers: list[str] = []
        for path in sorted(KNOWLEDGE_DIR.rglob("*.md")):
            text = path.read_text(encoding="utf-8")
            if "qa_check_model" in text:
                leftovers.append(str(path.relative_to(KNOWLEDGE_DIR)))
        self.assertEqual(leftovers, [], f"Stale qa_check_model references remain: {leftovers}")

    def test_catalog_digest_and_sectioned_read_compatibility(self) -> None:
        cat = list_skills_catalog(limit=200)
        self.assertTrue(cat["ok"])
        self.assertEqual(cat["total"], 51)
        self.assertEqual(len(cat["clusters"]), 7)
        total_sections = 0
        for entry in cat["skills"]:
            self.assertTrue(entry["exists"], entry["id"])
            self.assertEqual(len(entry["digest"]), 12, entry["id"])
            self.assertTrue(entry["purpose"], f"Missing purpose for {entry['id']}")
            self.assertTrue(entry["platforms"], f"Missing platforms for {entry['id']}")
            total_sections += entry["sectionCount"]
        self.assertEqual(total_sections, 255)

        # Digest matches load_skill_section version/digest
        sid = "trees_foliage"
        full = load_skill_section(sid, "full")
        self.assertTrue(full["ok"])
        self.assertEqual(full["digest"], full["version"])
        self.assertEqual(full["digest"], get_skill_digest(sid))

        # Section pagination + multi-section + partial failure + stale cursor
        p1 = load_skill_section(sid, "full", max_chars=500)
        self.assertTrue(p1["ok"] and p1["truncated"] and p1["nextCursor"])
        p2 = load_skill_section(sid, "full", cursor=p1["nextCursor"], max_chars=500)
        self.assertTrue(p2["ok"])
        self.assertEqual(p2["offset"], 500)

        multi = load_skill_section(sid, sections=["1", "5", "99"])
        self.assertTrue(multi["ok"])
        self.assertEqual(multi["status"], "partial")
        self.assertTrue(multi["failedSections"])

        stale_cur = f"v1:000000000000:{p1['nextCursor'].split(':')[2]}:500"
        res_stale = load_skill_section(sid, "full", cursor=stale_cur)
        self.assertFalse(res_stale["ok"])
        self.assertEqual(res_stale["errorCode"], "REVISION_CHANGED")

    def test_public_14_probes_top3_recall(self) -> None:
        top1 = 0
        top3 = 0
        misses = []
        for q, golds in PUBLIC_14_PROBES:
            res = search_skills(q, limit=5)
            ids = [s["id"] for s in res["skills"]]
            if ids and ids[0] in golds:
                top1 += 1
            if set(ids[:3]) & golds:
                top3 += 1
            else:
                misses.append((q, golds, ids))
        self.assertGreaterEqual(top3, 13, f"Public 14 Top3={top3}/14, misses={misses}")
        self.assertGreaterEqual(top1, 12, f"Public 14 Top1={top1}/14")

    def test_heldout_42_probes_top3_at_least_85_percent(self) -> None:
        top1 = 0
        top3 = 0
        misses = []
        for q, golds in HELDOUT_42_PROBES:
            res = search_skills(q, limit=5)
            ids = [s["id"] for s in res["skills"]]
            if ids and ids[0] in golds:
                top1 += 1
            if set(ids[:3]) & golds:
                top3 += 1
            else:
                misses.append((q, sorted(golds), ids[:5]))
        ratio = top3 / len(HELDOUT_42_PROBES)
        self.assertGreaterEqual(
            ratio,
            0.85,
            f"Held-out 42 Top3={top3}/42 ({ratio:.1%}), Top1={top1}/42, misses={misses}",
        )

    def test_negative_14_controls_stay_clean(self) -> None:
        # Utterances that carry an explicit domain word (e.g. 下雨 / 翻译) may
        # return at most 1 read-only reference if a model explicitly invokes
        # skills.search; they must never mutate state or auto-load content.
        ambiguous_domain_words = {"明天北京会下雨吗？", "请把这段中文翻译成英文"}
        noisy_strict = []
        noisy_ambiguous = []
        for q in NEGATIVE_14_CONTROLS:
            res = search_skills(q, limit=5)
            self.assertTrue(res["ok"])
            self.assertNotIn("firstSkillContent", res)
            self.assertFalse(res.get("mutated", False))
            if q in ambiguous_domain_words:
                if res["total"] > 1:
                    noisy_ambiguous.append((q, [s["id"] for s in res["skills"]]))
            elif res["total"] > 0:
                noisy_strict.append((q, [s["id"] for s in res["skills"]]))
        self.assertEqual(noisy_strict, [], f"Pure chat controls matched skills: {noisy_strict}")
        self.assertEqual(noisy_ambiguous, [], f"Ambiguous controls returned >1 hit: {noisy_ambiguous}")

    def test_g11_multilingual_numeral_stylized_recall_and_negatives(self) -> None:
        desired = {"stylized_lowpoly_npr_voxel", "stylized_anime_lighting_cel_rim"}
        queries = (
            "3渲2的建模",
            "三渲二 赛璐璐 描边",
            "NPR toon shading",
            "3D转2D动漫描边",
        )
        for q in queries:
            res = search_skills(q, limit=5)
            self.assertTrue(res["ok"])
            self.assertEqual(res["query"], q)
            ids = [s["id"] for s in res["skills"]]
            self.assertTrue(
                desired.intersection(ids),
                f"Expected one of {sorted(desired)} in top-5 for {q!r}, got {ids}",
            )

        # Unrelated file-IO / rigid-body queries must not pull stylized NPR skills.
        for neg_q in ("普通文件读写", "纯物理刚体碰撞", "读取项目 json 配置文件"):
            res = search_skills(neg_q, limit=5)
            ids = set(s["id"] for s in res["skills"])
            self.assertFalse(
                desired.intersection(ids),
                f"Negative query {neg_q!r} wrongly matched stylized skills: {sorted(ids)}",
            )


if __name__ == "__main__":
    unittest.main()
