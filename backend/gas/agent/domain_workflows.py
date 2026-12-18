"""Smart 8-Domain Game-Dev Workflow Router, Sub-Tracks, Stage 0 Concept Art & Dynamic Stage Footers.

Routes every turn into 1 of 8 specialized game-dev workflows (with automatic sub-track
disambiguation inside Character/Creature, Scene Props/Foliage, and Animation/VFX):
1. character_outfit      -> sub-tracks: humanoid_outfit | creature_monster
2. scene_prop_foliage    -> sub-tracks: hard_surface | foliage_organic
3. map_level             -> multi-angle concept + vertical layers + 5-pt ground + 3-tier eco clusters
4. gameplay_system       -> server-authoritative + live-tunable Config contract + security & functional Playtest
5. ui_hud                -> optional Stage 0 mockup + theme tokens + dual gate (4-screen UI + Playtest)
6. animation_vfx         -> sub-tracks: rig_animation | vfx_juice (dual-angle 8-frame WebP)
7. debug_qa_opt          -> strictly read-only root-cause lock -> minimal fix -> domain-matched regression
8. design_orchestration  -> cross-domain breakdown + style lock + ask_user -> domain dispatch -> integration
"""

from __future__ import annotations

from pathlib import Path
import re
import sys
from typing import Any

from ..config import APP_DATA_DIR, bundle_root
from ..engines.concept_art import detect_concept_art_intent

KNOWLEDGE_DIR = bundle_root() / "knowledge"
USER_KNOWLEDGE_OVERRIDE_DIR = APP_DATA_DIR / "knowledge"

WORKFLOW_DOMAIN_CATALOG: list[dict[str, Any]] = [
    {
        "id": "auto",
        "label": "自动工种",
        "shortLabel": "自动工种",
        "icon": "🧭",
        "desc": "根据指令与上下文自动分流到最匹配的专属工作流",
        "playbookFiles": [],
        "preferredTools": [],
        "gateKind": "auto",
    },
    {
        "id": "character_outfit",
        "label": "角色与怪物建模",
        "shortLabel": "角色怪物",
        "icon": "🎭",
        "desc": "自动区分人形服饰（分件母版锁定+Cloth Sim）与非人怪物（整只解剖剪影+高烘低），体型严格按多角度效果图定",
        "playbookFiles": ["modeling_experience.md"],
        "preferredTools": [
            "find_reference_art",
            "generate_concept_art",
            "model_part_sculpt",
            "blender_run",
            "qa_check_model(deep_audit=True)",
            "studio_isolate_render_model",
        ],
        "gateKind": "visual",
    },
    {
        "id": "scene_prop_foliage",
        "label": "场景部件与植被建模",
        "shortLabel": "场景建模",
        "icon": "🏛️",
        "desc": "多角度效果图先行；硬表面 Sculta/Blender 与植被/山石 Blender 双子线，四视图对照与深度回读",
        "playbookFiles": ["scene_prop_modeling_experience.md"],
        "preferredTools": [
            "find_reference_art",
            "generate_concept_art",
            "sculta_eval",
            "blender_run",
            "qa_check_model(deep_audit=True, ground_z=0.0)",
            "studio_isolate_render_model",
        ],
        "gateKind": "visual",
    },
    {
        "id": "map_level",
        "label": "地图与关卡构建",
        "shortLabel": "地图构建",
        "icon": "🗺️",
        "desc": "多角度效果图组、高低差/多层穿透射线探测、5 点贴地/陡坡石基、三级生态簇与 4 机位实机联拍对照",
        "playbookFiles": ["map_making_experience.md"],
        "preferredTools": [
            "find_reference_art",
            "generate_concept_art",
            "studio_scene_graph",
            "studio_apply_scene_patch",
            "studio_capture_snapshot(multi_angle=True)",
            "studio_evidence_packet",
        ],
        "gateKind": "visual",
    },
    {
        "id": "gameplay_system",
        "label": "核心玩法与系统",
        "shortLabel": "玩法系统",
        "icon": "⚙️",
        "desc": "服务端权威 + 标准可热调 Config 表（对接画布实时调参）+ 静态检查/防外挂压测/实机业务断言",
        "playbookFiles": ["gameplay_systems_experience.md"],
        "preferredTools": [
            "read_file",
            "write_file",
            "edit_file",
            "studio_sync_script",
            "qa_check_scripts",
            "qa_check_security",
            "studio_verify_gameplay",
        ],
        "gateKind": "gameplay",
    },
    {
        "id": "ui_hud",
        "label": "UI 与多屏交互",
        "shortLabel": "UI 交互",
        "icon": "📱",
        "desc": "可选视觉稿定调 + 主题配置表 + 纯 Scale 四端响应式 + 代码级四端体检与 Playtest 双门禁",
        "playbookFiles": ["ui_ux_experience.md"],
        "preferredTools": [
            "generate_concept_art",
            "write_file",
            "edit_file",
            "studio_sync_script",
            "qa_check_ui",
            "studio_verify_gameplay",
        ],
        "gateKind": "ui",
    },
    {
        "id": "animation_vfx",
        "label": "骨骼动作与特效",
        "shortLabel": "动作特效",
        "icon": "🎞️",
        "desc": "自动区分骨骼动作（人形/怪物骨架+Marker）与技能特效（三层VFX+打击感+热调参数），双机位 8 帧 WebP 验收",
        "playbookFiles": ["animation_vfx_experience.md"],
        "preferredTools": [
            "blender_run",
            "studio_execute_luau",
            "studio_capture_motion_preview",
            "qa_check_model",
        ],
        "gateKind": "motion",
    },
    {
        "id": "debug_qa_opt",
        "label": "排查修复与专项质检",
        "shortLabel": "排查质检",
        "icon": "🩺",
        "desc": "先纯只读抓证锁唯一根因，再最小侵入精准修复，最后自动触发对应域回归门禁",
        "playbookFiles": ["debug_opt_experience.md"],
        "preferredTools": [
            "qa_check_scripts",
            "qa_check_security",
            "qa_check_ui",
            "qa_check_model",
            "studio_audit_scene",
            "studio_evidence_packet",
            "studio_verify_gameplay",
        ],
        "gateKind": "auto",
    },
    {
        "id": "design_orchestration",
        "label": "方案定调与跨领域总控",
        "shortLabel": "总控规划",
        "icon": "📐",
        "desc": "跨工种大需求：先拆依赖、锁全局风格色板并由用户拍板，再按工种分流或派发隔离 Worker 联调交付",
        "playbookFiles": ["design_orchestration_experience.md"],
        "preferredTools": [
            "ask_user",
            "build_plan_upsert",
            "spawn_worker",
            "list_workers",
            "read_file",
        ],
        "gateKind": "auto",
    },
]

DOMAIN_BY_ID: dict[str, dict[str, Any]] = {d["id"]: d for d in WORKFLOW_DOMAIN_CATALOG}
VALID_CONCRETE_DOMAINS: frozenset[str] = frozenset(d["id"] for d in WORKFLOW_DOMAIN_CATALOG if d["id"] != "auto")

# Domain detection signals
_CHAR_OUTFIT_RE = re.compile(
    r"(角色模型|人物模型|敌人模型|怪物模型|生物模型|野兽|巨龙|飞龙|史莱姆|魔像|石魔|树精|异形|触手|蜘蛛怪|骷髅兽|狼人|骑士|守夜人|巡卫|boss|头盔|面甲|面罩|兜帽|肩甲|护喉|护颈|胸甲|背甲|裙甲|臂铠|腿甲|战靴|披风|风衣|长袍|大衣|服饰|服装|衣褶|布料|盔甲|重甲|软装|人型|素体|分部件|分件精雕|逐件精雕|单独精雕|母版锁定|cloth\s*sim|tasset|pauldron|cuirass|helmet|character\s*model|creature|monster)",
    re.IGNORECASE,
)
_CREATURE_MONSTER_RE = re.compile(
    r"(非人|四足|野兽|怪兽|怪物|巨兽|巨龙|飞龙|恶龙|龙类|史莱姆|魔像|石魔|树精|虫族|蜘蛛|蝎子|触手|多臂|翼魔|异形|生物体|灵兽|坐骑|狼|熊|虎|狮|蛇|creature|monster|beast|dragon|slime|golem|quadruped|spider)",
    re.IGNORECASE,
)
_HUMANOID_OUTFIT_RE = re.compile(
    r"(人形|人型|人物|主角|玩家|npc|骑士|守夜人|武士|法师|刺客|战士|少女|少年|头盔|面甲|兜帽|肩甲|护喉|胸甲|裙甲|臂铠|战靴|披风|风衣|长袍|大衣|服饰|服装|衣褶|盔甲|重甲|布料|素体|humanoid|knight|armor|outfit|helmet|cloak)",
    re.IGNORECASE,
)
_WEAPON_GEAR_RE = re.compile(
    r"(武器|大剑|长剑|巨剑|长戟|长矛|战斧|盾牌|法杖|弓箭|手枪|步枪|双刀|匕首|镰刀|sword|halberd|shield|staff|axe|weapon)",
    re.IGNORECASE,
)
_SCENE_PROP_RE = re.compile(
    r"(场景部件|建筑模型|建筑套件|模块化|塔楼|风车|神庙|教堂|钟楼|拱门|石桥|桥梁|房屋|木屋|城墙|柱子|柱础|大门|路灯|灯笼|宝箱|木箱|酒桶|木桶|栅栏|长椅|水井|雕塑|雕像|祭坛|水晶|蘑菇|道具模型|武器模型|大剑|长戟|盾牌|法杖|齿轮|机关模型|传送门|跳板|载具|树木|果树|松树|柏树|柳树|灌木|树冠|草丛|藤蔓|花丛|岩石|山石|巨石|sculta|forma|trim\s*sheet|prop|foliage|modular\s*kit)",
    re.IGNORECASE,
)
_FOLIAGE_SUB_RE = re.compile(
    r"(树|松树|柏树|柳树|果树|灌木|树冠|树干|叶簇|草丛|藤蔓|花丛|岩石|巨石|山石|植被模型|foliage|tree|bush|rock|boulder)",
    re.IGNORECASE,
)
_MODEL_ACTION_RE = re.compile(
    r"(建模|模型|白模|贴图|材质|倒角|glb|fbx|obj|blend|blender|sculta|forma|uv|pbr|烘焙|重拓扑|雕刻|四视图|三视图|精雕|做旧|战损|面数|拓扑)",
    re.IGNORECASE,
)
_MAP_STRONG_RE = re.compile(
    r"(地图|建图|整张图|全图|地形|地貌|起伏|高低差|悬崖|台地|岸线|河道|瀑布|海湾|主岛|关卡|动线|场景布局|场景摆放|摆放|布景|铺设|撒树|撒草|草地|草坪|植被分布|光影|氛围|天空|天空盒|雾效|天气|夜景|日照|色调|lighting|atmosphere|terrain|level\s*design|scene\s*layout)",
    re.IGNORECASE,
)
_GAMEPLAY_RE = re.compile(
    r"(玩法|系统|机制|战斗|攻击|伤害|血量|技能|背包|库存|装备系统|商店|购买|经济|金币|货币|任务|剧情|对话|存档|datastore|排行榜|联机|同步|服务端|客户端|remote|remoteevent|remotefunction|script|localscript|modulescript|luau|重生|掉落|刷新|ai寻路|状态机|行为树|playtest)",
    re.IGNORECASE,
)
_UI_HUD_RE = re.compile(
    r"(\bui\b|\bhud\b|界面|弹窗|菜单|按钮|血条|经验条|技能栏|快捷栏|背包界面|商店界面|主菜单|结算界面|排行榜界面|排版|布局|适配|手机端|竖屏|横屏|平板|ipad|iphone|刘海|安全区|screengui|startergui|playergui|udim2|uiscale|resetonspawn|响应式|触控|图标)",
    re.IGNORECASE,
)
_ANIM_VFX_RE = re.compile(
    r"(骨骼|绑骨|蒙皮|权重|骨架|armature|skinnedmesh|motor6d|动作|动画|摆动|旋转动画|步态|走路|跑步|待机|idle|walk|run|挥砍|连招|重斩|格挡|受击|硬直|布娃娃|ragdoll|nla|keyframe|外八字|滑步|穿胸|穿模动画|特效|vfx|粒子|刀光|火焰|光效|打击感|顿帧|震屏|shader|着色器)",
    re.IGNORECASE,
)
_VFX_SUB_RE = re.compile(
    r"(特效|vfx|粒子|particle|刀光|trail|beam|火焰|雷电|烟雾|光效|残影|技能特效|爆发|打击感|顿帧|hitstop|震屏|shader|着色器)",
    re.IGNORECASE,
)
_RIG_SUB_RE = re.compile(
    r"(骨骼|绑骨|蒙皮|权重|骨架|armature|skinnedmesh|motor6d|动作|动画|步态|走路|跑步|待机|idle|walk|run|挥砍|连招|重斩|格挡|受击|硬直|布娃娃|ragdoll|nla|keyframe|外八字|滑步|穿胸)",
    re.IGNORECASE,
)
_DEBUG_QA_RE = re.compile(
    r"(修bug|修复bug|排查|诊断|查错|报错|异常|崩溃|卡死|失灵|没生效|不显示|显示不出来|为什么|检查一下|体检|质检|审计|防外挂|安全压测|漏洞|掉帧|卡顿|性能优化|draw\s*call|内存泄漏|microprofiler|qa|audit|debug|fix\s*bug|error|traceback)",
    re.IGNORECASE,
)
_ORCH_RE = re.compile(
    r"(方案|策划案|架构设计|设计文档|拆解计划|总控|从零做一套完整|完整游戏|完整副本|全套.*系统.*模型|先规划|统筹|分批派发)",
    re.IGNORECASE,
)
_AUDIO_CAMERA_FEEL_RE = re.compile(
    r"(音频|音效|音乐|bgm|sfx|混音|声音|音量|soundgroup|闪避|ducking|相机|镜头|第三人称|第一人称|锁敌|fov|手感|打击感|顿帧|hitstop|震屏|跳跃|土狼时间|coyote|输入缓冲|摇杆|手柄|死区)",
    re.IGNORECASE,
)
_BIG_SYSTEM_RE = re.compile(
    r"(整套|完整|从零|新建|打造|架构|大系统|战斗系统|背包系统|经济系统|商店系统|任务系统|存档系统|主菜单|完整hud|整套ui)",
    re.IGNORECASE,
)


def list_workflow_domains() -> list[dict[str, Any]]:
    """Return catalog metadata safe to send to frontend & API callers."""
    return [
        {
            "id": d["id"],
            "label": d["label"],
            "shortLabel": d["shortLabel"],
            "icon": d["icon"],
            "desc": d["desc"],
            "preferredTools": list(d["preferredTools"]),
            "gateKind": d["gateKind"],
        }
        for d in WORKFLOW_DOMAIN_CATALOG
    ]


def _read_knowledge_file(filename: str) -> str:
    builtin = KNOWLEDGE_DIR / filename
    if getattr(sys, "frozen", False):
        ovr = USER_KNOWLEDGE_OVERRIDE_DIR / filename
        if ovr.is_file():
            try:
                return ovr.read_text(encoding="utf-8").strip()
            except OSError:
                pass
    if builtin.is_file():
        try:
            return builtin.read_text(encoding="utf-8").strip()
        except OSError:
            pass
    return ""


def _resolve_sub_track(domain: str, user_text: str) -> str:
    txt = user_text or ""
    if domain == "character_outfit":
        # Morphology rule (NOT friend/foe!): armored humanoid knights/Bosses -> humanoid_outfit;
        # beasts, dragons, slimes, golems, quadrupeds, non-humanoid monsters -> creature_monster!
        h_creature = len(_CREATURE_MONSTER_RE.findall(txt))
        h_human = len(_HUMANOID_OUTFIT_RE.findall(txt))
        if h_creature > 0 and h_human == 0:
            return "creature_monster"
        if h_creature >= h_human + 2:
            return "creature_monster"
        return "humanoid_outfit"
    if domain == "scene_prop_foliage":
        return "foliage_organic" if _FOLIAGE_SUB_RE.search(txt) else "hard_surface"
    if domain == "animation_vfx":
        h_vfx = len(_VFX_SUB_RE.findall(txt))
        h_rig = len(_RIG_SUB_RE.findall(txt))
        if h_vfx > 0 and h_vfx >= h_rig:
            return "vfx_juice"
        return "rig_animation"
    return ""


def _sub_track_display_hint(sub_track: str) -> str:
    return {
        "humanoid_outfit": "（人形与服饰子线 · 分件母版锁定）",
        "creature_monster": "（非人怪物与生物子线 · 整体解剖剪影 + 高烘低）",
        "hard_surface": "（硬表面建筑/道具子线 · Sculta/Blender）",
        "foliage_organic": "（自然植被/山石子线 · Blender）",
        "rig_animation": "（骨骼绑定与动作子线 · 双机位 8 帧 WebP）",
        "vfx_juice": "（技能特效与打击感子线 · 三层 VFX + 热调参数）",
    }.get(sub_track, "")


def classify_workflow_domain(
    user_text: str,
    *,
    requested_domain: str | None = None,
    mode: str = "agent",
    has_reference: bool = False,
    has_picks: bool = False,
    picks: list[dict[str, Any]] | None = None,
    mentioned_files: list[str] | None = None,
) -> dict[str, Any]:
    """Classify the current turn into one of 8 specialized domain workflows + sub-track (or honor user lock)."""
    req = str(requested_domain or "auto").strip().lower()
    if req in VALID_CONCRETE_DOMAINS:
        meta = DOMAIN_BY_ID[req]
        sub_track = _resolve_sub_track(req, user_text)
        return {
            "requestedDomain": req,
            "domain": req,
            "domainLabel": meta["label"],
            "domainShortLabel": meta["shortLabel"],
            "domainIcon": meta["icon"],
            "subTrack": sub_track,
            "domainLocked": True,
            "autoDetected": False,
            "reason": f"已手动锁定专属工作流：{meta['icon']} {meta['label']}{_sub_track_display_hint(sub_track)}",
            "secondaryDomains": [],
        }

    txt = (user_text or "").strip()
    scores: dict[str, float] = {d: 0.0 for d in VALID_CONCRETE_DOMAINS}

    def _hits(pat: re.Pattern[str]) -> int:
        return len(pat.findall(txt))

    h_char = _hits(_CHAR_OUTFIT_RE)
    h_prop = _hits(_SCENE_PROP_RE)
    h_model = _hits(_MODEL_ACTION_RE)
    h_map = _hits(_MAP_STRONG_RE)
    h_game = _hits(_GAMEPLAY_RE)
    h_ui = _hits(_UI_HUD_RE)
    h_anim = _hits(_ANIM_VFX_RE)
    h_debug = _hits(_DEBUG_QA_RE)
    h_orch = _hits(_ORCH_RE)

    if h_char:
        scores["character_outfit"] += 3.6 + min(3.0, (h_char - 1) * 1.4)
    if h_prop:
        scores["scene_prop_foliage"] += 3.2 + min(3.0, (h_prop - 1) * 1.3)
    if h_model:
        if h_char > 0:
            scores["character_outfit"] += 2.2
        elif h_prop > 0:
            scores["scene_prop_foliage"] += 2.2
        elif h_anim > 0:
            scores["animation_vfx"] += 1.5
        else:
            scores["scene_prop_foliage"] += 2.0
            scores["character_outfit"] += 1.2

    if h_map:
        scores["map_level"] += 3.2 + min(3.5, (h_map - 1) * 1.3)
    if "效果图" in txt:
        if h_char > 0:
            scores["character_outfit"] += 1.5
        elif h_prop > 0 and h_map == 0:
            scores["scene_prop_foliage"] += 1.5
        elif h_ui > 0 and h_map == 0:
            scores["ui_hud"] += 1.2
        else:
            scores["map_level"] += 2.0

    if h_game:
        scores["gameplay_system"] += 3.0 + min(3.5, (h_game - 1) * 1.2)
    if h_ui:
        scores["ui_hud"] += 3.5 + min(3.0, (h_ui - 1) * 1.4)
    if h_anim:
        scores["animation_vfx"] += 3.4 + min(3.0, (h_anim - 1) * 1.3)
    if h_debug:
        scores["debug_qa_opt"] += 2.8 + min(2.5, (h_debug - 1) * 1.1)
    if h_orch:
        scores["design_orchestration"] += 3.2 + min(2.0, (h_orch - 1) * 1.0)

    # Contextual boost from mentioned files
    for fp in mentioned_files or []:
        low = str(fp or "").lower()
        if low.endswith((".glb", ".gltf", ".fbx", ".obj", ".blend")):
            if any(k in low for k in ("knight", "watchman", "boss", "enemy", "monster", "dragon", "char", "hero", "head", "helmet", "armor", "coat")):
                scores["character_outfit"] += 2.0
            else:
                scores["scene_prop_foliage"] += 1.8
        elif low.endswith((".luau", ".lua")):
            if any(k in low for k in ("ui", "hud", "gui", "menu", "shop", "panel")):
                scores["ui_hud"] += 1.8
            elif any(k in low for k in ("anim", "choreo", "rig", "vfx", "fx")):
                scores["animation_vfx"] += 1.8
            else:
                scores["gameplay_system"] += 1.6

    # Contextual boost from spatial picks
    for p in picks or []:
        anc = p.get("anchor") or {}
        kind = str(anc.get("kind") or "")
        if kind == "model_3d":
            mpath = str(anc.get("modelPath") or "").lower()
            if any(k in mpath for k in ("knight", "watchman", "boss", "enemy", "monster", "char", "hero", "armor")):
                scores["character_outfit"] += 1.8
            else:
                scores["scene_prop_foliage"] += 1.6
        elif kind == "roblox_studio" and h_char == 0 and h_game == 0 and h_ui == 0 and h_anim == 0:
            scores["map_level"] += 1.2

    # Disambiguation rules:
    # 1) "做地图 + 摆树/摆建筑" -> map_level; "建模一棵树/用 Blender 做松树/做石桥模型" -> scene_prop_foliage
    if h_map > 0 and h_prop > 0:
        if h_model > 0 and not any(k in txt for k in ("整张图", "全图", "建图", "铺设", "撒草", "地形", "光影", "氛围", "布景")):
            scores["scene_prop_foliage"] += 2.2
        else:
            scores["map_level"] += 2.0

    # 2) Pure UI/layout tasks shouldn't be hijacked by gameplay_system
    if h_ui > 0 and any(k in txt for k in ("排版", "布局", "按钮", "弹窗", "适配", "竖屏", "横屏", "刘海", "越界", "安全区", "响应式", "resetonspawn")):
        if not any(k in txt for k in ("玩法", "服务端", "存档", "datastore", "战斗", "经济")):
            scores["ui_hud"] += 1.8

    # 3) Explicit bugfix / audit intent wins when not building a brand new asset/system
    if h_debug > 0 and any(k in txt for k in ("排查", "诊断", "体检", "质检", "审计", "防外挂", "掉帧", "卡顿", "报错", "为什么")):
        if not any(k in txt for k in ("新建", "从零", "制作", "建模", "建图", "搭建")):
            scores["debug_qa_opt"] += 2.2

    # 4) Compound multi-domain orchestration check (genuinely balanced 3+ domains, NOT 1 dominant domain with incidental noun hits!)
    concrete_ranked = sorted(
        ((d, scores[d]) for d in ("character_outfit", "scene_prop_foliage", "map_level", "gameplay_system", "ui_hud", "animation_vfx")),
        key=lambda kv: kv[1],
        reverse=True,
    )
    strong_domains = [d for d, sc in concrete_ranked if sc >= 3.0]
    balanced_3 = (
        len(strong_domains) >= 3
        and concrete_ranked[1][1] >= 3.4
        and concrete_ranked[2][1] >= 3.0
        and (concrete_ranked[0][1] - concrete_ranked[1][1]) < 2.2
    )
    if balanced_3 or (mode == "plan" and len(strong_domains) >= 2) or (h_orch > 0 and len(strong_domains) >= 2):
        scores["design_orchestration"] = max(scores["design_orchestration"], max(scores.values()) + 1.5)

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    top_domain, top_score = ranked[0]
    if top_score < 1.0:
        if mode == "plan":
            top_domain = "design_orchestration"
        elif has_reference or has_picks:
            top_domain = "map_level"
        else:
            top_domain = "gameplay_system"

    secondary = [d for d, sc in ranked[1:4] if sc >= 2.8 and d != top_domain]
    meta = DOMAIN_BY_ID[top_domain]
    sub_track = _resolve_sub_track(top_domain, txt)
    sub_hint = _sub_track_display_hint(sub_track)

    return {
        "requestedDomain": "auto",
        "domain": top_domain,
        "domainLabel": meta["label"],
        "domainShortLabel": meta["shortLabel"],
        "domainIcon": meta["icon"],
        "subTrack": sub_track,
        "domainLocked": False,
        "autoDetected": True,
        "reason": f"自动识别为 {meta['icon']} {meta['label']}{sub_hint}",
        "secondaryDomains": secondary,
    }


def _should_insert_stage_0(
    domain: str,
    user_text: str,
    *,
    has_reference: bool,
    multi_view_count: int = 0,
    wants_concept_art: bool = False,
    wants_angle_expand: bool = False,
    is_minor_tweak: bool = False,
) -> tuple[bool, str]:
    """Decide whether Stage 0 (native multi-angle concept art generation/expansion + user lock) is required."""
    if wants_concept_art:
        if wants_angle_expand and has_reference:
            return True, "expand_angles"
        return True, "generate_fresh"
    if is_minor_tweak:
        return False, ""
    if domain in ("character_outfit", "scene_prop_foliage"):
        if not has_reference:
            return True, "missing_ref"
        return False, ""
    if domain == "map_level":
        if not has_reference:
            return True, "missing_ref"
        return False, ""
    if domain == "ui_hud":
        if not has_reference and _BIG_SYSTEM_RE.search(user_text or ""):
            return True, "missing_ui_ref"
        return False, ""
    return False, ""


def _build_stage_0_def(domain: str, sub_track: str, reason_kind: str) -> dict[str, Any]:
    if domain == "map_level":
        angles_desc = "4 视角统一场景效果图组（主英雄视角 / 45° 高空鸟瞰 / 侧翼高低差剖面 / 反向回望）"
        mode_arg = "expand_angles" if reason_kind == "expand_angles" else "multiview"
    elif domain == "character_outfit" and sub_track == "creature_monster":
        angles_desc = "4 视角怪物设定图（3/4 主视角 / 侧面轮廓比例 / 背面结构 / 45° 俯视四足翅尾跨度）"
        mode_arg = "expand_angles" if reason_kind == "expand_angles" else "multiview"
    elif domain == "character_outfit":
        angles_desc = "4 视角角色服饰三视图（3/4 主视角 / 正面 / 侧面 / 背面 Turnaround）"
        mode_arg = "expand_angles" if reason_kind == "expand_angles" else "multiview"
    elif domain == "scene_prop_foliage" and sub_track == "foliage_organic":
        angles_desc = "4 视角植被/山石效果图（3/4 轮廓 / 侧转 90° / 背面 180° / 俯视冠幅）"
        mode_arg = "expand_angles" if reason_kind == "expand_angles" else "multiview"
    elif domain == "scene_prop_foliage":
        angles_desc = "4 视角场景部件效果图（3/4 主视角 / 正立面 / 侧立面厚度与高低差 / 背面顶视封闭）"
        mode_arg = "expand_angles" if reason_kind == "expand_angles" else "multiview"
    else:  # ui_hud
        angles_desc = "桌面端 + 移动端横屏 UI 视觉稿与配色层级参考"
        mode_arg = "multiview"

    action_hint = (
        f"以当前基准效果图作为强锚点，调 `generate_concept_art(mode='expand_angles', domain='{domain}', sub_track='{sub_track}')` 补全{angles_desc}"
        if reason_kind == "expand_angles"
        else f"调用模型原生生图 `generate_concept_art(mode='{mode_arg}', domain='{domain}', sub_track='{sub_track}')`（若为 Antigravity CLI 可直调内置生图工具落盘到 `docs/design/concepts/`），先出主视角再锁风格同步扩出{angles_desc}"
    )
    return {
        "id": "stage_0_concept",
        "title": "Stage 0 · 原生多角度效果图生成与视觉拍板",
        "focus": (
            f"{action_hint}，每个视角严格单次直出（调 `image-generator` 子代理时必附 `STRICT: Call generate_image ONCE only. Do NOT generate v2/v3`，错峰最多 2 并发，禁止 AI 私自反复重画消耗生图配额），"
            "自动生成 2×2 多角度总览并推送到右侧无限画布；"
            "随后直接交由用户审图并调 `ask_user` 请用户决定选用还是修改指定视角（提供「全部选用，按此图开做」「指定某视角修改」「换图/我自拖图」），拍板前严禁直接盲雕/盲建。"
        ),
        "gateKind": "none",
        "shouldCritic": False,
        "readOnlyOrPlanning": True,
    }


def build_domain_stage_plan(
    domain_info: dict[str, Any],
    user_text: str,
    *,
    has_reference: bool = False,
    has_picks: bool = False,
    multi_view_count: int = 0,
    wants_concept_art: bool | None = None,
    wants_angle_expand: bool | None = None,
    is_minor_tweak: bool | None = None,
) -> list[dict[str, Any]]:
    """Return a specialized multi-stage execution plan tailored to the active domain & sub-track."""
    dom = str(domain_info.get("domain") or "gameplay_system")
    sub = str(domain_info.get("subTrack") or _resolve_sub_track(dom, user_text))
    txt = user_text or ""

    intent = detect_concept_art_intent(txt)
    w_gen = intent["wantsConceptArt"] if wants_concept_art is None else bool(wants_concept_art)
    w_exp = intent["wantsAngleExpand"] if wants_angle_expand is None else bool(wants_angle_expand)
    m_twk = intent["isMinorLocalTweak"] if is_minor_tweak is None else bool(is_minor_tweak)

    stages: list[dict[str, Any]] = []
    need_s0, s0_reason = _should_insert_stage_0(
        dom,
        txt,
        has_reference=has_reference,
        multi_view_count=multi_view_count,
        wants_concept_art=w_gen,
        wants_angle_expand=w_exp,
        is_minor_tweak=m_twk,
    )
    if need_s0:
        stages.append(_build_stage_0_def(dom, sub, s0_reason))

    if dom == "character_outfit":
        if sub == "creature_monster":
            stages.extend(
                [
                    {
                        "id": "creature_blockout_silhouette",
                        "title": "Stage 1 · 整只解剖白模与大剪影重心锁定",
                        "focus": "体型、长宽比与头身比**完全以多角度效果图实测轮廓为准**（严禁套死固定倍率；`5.5 studs` 玩家人偶仅作同框视觉标尺）；先搭整只生物体块、重心落地（多足共面 `Z=0`）、翼/尾/四足跨度与攻击特征剪影，产出前/侧/背/顶四视图对照并调 `ask_user` 锁整体解剖比例。",
                        "gateKind": "visual",
                        "shouldCritic": True,
                    },
                    {
                        "id": "creature_head_focal",
                        "title": "Stage 2 · 头颅/口腔内壁与核心弱点精雕锁件",
                        "focus": "调 `model_part_sculpt` 建分件记录，死磕第一视觉焦点（头颅、下颚、实体口腔内壁+舌牙防透空、眼珠/核心弱点），出左效果图放大｜右单件并排对比与 ≥3 处微观差距后调 `ask_user` 锁件。",
                        "gateKind": "visual",
                        "shouldCritic": True,
                    },
                    {
                        "id": "creature_body_appendages",
                        "title": "Stage 3 · 躯干四肢有机融合与外挂硬件嵌插",
                        "focus": "肉身皮肤/肌肉/鳞片走 Voxel Remesh + Sculpt/Multires 保持有机无缝过渡（禁硬切塑料拼缝）；角、獠牙、骨刺、背甲、破损枷锁等刚性外挂分件精雕后精准嵌插对齐，确保多视角无悬空无穿模。",
                        "gateKind": "visual",
                        "shouldCritic": True,
                    },
                    {
                        "id": "creature_retopo_bake_pbr",
                        "title": "Stage 4 · 自动重拓扑、高烘低法线/Cavity 与生物 PBR",
                        "focus": "高模 Sculpt 拓扑经 Quadriflow/Decimate 压进游戏预算，预留非标骨架关节循环边；高烘低 Normal + AO + Curvature，配潮湿高光 vs 干燥角质哑光反差与弱点微弱自发光（先 512px/8spp 诊断再生产烘焙）。",
                        "gateKind": "visual",
                        "shouldCritic": True,
                    },
                    {
                        "id": "final_assembly_bake",
                        "title": "终装 · 深度回读与多角度/标尺同框终验",
                        "focus": "导出 `.glb` 后必跑 `qa_check_model(deep_audit=True, ground_z=0.0)` 核验 0 反转法线/0 破洞/0 浮件，产出前/侧/背/顶四视图与玩家标尺同框实光/夜景对照验效。",
                        "gateKind": "motion" if _ANIM_VFX_RE.search(txt) else "visual",
                        "shouldCritic": True,
                    },
                ]
            )
        else:
            # Humanoid & Outfit sub-track (includes armored humanoid knights / Bosses)
            stages.extend(
                [
                    {
                        "id": "part_1_master",
                        "title": "Part 1 · 核心锚件单独精雕与锁定",
                        "focus": "体型比例**完全以多角度效果图为准**（`5.5 studs` 人偶仅作尺标）；先调 `model_part_sculpt(op='init_plan', asset_kind='character')` 建分件清单；本阶段只做 Part 1 核心锚件（如头盔/头部），用真实 Blender 硬表面/置换/布尔栈 + 实体内颅防空壳与战损做旧，跑 `qa_check_model(deep_audit=True)` + `compare_sheet` 左右放大对比并挑 ≥3 处微观差距后调 `ask_user` 锁定 Part 1 母版。",
                        "gateKind": "visual",
                        "shouldCritic": True,
                    },
                    {
                        "id": "part_2a_secondary",
                        "title": "Part 2A · 次级核心件对接母版精雕",
                        "focus": "调 `model_part_sculpt(op='get_status')` 读取已锁定 Part 1 母版与接缝坐标（严禁改动已锁定件）；只做一组次级件（如肩甲+护喉），合做复杂导致质量下降立刻调 `split_part` 再拆细；跑深度回读、出并排对比图与 3 处微观差距，调 `ask_user` 锁件。",
                        "gateKind": "visual",
                        "shouldCritic": True,
                    },
                    {
                        "id": "part_2b_torso",
                        "title": "Part 2B · 躯干/服饰主结构精雕与锁定",
                        "focus": "严格对齐已锁定 Part 1 & 2A 接缝，雕琢胸甲/风衣主结构、实体内衬与扣具；同标准深度回读 + 多角度并排对比图 + `ask_user` 锁件。",
                        "gateKind": "visual",
                        "shouldCritic": True,
                    },
                    {
                        "id": "part_3_limbs_gear",
                        "title": "Part 3 · 四肢同轴关节与 Cloth Sim 软装",
                        "focus": "肢体严格 0° 同轴 + 凸球冠（≥15% 嵌套余量），披风/战袍/长裙走 Blender Cloth Sim 物理垂坠与低仰角实体封底；同标准验收锁件。",
                        "gateKind": "visual",
                        "shouldCritic": True,
                    },
                ]
            )
            if _WEAPON_GEAR_RE.search(txt):
                stages.append(
                    {
                        "id": "part_4_hero_weapon",
                        "title": "Part 4 · 英雄武器/盾牌独立精雕与握柄对齐",
                        "focus": "独立精雕主武器/盾牌/法杖，按效果图实测比例对齐护手、刃脊倒角、握柄粗细与手掌握持锚点，独立高分辨率 UV 烘焙与四视图对照锁件。",
                        "gateKind": "visual",
                        "shouldCritic": True,
                    }
                )
            stages.append(
                {
                    "id": "final_assembly_bake",
                    "title": "终装 · 全件总装、分套 PBR 烘焙与多角度终验",
                    "focus": "汇总全部已锁定母版，按材质大类拆 3–5 套独立 1024px PBR（先 512px/8spp 诊断再生产烘焙），导出后必过 `qa_check_model(deep_audit=True)` 干净回读与前/侧/背/3/4/低仰角多视角实光对照。",
                    "gateKind": "motion" if _ANIM_VFX_RE.search(txt) else "visual",
                    "shouldCritic": True,
                }
            )
    elif dom == "scene_prop_foliage":
        if sub == "foliage_organic":
            stages.extend(
                [
                    {
                        "id": "foliage_silhouette",
                        "title": "植被体块结构与贴地根颈建模",
                        "focus": "体型、冠幅与枝干比例**完全以多角度效果图为准**；用 Blender 建立自然主干 + 根颈 Flare 贴地下探（防斜坡悬空）与大中体块树冠（严禁散球乱叠或扁纸片面），四视角对照效果图轮廓。",
                        "gateKind": "visual",
                        "shouldCritic": False,
                    },
                    {
                        "id": "foliage_normals_pbr",
                        "title": "法线传递、哑光生态材质与面数预算优化",
                        "focus": "薄叶做微厚度封口与统一法线传递，调柔和哑光树叶/树皮粗糙度反差，控制三角面预算适合全图实例化复用，禁用 `doubleSided` 遮洞。",
                        "gateKind": "visual",
                        "shouldCritic": True,
                    },
                    {
                        "id": "foliage_qa_verify",
                        "title": "深度拓扑回读与多角度实光终验",
                        "focus": "导出 `.glb` 后必过 `qa_check_model(path=..., deep_audit=True, ground_z=0.0)` 核验 0 反转法线/0 浮件/0 破洞，产出前/侧/背/俯视四视图对照效果图与实光接地特写。",
                        "gateKind": "motion" if _ANIM_VFX_RE.search(txt) else "visual",
                        "shouldCritic": True,
                    },
                ]
            )
        else:
            stages.extend(
                [
                    {
                        "id": "prop_scale_structure",
                        "title": "效果图比例锚定与硬表面主体构造",
                        "focus": "外形比例、高低落差与厚度**严格对照多角度效果图**（`5.5 studs` 门洞仅作通行尺标）；优先用 Sculta 或 Blender 硬表面栈（Bevel + Weighted Normal + Exact Boolean）构建主体，补齐柱础/托架/包边等物理承托，底面中心对齐 `Z0=0`（严禁套用人物头盔分件流程）。",
                        "gateKind": "visual",
                        "shouldCritic": False,
                    },
                    {
                        "id": "prop_pbr_weathering",
                        "title": "Trim/单套 PBR 材质、磨损做旧与预算核查",
                        "focus": "单 MeshPart 控制在 1 套 ≤1024px PBR 贴图与平台面数上限内，先 512px 诊断再生产烘焙，用 Curvature 边缘磨损 + AO 缝隙积灰对齐效果图明暗质感。",
                        "gateKind": "visual",
                        "shouldCritic": True,
                    },
                    {
                        "id": "prop_qa_isolate",
                        "title": "深度回读质检与多角度四视图终验",
                        "focus": "导出后必过 `qa_check_model(path=..., deep_audit=True, ground_z=0.0)` 干净回读，再调 `studio_isolate_render_model` 输出前/侧/背/顶四视图与多角度效果图逐面比对（含动态机构则补采多帧预览）。",
                        "gateKind": "motion" if _ANIM_VFX_RE.search(txt) else "visual",
                        "shouldCritic": True,
                    },
                ]
            )
    elif dom == "map_level":
        stages.extend(
            [
                {
                    "id": "layout_atmosphere_terrain",
                    "title": "效果图构图/海拔拆解、资产盘点与光影地形基底",
                    "focus": "先将多角度效果图拆解为「前/中/远景 × 3×3 构图区 + 海拔阶梯表（L0 水面/谷底 → L1 基准面 → L2 高台桥面 → L3 崖顶建筑及架空净空）」；用 1 次 `studio_scene_graph(render_contour=True)` 获取现存 AABB、高程等高线剖面与多层穿透表面；盘点 `assets/CATALOG.md` 与 Studio 精品件（核心地标/特色树缺高质量件时禁方块糊弄）；一次性批量对齐地形起伏、主路净空走廊（≥2.5×身宽）、`Lighting/Sky/Atmosphere` 并**双写同步 `DayNightConfig`**（防 Playtest 回退），锁定主视角对比机位。",
                    "gateKind": "visual",
                    "shouldCritic": False,
                },
                {
                    "id": "causal_dressing",
                    "title": "因果逻辑布景：5 点贴地地标、动线配套与三级生态簇",
                    "focus": "按因果顺序用 1–2 个 `studio_apply_scene_patch` 事务批量落位：① 主地标按黄金分割落位并启用 **5 点底角贴地 + 陡坡 `autoFoundation` 石基**（上下多层结构用 `targetY` 精准落指定层，绝不飞到屋顶/桥面）；② 路灯/长椅/指示牌/台阶用 `facePoint` 顺路切线朝向道路，门口配前坪/墙角配草石压缝；③ 用 `scatter_clusters` 按坡度/高度/水岸规则铺 **1 主树 + 1–2 伴生 + 根部草石压脚**三级生态簇，并传 `roadCorridors` 避让主路与既有建筑 AABB。",
                    "gateKind": "visual",
                    "shouldCritic": False,
                },
                {
                    "id": "multiangle_color_polish",
                    "title": "多角度实机联拍、效果图并排对照与三区色差精修",
                    "focus": "1 次调 `studio_capture_snapshot(multi_angle=True)` 联拍 4 机位（主英雄/45°鸟瞰/带高度标尺侧翼剖面/反向回望）并产出 2×2 总览与效果图对照板；跑 `studio_evidence_packet` 按**天空/中景/地面三区亮度差与 Lab ΔE**精准微调光照/雾效/地表色，严控局域光防溢染、清零悬空与灰白模。",
                    "gateKind": "visual",
                    "shouldCritic": True,
                },
                {
                    "id": "playability_final_audit",
                    "title": "首屏视野、可通行性自检与冷眼终验存盘",
                    "focus": "核查出生点首屏开阔无遮挡（镜头前 8–15 studs 留白）、主路到主地标与高低层阶梯连贯无空气墙/掉水死区、纯装饰件关闭 `CanCollide/CanTouch/CanQuery`、复位相机 `Custom`，确认多角度实机联拍冷眼达标后即时存盘。",
                    "gateKind": "visual",
                    "shouldCritic": True,
                },
            ]
        )
    elif dom == "gameplay_system":
        big_sys_hint = (
            "本轮属大型复合玩法系统，定完契约与核心数值表后如存在交互/数值方向分歧，先调 `ask_user` 请用户拍板再写逻辑；"
            if _BIG_SYSTEM_RE.search(txt)
            else ""
        )
        stages.extend(
            [
                {
                    "id": "architecture",
                    "title": "数据契约、可热调 Config 表与服务端边界",
                    "focus": (
                        f"先读取既有脚本与 Remote 定义，明确服务端权威状态、重生安全生命周期与 DataStore 方案（严禁破坏既有系统）；"
                        f"{big_sys_hint}"
                        "所有玩法数值（伤害、CD、移速、跳跃、范围、价格、掉率、顿帧等）**严禁硬编码散落**，必须收口至标准配置模块（如 `src/shared/Configs/<System>Config.luau` 附中文注释与建议区间），并预留 `ReplicatedStorage.LiveTuning` Attribute 优先覆写读取钩子以对接画布实时调参。"
                    ),
                    "gateKind": "none",
                    "shouldCritic": False,
                },
                {
                    "id": "core_logic",
                    "title": "服务端核心逻辑与防外挂防线实现",
                    "focus": "编写核心 ModuleScript 与服务端 Script，补齐类型/上下限/NaN/频控/距离权限校验与 DataStore `pcall`+`UpdateAsync`+`BindToClose` 保护，随后跑 `qa_check_scripts` 至 0 Error。",
                    "gateKind": "none",
                    "shouldCritic": False,
                },
                {
                    "id": "client_sync",
                    "title": "客户端交互反馈与 Studio 同步",
                    "focus": "实现客户端响应、本地预测纠偏与手感反馈并同步进 Roblox Studio（注意 Edit 模式 ModuleScript 热更需 `:Clone()` 绕过 require 缓存）。",
                    "gateKind": "none",
                    "shouldCritic": False,
                },
                {
                    "id": "security_playtest",
                    "title": "防外挂压测与带业务断言的 Playtest 终验",
                    "focus": "依次通过 `qa_check_scripts`、`qa_check_security`（防外挂恶意包压测）与 `studio_verify_gameplay`：必须传入针对本轮新功能的 `server_test_luau` / `client_test_luau` 实机业务断言（真模拟扣血/购买/存档/重生，而非仅进图空站 3 秒），确认 0 Error / 0 Infinite yield。",
                    "gateKind": "gameplay",
                    "shouldCritic": False,
                },
            ]
        )
    elif dom == "ui_hud":
        stages.extend(
            [
                {
                    "id": "ui_layout",
                    "title": "主题配置表与四端响应式布局架构",
                    "focus": "按模块化拆分 UI 构建与控制器（禁巨型单脚本），配色/字号/边距收口进统一 UI Theme Config 表（方便后续画布快调）；统一使用 `Scale + AnchorPoint + UISizeConstraint/UIAspectRatioConstraint + UIListLayout/UIGridLayout`，按钮 ≥42px，避开刘海安全区，常驻 HUD 设 `ResetOnSpawn=false`，规范 `DisplayOrder` 分层与弹窗防穿透。",
                    "gateKind": "none",
                    "shouldCritic": False,
                },
                {
                    "id": "ui_wire_interact",
                    "title": "状态绑定、交互动效与 Studio 同步",
                    "focus": "接入数据状态更新、键鼠/触屏/手柄交互反馈与轻量 Tween 动效，处理弹窗互斥开关与文本防溢出（`TextScaled`+`UITextSizeConstraint`），同步到 StarterGui / 客户端脚本。",
                    "gateKind": "none",
                    "shouldCritic": False,
                },
                {
                    "id": "ui_multiscreen_verify",
                    "title": "四端多屏越界体检与 Playtest 首屏双终验",
                    "focus": "代码级双门禁：必过 `qa_check_ui`（Desktop / iPhone 横竖屏 / iPad 零越界、零按钮重叠、零小按钮）+ `studio_verify_gameplay`（Playtest 首屏与交互 0 报错），并交冷眼评审核查视觉清晰度与排版美感。",
                    "gateKind": "ui",
                    "shouldCritic": True,
                },
            ]
        )
    elif dom == "animation_vfx":
        if sub == "vfx_juice":
            stages.extend(
                [
                    {
                        "id": "vfx_layers_config",
                        "title": "特效三层结构、色板与可热调参数表",
                        "focus": "按「蓄力前摇 → 爆发核心 → 残影余烬」三层拆解 VFX，严控局域光源亮度/Range 防溢染角色衣着；将发射速率、粒子尺寸、色调、顿帧时长、震屏幅度收口进标准 VFX Config（支持 `LiveTuning` 热调）。",
                        "gateKind": "none",
                        "shouldCritic": False,
                    },
                    {
                        "id": "vfx_juice_sync",
                        "title": "粒子/刀光搭建、打击感联动与对象池清理",
                        "focus": "搭建 ParticleEmitter / Beam / Trail，将爆发点绑定至动作 `KeyframeMarker` 同步触发 Hitstop 顿帧、微震屏与音效；所有临时 VFX 实例必须走对象池或 `Debris:AddItem` 清理防内存泄漏。",
                        "gateKind": "none",
                        "shouldCritic": False,
                    },
                    {
                        "id": "motion_webp_verify",
                        "title": "亮暗景 8 帧 WebP 与分解条图终验",
                        "focus": "严禁静图交差或放 `.html` 到画布！必调 `studio_capture_motion_preview(dual_angle=True)` 输出 8 帧循环 WebP 动图 + 2×4 分解条图，核查节奏感、辨识度与无过曝死白。",
                        "gateKind": "motion",
                        "shouldCritic": True,
                    },
                ]
            )
        else:
            stages.extend(
                [
                    {
                        "id": "rig_or_fx_setup",
                        "title": "完整骨架搭建与分区权重绑定",
                        "focus": "人形配 21–27 骨（双脊柱/锁骨/脚踝/次级裙甲披风）与硬甲 1.0 / 软布平滑权重（≤4 骨/点）；非人怪物按实际形态建自定义骨架（四足/翅/尾/下颚），极限姿态核查无撕裂破洞。",
                        "gateKind": "none",
                        "shouldCritic": False,
                    },
                    {
                        "id": "pose_timing_polish",
                        "title": "步态连招节拍、事件标记与防穿模调优",
                        "focus": "按起势蓄力–打击帧–收招节拍调优（人形步态髋外展 ±3° / 巡逻前倾 -5.5°），规范 `AnimationPriority` 分级、伤害/音效触发点绑 `KeyframeMarker`、武器握柄贴手、死亡 Ragdoll 关节限位防穿胸。",
                        "gateKind": "none",
                        "shouldCritic": False,
                    },
                    {
                        "id": "motion_webp_verify",
                        "title": "双机位 8 帧循环 WebP 与分解条图终验",
                        "focus": "严禁静图交差或放 `.html` 到画布！必调 `studio_capture_motion_preview(dual_angle=True)` 输出主 3/4 + 侧面双机位 8 帧 WebP 动图 + 2×4 分解条图（纯 Blender 离线动画亦须产出多帧分解图），逐帧核查循环衔接与步态流畅度。",
                        "gateKind": "motion",
                        "shouldCritic": True,
                    },
                ]
            )
    elif dom == "debug_qa_opt":
        stages.extend(
            [
                {
                    "id": "repro_evidence",
                    "title": "纯只读抓证与唯一根因精准锁定",
                    "focus": "本阶段严格只读抓证，严禁盲猜乱改文件！先用控制台诊断日志或专项体检工具（`qa_check_scripts`/`qa_check_model`/`qa_check_security`/`qa_check_ui`/`studio_audit_scene`/`studio_evidence_packet`）复现并锁定唯一根因；若发现需动大架构或存在高风险分歧，先调 `ask_user` 请用户选「最小热修」还是「彻底重构」。",
                    "gateKind": "none",
                    "shouldCritic": False,
                    "readOnlyOrPlanning": True,
                },
                {
                    "id": "minimal_fix",
                    "title": "最小侵入精准修复",
                    "focus": "仅修改根因相关的最小代码/资产/场景范围，严禁顺手重构无关系统或破坏既有成品，禁空 `pcall` 吞错、禁每帧分配对象。",
                    "gateKind": "none",
                    "shouldCritic": False,
                },
                {
                    "id": "regression_gate",
                    "title": "专项回归门禁与零新增问题验收",
                    "focus": "按实际改动域自动复跑对应代码级硬门禁（脚本静态+Playtest / 模型深度回读 / 四端 UI / 多角度快照）并确认原问题清零、零新增退化后存盘。",
                    "gateKind": "auto",
                    "shouldCritic": False,
                },
            ]
        )
    else:  # design_orchestration
        sec = [DOMAIN_BY_ID[d]["label"] for d in (domain_info.get("secondaryDomains") or []) if d in DOMAIN_BY_ID]
        sec_txt = f"（涉及子域：{' / '.join(sec)}）" if sec else ""
        stages.extend(
            [
                {
                    "id": "scope_decision",
                    "title": "跨领域拆解、全局风格锁与方案拍板",
                    "focus": f"本阶段只做拆解规划与拍板，绝不盲目一锅炖开工！将复合需求按依赖顺序拆清（多角度效果图 → 核心资产建模 → 地图构建 → 玩法/动作/UI → 集成联调）{sec_txt}，锁定跨资产统一明度/饱和度色板与 `SM_/SK_/T_/M_` 归档规范，写入 `build_plan_upsert` 后必调 `ask_user` 请用户确认方案与优先级。",
                    "gateKind": "none",
                    "shouldCritic": False,
                    "readOnlyOrPlanning": True,
                },
                {
                    "id": "domain_dispatch",
                    "title": "按工种分流实施与隔离并行推进",
                    "focus": "严格按各子域对应工种规范逐项推进（可调用 `spawn_worker` 按 modeling/scripting/map/qa 域隔离并行），保证角色/怪物、场景部件、地图、玩法、UI、动作互不串味。",
                    "gateKind": "visual" if (has_reference or has_picks) else "auto",
                    "shouldCritic": False,
                },
                {
                    "id": "integration_gate",
                    "title": "跨模块集成联调、归档入库与全套终验",
                    "focus": "汇总各子域产物进实机联调，按改动域完成静态脚本/安全压测/多屏 UI/Playtest/多角度视觉冷眼终验，同步更新 `assets/CATALOG.md` 后即时存盘。",
                    "gateKind": "auto",
                    "shouldCritic": True,
                },
            ]
        )

    return [{"index": idx, "status": "pending", **st} for idx, st in enumerate(stages, start=1)]


def build_stage_execution_footer(domain_info: dict[str, Any], stage: dict[str, Any]) -> str:
    """Build a domain- & stage-aware execution footer (never leaks map-only commands into Blender/Code/ReadOnly stages!)."""
    dom = str(domain_info.get("domain") or "gameplay_system")
    st_id = str(stage.get("id") or "")
    is_readonly_or_plan = bool(stage.get("readOnlyOrPlanning")) or st_id in ("stage_0_concept", "repro_evidence", "scope_decision")

    if st_id == "stage_0_concept":
        return (
            "本阶段执行铁律（预算 10 步 · 视觉锚点单次直出与用户审图阶段）：\n"
            "1. 优先调 `generate_concept_art`（或 Antigravity CLI 内置 `image-generator`），**每个视角严格只生成 1 次**（子代理 Prompt 首行必写 `STRICT: Call generate_image ONCE only. Do NOT generate v2/v3`，最多 2 并发防 429），严禁 AI 私自重画烧额度，也严禁在用户确认前抢先开雕或建图。\n"
            "2. 拿到首版图立刻落盘并拼四视角总览推到画布，**效果图质检交由用户决定**，立即调 `ask_user`（或输出 `dreamcraft-choice`）请用户选择「全部选用，按此图开做」「指定某视角修改」「我先自己拖图」。"
        )
    if is_readonly_or_plan:
        return (
            "本阶段执行铁律（预算 10 步 · 只读取证/规划拍板阶段）：\n"
            "1. 本阶段专注只读诊断或方案拆解，**严禁提前盲改代码或场景**；用最少次数查询工具一次拿全证据。\n"
            "2. 清晰列出根因或按工种拆解的依赖清单；涉及方向/风险抉择时调 `ask_user` 请用户拍板。"
        )
    if dom in ("character_outfit", "scene_prop_foliage"):
        return (
            "本阶段执行铁律（预算 14 步 · 3D 建模专精阶段）：\n"
            "1. 禁止重复读取 AGENTS.md / MODELING_PIPELINE.md；直接用 `blender_run` / `sculta_eval` + `model_part_sculpt` 落地真实几何与材质改动，严禁空改或只写口头计划。\n"
            "2. 导出 `.glb/.fbx` 后必调 `qa_check_model(deep_audit=True)` 干净回读，并产出多角度四视图 / `compare_sheet` 左右对照图核验；需导入 Roblox Studio 时可直接调 `roblox_open_cloud_upload_asset` 经 Open Cloud 自动上传并入场（免手点 Import 弹窗）。\n"
            "3. 角色/怪物逐件精雕锁母版节点必须调 `ask_user` 请用户拍板锁定后再进入下一件。"
        )
    if dom == "map_level":
        return (
            "本阶段执行铁律（预算 14 步 · 地图关卡专精阶段）：\n"
            "1. 禁止重复读取 AGENTS.md / MODELING_PIPELINE.md；先用 1 次 `studio_scene_graph(render_contour=True)` 获取 AABB/高程等高线/多层垂直表面，再合并为 1–2 个 `studio_apply_scene_patch` 事务一次性落地（5 点贴地/陡坡石基/三级生态簇/道路净空避让）。\n"
            "2. 严禁只做只读探测或口头计划就交卷；改完调 `studio_capture_snapshot(multi_angle=True)` 联拍 4 视角核验，回复末尾附 1 行关键地标/海拔坐标供下阶段复用。\n"
            "3. 仅遇必须由用户拍板的阻塞分歧时调 `ask_user`。"
        )
    if dom in ("gameplay_system", "ui_hud"):
        verify_hint = (
            "改完跑 `qa_check_ui` 四端体检 + `studio_verify_gameplay` 首屏验效。"
            if dom == "ui_hud"
            else "改完跑 `qa_check_scripts` + `qa_check_security` + 带本轮业务断言的 `studio_verify_gameplay`。"
        )
        return (
            "本阶段执行铁律（预算 14 步 · 脚本与界面工程阶段）：\n"
            "1. 禁止重复读取冗余规则文档；直接通过 `read_file` → `write_file`/`edit_file` → `studio_sync_script` 落地真实代码（数值收口标准 Config 表，ModuleScript 热更注意 `:Clone()`）。\n"
            f"2. 严禁只输出口头设计计划不写代码；{verify_hint}\n"
            "3. 仅遇大系统方向或接口分歧时调 `ask_user`。"
        )
    if dom == "animation_vfx":
        return (
            "本阶段执行铁律（预算 14 步 · 骨骼动作与特效阶段）：\n"
            "1. 直接落地真实骨架/动画关键帧/粒子 VFX 改动，将判定点绑至 `KeyframeMarker`、临时特效接对象池/`Debris`、调参收口 Config。\n"
            "2. 验收阶段必调 `studio_capture_motion_preview(dual_angle=True)` 输出双机位 8 帧 WebP + 2×4 分解条图（离线 Blender 亦必出多帧分解图，严禁静图或 `.html` 上画布）。"
        )
    return (
        "本阶段执行铁律（预算 14 步）：\n"
        "1. 禁止重复读取 AGENTS.md 等静态规则文档；合并探测与写入步骤直接落地实际改动，严禁仅口头承诺「我会做…」。\n"
        "2. 改动完成后按所属工种运行对应专项质检与实机验收，并在末尾给出简洁的验证结果摘要。"
    )


def build_domain_workflow_prompt(domain_info: dict[str, Any], *, user_text: str = "") -> str:
    """Build dynamic per-turn workflow directive + domain-specific playbook (zero KV-cache bloat on static prefix)."""
    dom = str(domain_info.get("domain") or "gameplay_system")
    meta = DOMAIN_BY_ID.get(dom) or DOMAIN_BY_ID["gameplay_system"]
    sub = str(domain_info.get("subTrack") or _resolve_sub_track(dom, user_text))

    boundary_notes: dict[str, str] = {
        "character_outfit": (
            "本轮走【角色与怪物建模 · 非人怪物/生物子线】：体型比例完全以多角度效果图为准（禁套死倍率）；先锁整只解剖白模重心与四足接地 → 头颅口腔内壁与弱点精雕 → 躯体有机无缝融合 + 刚性外挂分件嵌插 → 重拓扑高烘低 PBR → 四视图与玩家标尺同框终验。"
            if sub == "creature_monster"
            else "本轮走【角色与怪物建模 · 人形与服饰子线】：体型比例完全以多角度效果图为准；无图或显式要求出图时先走 Stage 0 原生出多角度三视图拍板；复杂角色/盔甲必须走 `model_part_sculpt` 分部件单独精雕与母版锁定 + 并排放大对比 + 实体内衬 + Cloth Sim 软装，严禁一次性脚本凑圆球/圆柱。"
        ),
        "scene_prop_foliage": (
            "本轮走【场景部件建模 · 自然植被/山石子线】：无图或显式要求出图时先走 Stage 0 出多角度效果图拍板；用 Blender 做根颈贴地与体块树冠，四视图对照，严禁套用人物头盔分件或散球乱叠。"
            if sub == "foliage_organic"
            else "本轮走【场景部件建模 · 硬表面建筑/道具子线】：无图或显式要求出图时先走 Stage 0 出多角度效果图拍板；外形比例严格按效果图定，优先用 Sculta 或 Blender 硬表面倒角栈 + Z0=0 落地 + 四视图对照，严禁套用人物头盔分件流程。"
        ),
        "map_level": "本轮走【地图与关卡构建流】：多角度效果图组先行（单图可扩 4 视角）；先查 `studio_scene_graph(render_contour=True)` 看高程等高线与多层穿透表面，再用 `studio_apply_scene_patch` 批量 5 点贴地/陡坡石基/顺路切线/三级生态簇落位，同步 `DayNightConfig`，改完 1 次调 `studio_capture_snapshot(multi_angle=True)` 联拍 4 机位对照并复位相机 `Custom`。",
        "gameplay_system": "本轮走【核心玩法与系统流】：严守服务端权威与防外挂校验，数值集中放标准热调 Config 表（支持 `LiveTuning` Attribute 覆写，禁硬编码），完稿必过 `qa_check_scripts` + `qa_check_security` + 带业务断言的 `studio_verify_gameplay`。",
        "ui_hud": "本轮走【UI 与多屏交互流】：大界面无图可先出视觉稿定调，配色边距入统一 Theme Config，纯 Scale + Constraint、按钮 ≥42px、`ResetOnSpawn=false`、弹窗防穿透，完稿必过 `qa_check_ui` 四端体检 + `Playtest` 首屏双门禁。",
        "animation_vfx": (
            "本轮走【骨骼动作与特效 · 特效与打击感子线】：前摇/爆发/余烬三层结构 + 局域光防溢染 + 热调 VFX Config + `KeyframeMarker` 联动顿帧/震屏/音效 + 对象池/`Debris` 清理，完稿必出双机位 8 帧 WebP + 分解条图。"
            if sub == "vfx_juice"
            else "本轮走【骨骼动作与特效 · 骨骼与动作子线】：人形 21–27 骨或非人怪物自定义骨架 + 分区权重 + `AnimationPriority` 分级与 Marker 绑判定点，完稿必出双机位 8 帧 WebP 动图 + 2×4 分解条图（禁静图与 `.html` 上画布）。"
        ),
        "debug_qa_opt": "本轮走【排查修复与专项质检流】：先纯只读抓证锁唯一根因（大改动先 `ask_user`），再最小侵入精准修复，严禁每帧分配/空 `pcall`/盲改无关代码，修完必跑对应域回归门禁。",
        "design_orchestration": "本轮走【方案定调与跨领域总控流】：先按工种拆分清晰子任务、锁定跨资产风格/明度基准并调 `ask_user` 让用户拍板，再按域分流或派发隔离 Worker 并行联调交付。",
    }

    lines: list[str] = [
        f"=== 【本轮智能工作流路由：{meta['icon']} {meta['label']}（{dom}{('/' + sub) if sub else ''}）】 ===",
        f"- 路由说明：{domain_info.get('reason') or meta['desc']}",
        f"- 工种边界铁律：{boundary_notes.get(dom, meta['desc'])}",
    ]
    if meta.get("preferredTools"):
        lines.append("- 本工作流优先工具链：" + " → ".join(f"`{t}`" for t in meta["preferredTools"]))
    sec = domain_info.get("secondaryDomains") or []
    if sec:
        sec_lbls = [f"{DOMAIN_BY_ID[d]['icon']}{DOMAIN_BY_ID[d]['shortLabel']}" for d in sec if d in DOMAIN_BY_ID]
        if sec_lbls:
            lines.append(f"- 伴随关联工种：{'、'.join(sec_lbls)}（主次分明，先守住主工种门禁再衔接）")

    playbook_files = list(meta.get("playbookFiles") or [])
    if _AUDIO_CAMERA_FEEL_RE.search(user_text or ""):
        playbook_files.append("audio_camera_feel_experience.md")

    seen_files: set[str] = set()
    for fname in playbook_files:
        if fname in seen_files:
            continue
        seen_files.add(fname)
        txt = _read_knowledge_file(fname)
        if txt:
            lines.append("")
            lines.append(txt)

    return "\n".join(lines)
