"""Legacy domain catalog and compatibility playbooks.

The catalog and lexical classifier remain available for old reports, explicit
user hints, and migration fixtures. The live Agent does not route a turn with
this module. It receives the host-approved capability contracts and decides its
own tools, decomposition, and sequence.

Historical domains include:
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
from .model_strength import (
    adapt_skill_markdown_for_strength,
    format_tool_calling_directive,
    resolve_model_strength_profile,
)

KNOWLEDGE_DIR = bundle_root() / "knowledge"
USER_KNOWLEDGE_OVERRIDE_DIR = APP_DATA_DIR / "knowledge"

WORKFLOW_DOMAIN_CATALOG: list[dict[str, Any]] = [
    {
        "id": "auto",
        "label": "模型自主选择",
        "shortLabel": "模型自主",
        "icon": "🧠",
        "desc": "模型根据用户目标、观察结果和工具契约自主组合能力与顺序",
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
    r"(角色模型|人物模型|敌人模型|怪物模型|生物模型|女角色|男角色|主角|英雄角色|角色设计|npc角色|赛博朋克角色|机甲少女|少女|少年|武士|法师|刺客|战士|野兽|巨龙|飞龙|史莱姆|魔像|石魔|树精|异形|触手|蜘蛛怪|骷髅兽|狼人|骑士|守夜人|巡卫|boss|头盔|面甲|面罩|兜帽|肩甲|护喉|护颈|胸甲|背甲|裙甲|臂铠|腿甲|战靴|披风|风衣|长袍|大衣|服饰|服装|衣褶|布料|盔甲|重甲|软装|人型|素体|人脸|面部|五官|头雕|头发|发型|发束|hair\s*cards|二次元角色|分部件|分件精雕|逐件精雕|单独精雕|母版锁定|cloth\s*sim|tasset|pauldron|cuirass|helmet|character\s*model|creature|monster)",
    re.IGNORECASE,
)
_CREATURE_MONSTER_RE = re.compile(
    r"(非人|四足|野兽|怪兽|怪物|巨兽|巨龙|飞龙|恶龙|龙类|史莱姆|魔像|石魔|树精|虫族|蜘蛛|蝎子|触手|多臂|翼魔|异形|生物体|灵兽|坐骑|狼|熊|虎|狮|蛇|creature|monster|beast|dragon|slime|golem|quadruped|spider)",
    re.IGNORECASE,
)
_HUMANOID_OUTFIT_RE = re.compile(
    r"(人形|人型|人物|主角|玩家|npc|女角色|男角色|骑士|守夜人|武士|法师|刺客|战士|少女|少年|头盔|面甲|兜帽|肩甲|护喉|胸甲|裙甲|臂铠|战靴|披风|风衣|长袍|大衣|服饰|服装|衣褶|盔甲|重甲|布料|素体|humanoid|knight|armor|outfit|helmet|cloak)",
    re.IGNORECASE,
)
_WEAPON_GEAR_RE = re.compile(
    r"(武器|大剑|长剑|巨剑|能量刀|能量剑|光剑|太刀|武士刀|长刀|战刀|长戟|长矛|战斧|盾牌|法杖|弓箭|手枪|步枪|狙击枪|双刀|匕首|镰刀|sword|katana|lightsaber|energy\s*blade|blaster|halberd|shield|staff|axe|weapon)",
    re.IGNORECASE,
)
_SCENE_PROP_RE = re.compile(
    r"(场景部件|建筑模型|建筑套件|建筑|模块化|塔楼|风车|神庙|教堂|钟楼|拱门|石桥|桥梁|房屋|(?:做|建|造|生成|来)(?:一?[个座栋套间])?房子|木屋|城墙|柱子|柱础|大门|路灯|灯笼|一盏灯|台灯|吊灯|壁灯|宝箱|木箱|酒桶|木桶|栅栏|长椅|水井|雕塑|雕像|祭坛|水晶|蘑菇|道具模型|武器模型|武器|大剑|长剑|能量刀|能量剑|光剑|太刀|武士刀|长刀|战刀|长戟|盾牌|法杖|弓箭|手枪|步枪|狙击枪|匕首|齿轮|机关模型|传送门|跳板|载具|汽车|越野车|卡车|马车|船只|帆船|飞船|战斗机|坦克|机甲|体素|voxel|low-?poly|可破坏|破碎|碎块|树木|果树|松树|柏树|柳树|灌木|树冠|草丛|藤蔓|花丛|石头|石块|岩石|山石|巨石|sculta|forma|trim\s*sheet|prop|foliage|modular\s*kit|vehicle|mech|destructible)",
    re.IGNORECASE,
)
_FOLIAGE_SUB_RE = re.compile(
    r"(树|松树|柏树|柳树|果树|灌木|树冠|树干|叶簇|草丛|藤蔓|花丛|石头|石块|岩石|巨石|山石|植被模型|foliage|tree|bush|rock|boulder)",
    re.IGNORECASE,
)
_MODEL_ACTION_RE = re.compile(
    r"(建模|模型|白模|贴图|材质|倒角|glb|fbx|obj|blend|blender|sculta|forma|uv|pbr|烘焙|重拓扑|雕刻|四视图|三视图|精雕|做旧|战损|面数|拓扑)",
    re.IGNORECASE,
)
_MAP_STRONG_RE = re.compile(
    r"(地图|建图|整张图|全图|地形|地貌|起伏|高低差|悬崖|台地|岸线|河道|瀑布|海湾|主岛|关卡|动线|场景布局|场景摆放|摆放|布景|铺设|撒树|撒草|草地|草坪|植被分布|森林|树林|林地|丛林|光影|氛围|天空|天空盒|雾效|天气|夜景|日照|色调|灯光|暖光|冷光|灯效|提灯光效|lighting|atmosphere|terrain|level\s*design|scene\s*layout|forest|jungle)",
    re.IGNORECASE,
)
_GAMEPLAY_RE = re.compile(
    r"(玩法|系统|机制|战斗|攻击|伤害|血量|生命上限|移速|移动速度|跳跃高度|跳高|跳跃力度|walkspeed|jumpheight|jumppower|maxhealth|技能|背包|库存|装备系统|商店|购买|经济|金币|货币|任务|剧情|对话|存档|datastore|排行榜|联机|同步|服务端|客户端|remote|remoteevent|remotefunction|script|localscript|modulescript|luau|重生|掉落|刷新|ai寻路|状态机|行为树|playtest)",
    re.IGNORECASE,
)
_UI_HUD_RE = re.compile(
    r"(\bui\b|\bhud\b|界面|弹窗|菜单|按钮|血条|经验条|技能栏|快捷栏|背包界面|商店界面|主菜单|结算界面|排行榜界面|排版|布局|适配|手机端|竖屏|横屏|平板|ipad|iphone|刘海|安全区|screengui|startergui|playergui|udim2|uiscale|resetonspawn|响应式|触控|图标|无障碍|本地化|多语言|手柄导航|手柄焦点|selectiongroup|preferredinput|formatbykey|autolocalize|scrollingframe|canvasgroup|billboardgui|maxvisiblegraphemes|wcag|xag)",
    re.IGNORECASE,
)
_ANIM_VFX_RE = re.compile(
    r"(骨骼|绑骨|蒙皮|权重|骨架|armature|skinnedmesh|motor6d|动作|动画|摆动|旋转动画|步态|走路|跑步|待机|idle|walk|run|挥砍|连招|重斩|格挡|受击|硬直|布娃娃|ragdoll|nla|keyframe|外八字|滑步|穿胸|穿模动画|特效|vfx|粒子|火星|火花|发射率|烟雾层|焰心|核心火焰|刀光|火焰|光效|打击感|顿帧|震屏|shader|着色器)",
    re.IGNORECASE,
)
_VFX_SUB_RE = re.compile(
    r"(特效|vfx|粒子|particle|火星|火花|发射率|烟雾层|焰心|核心火焰|刀光|trail|beam|火焰|雷电|烟雾|光效|残影|技能特效|爆发|打击感|顿帧|hitstop|震屏|shader|着色器)",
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
_NEGATED_CLAUSE_RE = re.compile(
    r"(?:不要做|不要|别做|别搞|别加|别用|别写|别调|别动|别|不用|无需|不需要|排除|除了|不做|不加|不改|别改)"
    r"(?:(?!(?:只做|只要|只改|只需|只需要|只调|只修|只看|只保留|但是|但要|但|而是|改为|改成|换成|改做|重点做|优先做|"
    r"[，。！？、；,;.\n]|\s+(?=[只但而改换把帮给做加调修建画写优让请要]))).)*"
)


def extract_negative_constraints(text: str) -> list[str]:
    """Extract explicit user prohibitions (including punctuation-free voice dictation)."""
    raw = text or ""
    out: list[str] = []
    seen: set[str] = set()
    for m in _NEGATED_CLAUSE_RE.finditer(raw):
        frag = m.group(0).strip()
        if len(frag) >= 2 and frag not in seen:
            seen.add(frag)
            out.append(frag)
    return out


def _strip_negated_clauses(text: str) -> str:
    """Remove explicit negated clauses (e.g. '不要特效只要灯光') while preserving terms like 非人/非PBR/非写实."""
    return _NEGATED_CLAUSE_RE.sub(" ", text or "")
_BIG_SYSTEM_RE = re.compile(
    r"(整套|完整|从零|新建|打造|架构|大系统|战斗系统|背包系统|经济系统|商店系统|任务系统|存档系统|主菜单|完整hud|整套ui)",
    re.IGNORECASE,
)

# 12 deep full-workflow Modeling & Material sub-topic Skills (under knowledge/modeling/)
MODELING_SUBTOPIC_SKILLS: list[dict[str, Any]] = [
    {
        "id": "trees_foliage",
        "label": "树与自然植被",
        "file": "modeling/trees_foliage.md",
        "domains": ("scene_prop_foliage",),
        "pattern": re.compile(
            r"(树|乔木|松树|橡树|柏树|柳树|樱花|果树|枯树|古树|灌木|草丛|花草|花丛|藤蔓|蕨类|苔藓|树篱|树冠|树干|叶簇|叶片|植被|foliage|tree|bush|leaf|leaves|canopy|vine|grass)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "rocks_terrain_props",
        "label": "山石、悬崖与地形地貌件",
        "file": "modeling/rocks_terrain_props.md",
        "domains": ("scene_prop_foliage",),
        "pattern": re.compile(
            r"(山石|岩石|巨石|石头|石块|悬崖|峭壁|礁石|岩板|洞穴石|石柱|碎石|地貌件|rock|cliff|boulder|stone|rubble|crag)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "modular_architecture",
        "label": "模块化建筑与室内外硬表面",
        "file": "modeling/modular_architecture.md",
        "domains": ("scene_prop_foliage",),
        "pattern": re.compile(
            r"(建筑|模块化|建筑套件|墙体|墙壁|地板|屋顶|屋檐|门窗|立柱|柱子|柱础|楼梯|护栏|廊桥|石桥|桥梁|城墙|塔楼|风车|神庙|教堂|钟楼|拱门|房屋|木屋|室内隔断|硬表面套件|trim\s*sheet|modular|architecture|building|wall|bridge|tower|pillar|archway|roof)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "scene_props_mechanisms",
        "label": "日常场景道具与可交互机关",
        "file": "modeling/scene_props_mechanisms.md",
        "domains": ("scene_prop_foliage",),
        "pattern": re.compile(
            r"(道具|家具|桌椅|桌子|椅子|路灯|灯笼|火把|宝箱|木箱|货箱|木桶|酒桶|货架|摊位|告示牌|控制台|仪表盘|拉杆|开关|压力板|闸门|陷阱|齿轮|机关|水井|雕塑|雕像|祭坛|长椅|栅栏|prop|chest|barrel|lamp|lantern|lever|mechanism|furniture|console|crate)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "weapons_gear",
        "label": "武器与装备",
        "file": "modeling/weapons_gear.md",
        "domains": ("scene_prop_foliage", "character_outfit"),
        "pattern": re.compile(
            r"(武器|大剑|长剑|巨剑|单手剑|双手剑|能量刀|能量剑|光剑|太刀|武士刀|长刀|战刀|长戟|长矛|战斧|盾牌|法杖|弓箭|弓弩|手枪|步枪|狙击枪|冲锋枪|霰弹枪|枪械|射线枪|双刀|匕首|镰刀|箭袋|提灯(?!.{0,4}(?:光效|灯光|暖光|冷光|亮度|光源|点光源|效果))|sword|katana|lightsaber|energy\s*blade|blaster|halberd|shield|staff|axe|gun|rifle|pistol|weapon|dagger|bow|spear)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "humanoid_characters_outfits",
        "label": "人形角色与分层服饰",
        "file": "modeling/humanoid_characters_outfits.md",
        "domains": ("character_outfit",),
        "pattern": re.compile(
            r"(人形|人型|角色|人物|主角|玩家|npc|骑士|守夜人|巡卫|武士|法师|刺客|战士|头盔|面甲|面罩|兜帽|肩甲|护喉|护颈|胸甲|背甲|裙甲|臂铠|腿甲|战靴|披风|风衣|长袍|大衣|服饰|服装|衣褶|布料|盔甲|重甲|软装|素体|humanoid|character|knight|armor|outfit|helmet|cloak|cloth\s*sim|pauldron|cuirass)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "creatures_monsters",
        "label": "非人生物与怪物",
        "file": "modeling/creatures_monsters.md",
        "domains": ("character_outfit",),
        "pattern": re.compile(
            r"(非人|四足|野兽|怪兽|怪物|巨兽|巨龙|飞龙|恶龙|龙类|史莱姆|魔像|石魔|树精|虫族|蜘蛛|蝎子|触手|多臂|翼魔|异形|生物体|灵兽|坐骑|狼|熊|虎|狮|蛇|creature|monster|beast|dragon|slime|golem|quadruped|spider)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "water_stylized_materials_pbr",
        "label": "水体、风格化材质与 PBR 烘焙",
        "file": "modeling/water_stylized_materials_pbr.md",
        "domains": ("scene_prop_foliage", "character_outfit", "map_level"),
        "pattern": re.compile(
            r"(水体|水面|河流|河道|湖泊|海洋|瀑布|水池|水材质|风格化材质|pbr|烘焙|法线贴图|粗糙度|金属度|通道打包|orm|曲率|curvature|ao贴图|贴图锐化|diamond\s*sharpen|alpha:premul|oklab|oklch|water|bake|baking|stylized\s*material|normal\s*map|roughness|channel\s*pack)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "vehicles_mechs",
        "label": "载具与大型机械/机甲",
        "file": "modeling/vehicles_mechs.md",
        "domains": ("scene_prop_foliage",),
        "pattern": re.compile(
            r"(载具|汽车|轿车|越野车|卡车|马车|火车|船只|帆船|战舰|飞船|战斗机|飞机|坦克|装甲车|机甲|工程机械|车轮|底盘|驾驶舱|炮塔|vehicle|car|truck|ship|spaceship|tank|mech|cockpit|wheel)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "faces_hair_eyes",
        "label": "人脸、毛发与头部专精",
        "file": "modeling/faces_hair_eyes.md",
        "domains": ("character_outfit",),
        "pattern": re.compile(
            r"(人脸|脸部|面部|五官|头雕|表情拓扑|眼球|虹膜|角膜|眼睑|头发|发型|发束|刘海|毛发|插片发|hair\s*cards|facial\s*loop|face\s*sculpt|eyeball|stylized\s*head|anime\s*head)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "stylized_lowpoly_npr_voxel",
        "label": "非 PBR 艺术风格专线（Low-Poly/三渲二/体素）",
        "file": "modeling/stylized_lowpoly_npr_voxel.md",
        "domains": ("scene_prop_foliage", "character_outfit"),
        "pattern": re.compile(
            r"(low-?poly|低模色板|调色板\s*uv|色板流|三渲二|二次元|卡通渲染|赛璐璐|描边壳|npr|cel-?shad|toon\s*shad|inverted\s*hull|体素|像素方块|voxel|magicavoxel|greedy\s*mesh|手绘风|hand-?painted)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "destructibles_damage_states",
        "label": "可破坏资产与破碎断面",
        "file": "modeling/destructibles_damage_states.md",
        "domains": ("scene_prop_foliage",),
        "pattern": re.compile(
            r"(可破坏|破坏态|损毁态|战损态|砸碎|炸碎|破碎|碎块|碎片|断裂|断面|cell\s*fracture|destructible|fracture|shatter|debris|damage\s*state)",
            re.IGNORECASE,
        ),
    },
]

MODELING_SUBTOPIC_BY_ID: dict[str, dict[str, Any]] = {s["id"]: s for s in MODELING_SUBTOPIC_SKILLS}


def list_modeling_subtopic_skills() -> list[dict[str, Any]]:
    """Return metadata for the 12 deep modeling & material sub-topic Skills."""
    out: list[dict[str, Any]] = []
    for s in MODELING_SUBTOPIC_SKILLS:
        p = KNOWLEDGE_DIR / s["file"]
        out.append(
            {
                "id": s["id"],
                "label": s["label"],
                "file": s["file"],
                "exists": p.is_file(),
                "sizeBytes": p.stat().st_size if p.is_file() else 0,
            }
        )
    return out


def resolve_modeling_subtopics(
    domain: str,
    sub_track: str,
    user_text: str,
    *,
    max_skills: int = 2,
) -> list[dict[str, Any]]:
    """Select the 1-2 most relevant modeling sub-topic Skills for the current turn."""
    txt = user_text or ""
    if domain not in ("character_outfit", "scene_prop_foliage", "map_level"):
        return []

    if domain == "map_level":
        water_skill = MODELING_SUBTOPIC_BY_ID["water_stylized_materials_pbr"]
        if water_skill["pattern"].search(txt):
            return [water_skill]
        return []

    scored: list[tuple[int, int, dict[str, Any]]] = []
    for skill in MODELING_SUBTOPIC_SKILLS:
        hits = len(skill["pattern"].findall(txt))
        if hits > 0:
            affinity = 1 if domain in skill["domains"] else 0
            scored.append((hits, affinity, skill))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    chosen = [item[2] for item in scored[:max_skills]]
    if chosen:
        return chosen

    if domain == "character_outfit":
        default_id = "creatures_monsters" if sub_track == "creature_monster" else "humanoid_characters_outfits"
        return [MODELING_SUBTOPIC_BY_ID[default_id]]
    default_id = "trees_foliage" if sub_track == "foliage_organic" else "scene_props_mechanisms"
    return [MODELING_SUBTOPIC_BY_ID[default_id]]


# 8 deep full-workflow Map & Level Design sub-topic Skills (under knowledge/level_design/)
LEVEL_DESIGN_SUBTOPIC_SKILLS: list[dict[str, Any]] = [
    {
        "id": "blockout_metrics_scale",
        "label": "白盒尺标、网格与人类尺度",
        "file": "level_design/blockout_metrics_scale.md",
        "domains": ("map_level",),
        "pattern": re.compile(
            r"(白盒|灰盒|白模关卡|尺标|尺度|比例尺|门宽|走廊宽|层高|台阶高|步高|网格对齐|跳跃距离|metric|metrics|blockout|greybox|graybox|whitebox|grid\s*snap|human\s*scale)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "spatial_flow_guiding_pacing",
        "label": "动线引导、视线构图与节奏控制",
        "file": "level_design/spatial_flow_guiding_pacing.md",
        "domains": ("map_level",),
        "pattern": re.compile(
            r"(动线|路线|引导|视线|地标|远景|中景|近景|起承转合|节奏|疏密|松紧|迷路|寻路引导|引导线|门框构图|构图|wayfinding|sightline|leading\s*line|weenie|pacing|kishotenketsu|flow|landmark|framing)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "terrain_biomes_environment_storytelling",
        "label": "地形地貌、生态群落与环境叙事",
        "file": "level_design/terrain_biomes_environment_storytelling.md",
        "domains": ("map_level",),
        "pattern": re.compile(
            r"(地形|地貌|高低差|悬崖|台地|岸线|河谷|峡谷|生态群落|生态簇|群落|植被分布|撒树|撒草|过渡带|环境叙事|废墟故事|战后痕迹|生活痕迹|自动材质|坡度混合|biome|terrain|elevation|environment\s*storytelling|environmental\s*storytelling|auto\s*material|ecotone|foliage\s*cluster)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "open_world_hubs_towns",
        "label": "开放世界、主城枢纽与大世界布局",
        "file": "level_design/open_world_hubs_towns.md",
        "domains": ("map_level",),
        "pattern": re.compile(
            r"(开放世界|大世界|主城|城镇|村庄|集市|广场|枢纽|据点|兴趣点|三角法则|40秒|探索密度|区域划分|街区|中心城|安全区|open\s*world|hub|town|city|village|poi|point\s*of\s*interest|triangle\s*rule|district)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "combat_arenas_stealth_encounters",
        "label": "战斗竞技场、掩体与潜行遭遇战",
        "file": "level_design/combat_arenas_stealth_encounters.md",
        "domains": ("map_level",),
        "pattern": re.compile(
            r"(竞技场|战斗区|战斗场地|交战区|遭遇战|掩体|半身掩体|全身掩体|绕后|侧翼|高打低|狙击点|潜行|隐蔽|阴影|视野盲区|巡逻路线|警戒|刷怪点|boss房|boss战场地|arena|cover|flank|stealth|encounter|combat\s*space|chokepoint|sight\s*cone)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "dungeons_interiors_verticality",
        "label": "地牢室内、捷径回环与垂直分层",
        "file": "level_design/dungeons_interiors_verticality.md",
        "domains": ("map_level",),
        "pattern": re.compile(
            r"(地牢|地下城|迷宫|室内|室内关卡|房间|走廊|锁钥|钥匙门|单向门|捷径|回环|篝火|垂直|立体|多层|楼层|夹层|天桥|梯子|电梯|第三人称室内相机|防卡镜头|dungeon|interior|shortcut|loop|lock\s*and\s*key|verticality|multi-?level|floor|metroidvania|souls-?like)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "platforming_obby_puzzles",
        "label": "平台跳跃、Obby 跑酷与空间解谜",
        "file": "level_design/platforming_obby_puzzles.md",
        "domains": ("map_level",),
        "pattern": re.compile(
            r"(跑酷|跳跃关卡|平台跳跃|跳台|踏板|移动平台|机关谜题|空间解谜|谜题|解谜|依赖图|检查点|存档点|容错|土狼时间|跳跃缓冲|obby|platformer|platforming|parkour|puzzle|checkpoint|coyote\s*time|jump\s*buffer|jump\s*arc)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "pvp_multiplayer_wave_arenas",
        "label": "多人 PvP 对战、非对称目标与波次防线地图",
        "file": "level_design/pvp_multiplayer_wave_arenas.md",
        "domains": ("map_level",),
        "pattern": re.compile(
            r"(pvp|多人对战|对战地图|竞技地图|三线图|三线地图|对称地图|非对称|攻防图|推车图|占点图|爆破图|夺旗|撤离图|卡口|出生点|防堵门|重生点|波次防守|波次防线|尸潮|丧尸生存|防守图|塔防地图|风筝回环|three-?lane|symmetr|asymmetr|payload|koth|king\s*of\s*the\s*hill|domination|ctf|spawn\s*camp|spawnlocation|wave\s*defense|horde\s*mode|tower\s*defense|kiting\s*loop|extraction\s*map)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "level_optimization_streaming_collision",
        "label": "关卡性能优化、流式加载、碰撞与寻路",
        "file": "level_design/level_optimization_streaming_collision.md",
        "domains": ("map_level", "debug_qa_opt"),
        "pattern": re.compile(
            r"(流式加载|流式|streaming|streamingenabled|occlusion|遮挡剔除|hlod|lod|draw\s*call|合批|碰撞体|碰撞盒|canquery|cantouch|cancollide|空气墙|穿墙|卡死|寻路网格|navmesh|pathfinding|pathfindingmodifier|场景优化|地图优化|地图掉帧|关卡优化|world\s*partition|collision\s*fidelity)",
            re.IGNORECASE,
        ),
    },
]

LEVEL_DESIGN_SUBTOPIC_BY_ID: dict[str, dict[str, Any]] = {s["id"]: s for s in LEVEL_DESIGN_SUBTOPIC_SKILLS}


def list_level_design_subtopic_skills() -> list[dict[str, Any]]:
    """Return metadata for the 9 deep map & level design sub-topic Skills."""
    out: list[dict[str, Any]] = []
    for s in LEVEL_DESIGN_SUBTOPIC_SKILLS:
        p = KNOWLEDGE_DIR / s["file"]
        out.append(
            {
                "id": s["id"],
                "label": s["label"],
                "file": s["file"],
                "exists": p.is_file(),
                "sizeBytes": p.stat().st_size if p.is_file() else 0,
            }
        )
    return out


def resolve_level_design_subtopics(
    domain: str,
    user_text: str,
    *,
    max_skills: int = 2,
) -> list[dict[str, Any]]:
    """Select the 1-2 most relevant map & level design sub-topic Skills for the current turn."""
    txt = user_text or ""
    if domain not in ("map_level", "debug_qa_opt"):
        return []

    if domain == "debug_qa_opt":
        opt_skill = LEVEL_DESIGN_SUBTOPIC_BY_ID["level_optimization_streaming_collision"]
        if opt_skill["pattern"].search(txt):
            return [opt_skill]
        return []

    scored: list[tuple[int, int, dict[str, Any]]] = []
    for skill in LEVEL_DESIGN_SUBTOPIC_SKILLS:
        hits = len(skill["pattern"].findall(txt))
        if hits > 0:
            affinity = 1 if domain in skill["domains"] else 0
            scored.append((hits, affinity, skill))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    chosen = [item[2] for item in scored[:max_skills]]
    if chosen:
        return chosen

    return [LEVEL_DESIGN_SUBTOPIC_BY_ID["blockout_metrics_scale"]]


# 6 deep full-workflow Lighting, Color, Weather & Atmosphere sub-topic Skills (under knowledge/lighting_atmosphere/)
LIGHTING_ATMOSPHERE_SUBTOPIC_SKILLS: list[dict[str, Any]] = [
    {
        "id": "outdoor_daylight_sky_atmosphere",
        "label": "户外自然光、天空盒、大气散射与昼夜循环",
        "file": "lighting_atmosphere/outdoor_daylight_sky_atmosphere.md",
        "domains": ("map_level",),
        "pattern": re.compile(
            r"(户外光|自然光|日光|太阳光|阳光|月光|昼夜|日出|日落|黄昏|黄金时刻|蓝调时刻|正午|夜景|天空|天空盒|云层|大气散射|空气透视|clocktime|skybox|daylight|day-?night|golden\s*hour|sky\s*atmosphere|rayleigh|mie|outdoorambient|daynightconfig)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "interior_architectural_lighting",
        "label": "室内空间、地下城与建筑布光",
        "file": "lighting_atmosphere/interior_architectural_lighting.md",
        "domains": ("map_level",),
        "pattern": re.compile(
            r"(室内光|室内布光|建筑布光|地牢布光|地下城打光|洞穴打光|漏光|防漏光|体素漏光|实用光源|火把光|壁灯|吊灯|点光源|聚光灯|面光源|反弹光|全局光照|暗部补光|pointlight|spotlight|surfacelight|light\s*leak|motivated\s*lighting|practical\s*light|lumen\s*gi|shadow\s*bias)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "color_grading_post_processing_tonemapping",
        "label": "色彩管理、调色、后处理与 Tone Mapping",
        "file": "lighting_atmosphere/color_grading_post_processing_tonemapping.md",
        "domains": ("map_level",),
        "pattern": re.compile(
            r"(调色|色彩管理|后处理|曝光|自动曝光|色调映射|泛光|辉光|景深|暗角|色差|滤镜|色温|白平衡|色偏|lut|aces|agx|tonemap|tone\s*map|color\s*grading|post-?process|exposure|ev100|bloom|colorcorrection|depthoffield|exposurecompensation)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "weather_fog_volumetrics_mood",
        "label": "天气系统、雾效、体积光与情绪氛围",
        "file": "lighting_atmosphere/weather_fog_volumetrics_mood.md",
        "domains": ("map_level",),
        "pattern": re.compile(
            r"(天气|下雨|雨天|暴雨|下雪|暴雪|沙尘暴|阴天|雾效|高度雾|体积雾|体积光|丁达尔|光柱|耶稣光|湿润|水洼|反光湿地|水下光影|水下雾|焦散|氛围|fog|volumetric|god\s*ray|light\s*shaft|sunrays|weather|wetness|caustics|underwater\s*lighting|atmosphere\.?haze)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "stylized_anime_lighting_cel_rim",
        "label": "风格化、二次元与非写实 NPR 光影氛围",
        "file": "lighting_atmosphere/stylized_anime_lighting_cel_rim.md",
        "domains": ("map_level", "character_outfit", "scene_prop_foliage"),
        "pattern": re.compile(
            r"(二次元光影|风格化光影|赛璐璐光影|卡通光影|吉卜力光影|三渲二光影|非写实光影|轮廓光|边缘光|染色阴影|面部阴影|自定义法线|球形法线|cel\s*shad|npr\s*lighting|anime\s*lighting|stylized\s*lighting|rim\s*light|face\s*sdf|shadow\s*ramp|ghibli\s*lighting)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "lighting_performance_shadows_optimization",
        "label": "光影性能预算、阴影剔除与多端降级",
        "file": "lighting_atmosphere/lighting_performance_shadows_optimization.md",
        "domains": ("map_level", "debug_qa_opt"),
        "pattern": re.compile(
            r"(光影性能|光影优化|阴影优化|阴影剔除|级联阴影|虚拟阴影|光源重叠|移动端光影|低画质降级|阴影掉帧|castshadow|shadow\s*cascade|csm|vsm|virtual\s*shadow|lumen\s*performance|lightingstyle|prioritizelightingquality|shadow\s*atlas|light\s*limit|stationary\s*light\s*overlap)",
            re.IGNORECASE,
        ),
    },
]

LIGHTING_ATMOSPHERE_SUBTOPIC_BY_ID: dict[str, dict[str, Any]] = {
    s["id"]: s for s in LIGHTING_ATMOSPHERE_SUBTOPIC_SKILLS
}


def list_lighting_atmosphere_subtopic_skills() -> list[dict[str, Any]]:
    """Return metadata for the 6 deep lighting, color, weather & atmosphere sub-topic Skills."""
    out: list[dict[str, Any]] = []
    for s in LIGHTING_ATMOSPHERE_SUBTOPIC_SKILLS:
        p = KNOWLEDGE_DIR / s["file"]
        out.append(
            {
                "id": s["id"],
                "label": s["label"],
                "file": s["file"],
                "exists": p.is_file(),
                "sizeBytes": p.stat().st_size if p.is_file() else 0,
            }
        )
    return out


def resolve_lighting_atmosphere_subtopics(
    domain: str,
    user_text: str,
    *,
    max_skills: int = 2,
) -> list[dict[str, Any]]:
    """Select up to 2 most relevant lighting/color/weather/atmosphere sub-topic Skills when triggered."""
    txt = user_text or ""
    if domain not in ("map_level", "debug_qa_opt", "character_outfit", "scene_prop_foliage"):
        return []

    if domain == "debug_qa_opt":
        opt_skill = LIGHTING_ATMOSPHERE_SUBTOPIC_BY_ID["lighting_performance_shadows_optimization"]
        if opt_skill["pattern"].search(txt):
            return [opt_skill]
        return []

    if domain in ("character_outfit", "scene_prop_foliage"):
        npr_skill = LIGHTING_ATMOSPHERE_SUBTOPIC_BY_ID["stylized_anime_lighting_cel_rim"]
        if npr_skill["pattern"].search(txt):
            return [npr_skill]
        return []

    scored: list[tuple[int, int, dict[str, Any]]] = []
    for skill in LIGHTING_ATMOSPHERE_SUBTOPIC_SKILLS:
        hits = len(skill["pattern"].findall(txt))
        if hits > 0:
            affinity = 1 if domain in skill["domains"] else 0
            scored.append((hits, affinity, skill))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in scored[:max_skills]]


# 6 deep full-workflow Gameplay, 3C Feel, Combat, AI, Economy, Networking & Persistence sub-topic Skills (under knowledge/gameplay/)
GAMEPLAY_SUBTOPIC_SKILLS: list[dict[str, Any]] = [
    {
        "id": "character_movement_camera_3c_feel",
        "label": "3C 操控手感、角色移动、跳跃与相机控制",
        "file": "gameplay/character_movement_camera_3c_feel.md",
        "domains": ("gameplay_system",),
        "pattern": re.compile(
            r"(3c|操控手感|移动手感|跳跃手感|移速|移动速度|跳跃高度|跳高|跳跃力度|walkspeed|jumpheight|jumppower|土狼时间|输入缓冲|边角纠正|下落重力|可变跳高|二段跳|墙跳|冲刺手感|弹簧臂|相机防穿墙|锁敌镜头|前进预瞄|摇杆死区|controllermanager|coyote\s*time|jump\s*buffer|corner\s*correction|bindtorenderstep|contextactionservice|inputcontext|inputaction|spring\s*arm|lock-?on\s*camera|camera\s*feel)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "combat_state_machines_hitboxes_juice",
        "label": "战斗状态机、判定盒、连招窗口与打击反馈",
        "file": "gameplay/combat_state_machines_hitboxes_juice.md",
        "domains": ("gameplay_system", "animation_vfx"),
        "pattern": re.compile(
            r"(战斗系统|战斗状态机|前摇|活跃帧|后摇|取消窗口|连招|连击|伤害递减|无敌帧|闪避帧|弹反|格挡|韧性|硬直|判定盒|受击盒|扫掠判定|防穿透|单次去重|打击感|顿帧|震屏|击退|闪白|hitbox|hurtbox|i-?frames?|parry|hitstop|hitlag|trauma|screen\s*shake|blockcast|spherecast|shapecast|startup|recovery|poise|stagger)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "enemy_ai_fsm_behavior_pathfinding",
        "label": "敌人 AI 状态机、行为树、感知与寻路协同",
        "file": "gameplay/enemy_ai_fsm_behavior_pathfinding.md",
        "domains": ("gameplay_system", "debug_qa_opt"),
        "pattern": re.compile(
            r"(敌人ai|怪物ai|npc\s*ai|ai寻路|状态机|分层状态机|行为树|效用ai|黑板|攻击令牌|围攻|交战槽位|仇恨|警戒半径|脱战|回位|前摇预警|寻路服务|巡逻|boss\s*ai|fsm|hfsm|behavior\s*tree|utility\s*ai|blackboard|attack\s*token|telegraph|leash|aggro|pathfindingservice|pathfindingmodifier|pathfindinglink|computeasync)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "economy_progression_loot_configs",
        "label": "经济数值、掉落成长曲线、任务与可热调配置表",
        "file": "gameplay/economy_progression_loot_configs.md",
        "domains": ("gameplay_system",),
        "pattern": re.compile(
            r"(经济系统|货币|金币|商店|商城|购买|交易税|产消|通胀|回收|经验曲线|升级曲线|成长曲线|掉落表|加权掉落|概率|保底|伪随机|任务系统|任务依赖|配置表|热调|configservice|livetuning|深冻结|faucet|sink|xp\s*curve|loot\s*table|pity|prd|quest\s*dag|table\.freeze)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "multiplayer_server_authority_anticheat",
        "label": "多人联机同步、服务端权威与防外挂校验",
        "file": "gameplay/multiplayer_server_authority_anticheat.md",
        "domains": ("gameplay_system", "debug_qa_opt"),
        "pattern": re.compile(
            r"(多人联机|联机同步|服务端权威|客户端预测|回滚|对账|实体插值|延迟补偿|防外挂|安全校验|恶意包|频控|限流|参数校验|网络归属权|remoteevent|remotefunction|unreliableremoteevent|invokeclient|setnetworkowner|network\s*ownership|server\s*authority|anti-?cheat|reconciliation|interpolation|lag\s*compensation|math\.isfinite|utf8\.len)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "persistence_datastore_session_locking",
        "label": "存档系统、DataStore 会话锁、事务与热更新容错",
        "file": "gameplay/persistence_datastore_session_locking.md",
        "domains": ("gameplay_system", "debug_qa_opt"),
        "pattern": re.compile(
            r"(存档|读档|持久化|会话锁|防复制|刷物品|版本迁移|优雅关服|指数退避|datastore|datastoreservice|updateasync|setasync|bindtoclose|profileservice|profilestore|memorystoreservice|session\s*lock|schema\s*version|reconcile|usecache)",
            re.IGNORECASE,
        ),
    },
]

GAMEPLAY_SUBTOPIC_BY_ID: dict[str, dict[str, Any]] = {s["id"]: s for s in GAMEPLAY_SUBTOPIC_SKILLS}


def list_gameplay_subtopic_skills() -> list[dict[str, Any]]:
    """Return metadata for the 6 deep gameplay sub-topic Skills."""
    out: list[dict[str, Any]] = []
    for s in GAMEPLAY_SUBTOPIC_SKILLS:
        p = KNOWLEDGE_DIR / s["file"]
        out.append(
            {
                "id": s["id"],
                "label": s["label"],
                "file": s["file"],
                "exists": p.is_file(),
                "sizeBytes": p.stat().st_size if p.is_file() else 0,
            }
        )
    return out


def resolve_gameplay_subtopics(
    domain: str,
    user_text: str,
    *,
    max_skills: int = 2,
) -> list[dict[str, Any]]:
    """Select up to 2 most relevant gameplay sub-topic Skills when triggered."""
    txt = user_text or ""
    if domain not in ("gameplay_system", "animation_vfx", "debug_qa_opt"):
        return []

    if domain == "animation_vfx":
        combat_skill = GAMEPLAY_SUBTOPIC_BY_ID["combat_state_machines_hitboxes_juice"]
        if combat_skill["pattern"].search(txt):
            return [combat_skill]
        return []

    scored: list[tuple[int, int, dict[str, Any]]] = []
    for skill in GAMEPLAY_SUBTOPIC_SKILLS:
        if domain == "debug_qa_opt" and domain not in skill["domains"]:
            continue
        hits = len(skill["pattern"].findall(txt))
        if hits > 0:
            affinity = 1 if domain in skill["domains"] else 0
            scored.append((hits, affinity, skill))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    chosen = [item[2] for item in scored[:max_skills]]
    if chosen:
        return chosen

    return []


# 6 deep full-workflow Rigging, Character Animation & Particle VFX sub-topic Skills (under knowledge/animation_vfx/)
ANIMATION_VFX_SUBTOPIC_SKILLS: list[dict[str, Any]] = [
    {
        "id": "rigging_skinning_weights_motor6d",
        "label": "骨骼绑定、蒙皮权重、SkinnedMesh 与 Motor6D/非人骨架",
        "file": "animation_vfx/rigging_skinning_weights_motor6d.md",
        "domains": ("animation_vfx", "character_outfit"),
        "pattern": re.compile(
            r"(骨骼|绑骨|骨架|蒙皮|权重|非人骨架|机械骨架|刚体权重|平滑权重|4骨骼|叶骨|armature|skinnedmesh|motor6d|animationconstraint|avatarjointupgrade|bone\.transform|transformedworldcframe|limit\s*total|auto\s*normalize|bind\s*pose|leaf\s*bones|rigging|skinning|r15\+)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "locomotion_combat_animation_blending",
        "label": "步态循环、动作状态混合、AnimationPriority 与事件标记",
        "file": "animation_vfx/locomotion_combat_animation_blending.md",
        "domains": ("animation_vfx",),
        "pattern": re.compile(
            r"(步态|走路循环|跑步循环|滑步|动作混合|状态混合|上半身混合|动画层级|优先级|事件标记|关键帧标记|脚部ik|逆向动力学|locomotion|foot\s*slid|animationpriority|animationtrack|animator|getmarkerreachedsignal|keyframemarker|ikcontrol|adjustweight|adjustspeed|fadetime|action4|action3|action2|blend\s*mask)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "physics_ragdoll_secondary_motion",
        "label": "布娃娃 Ragdoll、物理惯性、布料头发次级运动与关节限位",
        "file": "animation_vfx/physics_ragdoll_secondary_motion.md",
        "domains": ("animation_vfx",),
        "pattern": re.compile(
            r"(布娃娃|击飞倒地|关节限位|锥角|扭转限位|物理惯性|次级运动|弹簧骨|披风飘动|头发物理|尾巴物理|布料模拟|自碰撞抖动|ragdoll|ballsocketconstraint|nocollisionconstraint|rigidconstraint|requiresneck|platformstand|humanoidstatetype\.physics|upperangle|twistlimits|spring\s*bone|jiggle\s*bone|secondary\s*motion|half-?life)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "vfx_particles_flipbooks_trails_beams",
        "label": "技能特效三层结构、ParticleEmitter、刀光 Trail/Beam 与序列帧 Flipbook",
        "file": "animation_vfx/vfx_particles_flipbooks_trails_beams.md",
        "domains": ("animation_vfx",),
        "pattern": re.compile(
            r"(技能特效|三层结构|粒子特效|粒子发射器|火星|火花|发射率|烟雾层|焰心|核心火焰|序列帧|刀光|剑气|拖尾|光束|射线特效|快入慢出|particleemitter|flipbook|grid2x2|grid4x4|grid8x8|flipbooklayout|flipbookmode|lightemission|lightinfluence|trail|beam|curvesize|texturemode|emit\()",
            re.IGNORECASE,
        ),
    },
    {
        "id": "stylized_shader_vfx_materials_decals",
        "label": "风格化特效材质、溶解/能量盾、水波地面印记与高亮反馈",
        "file": "animation_vfx/stylized_shader_vfx_materials_decals.md",
        "domains": ("animation_vfx",),
        "pattern": re.compile(
            r"(风格化特效|特效材质|溶解|能量盾|护盾|水波纹|地面印记|焦痕|裂纹|受击闪白|高亮反馈|轮廓高亮|uv滚屏|纹理滚动|自发光遮罩|highlight|adornee|depthmode|surfaceappearance|emissivemask|emissivestrength|decal|offsetstudsu|bloomeffect|dissolve|fresnel|hit-?flash)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "vfx_animation_performance_pooling",
        "label": "动画与特效性能预算、粒子过绘剔除、对象池与跨端降级",
        "file": "animation_vfx/vfx_animation_performance_pooling.md",
        "domains": ("animation_vfx", "debug_qa_opt"),
        "pattern": re.compile(
            r"(粒子过绘|透明过绘|填充率|特效性能|动画性能|对象池|视距剔除|特效掉帧|跨端降级|256轨|轨道泄漏|overdraw|fill-?rate|partcache|object\s*pool|cframe\s*park|debris:additem|timescale|savedqualitylevel|fastcluster|stepanimation|gettrackbyanimationid|256\s*tracks|vfx\s*budget)",
            re.IGNORECASE,
        ),
    },
]

ANIMATION_VFX_SUBTOPIC_BY_ID: dict[str, dict[str, Any]] = {s["id"]: s for s in ANIMATION_VFX_SUBTOPIC_SKILLS}


def list_animation_vfx_subtopic_skills() -> list[dict[str, Any]]:
    """Return metadata for the 6 deep rigging, animation & VFX sub-topic Skills."""
    out: list[dict[str, Any]] = []
    for s in ANIMATION_VFX_SUBTOPIC_SKILLS:
        p = KNOWLEDGE_DIR / s["file"]
        out.append(
            {
                "id": s["id"],
                "label": s["label"],
                "file": s["file"],
                "exists": p.is_file(),
                "sizeBytes": p.stat().st_size if p.is_file() else 0,
            }
        )
    return out


def resolve_animation_vfx_subtopics(
    domain: str,
    sub_track: str,
    user_text: str,
    *,
    max_skills: int = 2,
) -> list[dict[str, Any]]:
    """Select up to 2 most relevant animation & VFX sub-topic Skills when triggered."""
    txt = user_text or ""
    if domain not in ("animation_vfx", "character_outfit", "debug_qa_opt"):
        return []

    if domain == "character_outfit":
        rig_skill = ANIMATION_VFX_SUBTOPIC_BY_ID["rigging_skinning_weights_motor6d"]
        if rig_skill["pattern"].search(txt):
            return [rig_skill]
        return []

    if domain == "debug_qa_opt":
        perf_skill = ANIMATION_VFX_SUBTOPIC_BY_ID["vfx_animation_performance_pooling"]
        if perf_skill["pattern"].search(txt):
            return [perf_skill]
        return []

    scored: list[tuple[int, int, dict[str, Any]]] = []
    for skill in ANIMATION_VFX_SUBTOPIC_SKILLS:
        hits = len(skill["pattern"].findall(txt))
        if hits > 0:
            affinity = 1 if domain in skill["domains"] else 0
            scored.append((hits, affinity, skill))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    chosen = [item[2] for item in scored[:max_skills]]
    if chosen:
        return chosen

    default_id = (
        "vfx_particles_flipbooks_trails_beams"
        if sub_track == "vfx_juice"
        else "locomotion_combat_animation_blending"
    )
    return [ANIMATION_VFX_SUBTOPIC_BY_ID[default_id]]


# 6 deep full-workflow Game UI/UX, Multi-Screen & Juice sub-topic Skills (under knowledge/ui_hud/)
UI_HUD_SUBTOPIC_SKILLS: list[dict[str, Any]] = [
    {
        "id": "hud_information_architecture_clarity",
        "label": "战斗 HUD 信息架构、首屏可读性与视觉动线",
        "file": "ui_hud/hud_information_architecture_clarity.md",
        "domains": ("ui_hud",),
        "pattern": re.compile(
            r"(战斗\s*hud|hud\s*架构|信息架构|首屏可读|视觉动线|叙事ui|空间血条|头顶血条|准星|受击方向|低血晕影|状态栏|screengui|displayorder|resetonspawn|zindexbehavior|billboardgui|setcoreguienabled|coreguitype|diegetic|non-?diegetic|meta\s*ui)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "responsive_multiscreen_safearea_layout",
        "label": "四端响应式布局、刘海安全区与多分辨率适配",
        "file": "ui_hud/responsive_multiscreen_safearea_layout.md",
        "domains": ("ui_hud",),
        "pattern": re.compile(
            r"(四端|响应式|刘海|灵动岛|安全区|多分辨率|横竖屏|竖屏|横屏|手机端适配|平板适配|触控热区|拇指区|文字截断|screeninsets|coreuisafeinsets|devicesafeinsets|getguiinset|ignoreguiinset|udim2|anchorpoint|uiscale|uiaspectratioconstraint|uisizeconstraint|uitextsizeconstraint|textscaled|uiflexitem|jumpbutton)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "ui_juice_microinteractions_feedback",
        "label": "UI 微交互 Juice、数值跳动、延迟扣血残影与动效曲线",
        "file": "ui_hud/ui_juice_microinteractions_feedback.md",
        "domains": ("ui_hud",),
        "pattern": re.compile(
            r"(微交互|ui\s*juice|按钮微弹|悬停动效|数值跳动|金币滚动|扣血残影|延迟扣血|回血预览|低血脉冲|进度条扫光|缓动曲线|轻提示|toast|tweenservice|tweeninfo|easingstyle|uigradient|uistroke|uicorner|damage\s*trail|ghost\s*bar|rolling\s*counter)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "inventory_shop_dialog_modals_ux",
        "label": "背包网格、商店弹窗、对话系统与防穿透状态机",
        "file": "ui_hud/inventory_shop_dialog_modals_ux.md",
        "domains": ("ui_hud",),
        "pattern": re.compile(
            r"(背包界面|背包网格|商店弹窗|二次确认|物品对比|对话系统|打字机|防穿透|点击穿透|模态栈|第一人称解锁鼠标|滚动列表|scrollingframe|automaticcanvassize|absolutecontentsize|verticalscrollbarinset|maxvisiblegraphemes|utf8\.graphemes|guibutton\.modal|lockfirstperson|proximityprompt|modal\s*stack|typewriter)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "gamepad_touch_accessibility_localization",
        "label": "键鼠/触屏/手柄多端输入适配、无障碍与本地化",
        "file": "ui_hud/gamepad_touch_accessibility_localization.md",
        "domains": ("ui_hud",),
        "pattern": re.compile(
            r"(手柄导航|手柄焦点|三端输入|无障碍|色盲|对比度|字幕|减弱动效|本地化|多语言|文本膨胀|翻译|preferredinput|touchenabled|selectiongroup|selectionbehavior|selectedobject|nextselection|preferredtransparency|preferredtextsize|reducedmotionenabled|localizationservice|autolocalize|formatbykey|wcag|xag)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "ui_rendering_performance_state_management",
        "label": "UI 渲染性能、CanvasGroup 显存预算、Draw Call 与状态驱动架构",
        "file": "ui_hud/ui_rendering_performance_state_management.md",
        "domains": ("ui_hud", "debug_qa_opt"),
        "pattern": re.compile(
            r"(ui\s*性能|ui\s*渲染|ui\s*卡顿|ui\s*优化|离屏纹理|显存预算|虚拟化滚动|槽位池|布局重排|状态驱动|连接泄漏|canvasgroup|renderuitexture|updateuilayouts|imagerectoffset|maxdistance|surfacegui|react-?lua|fusion|destroying|virtualiz|ui\s*pool|ui\s*reflow)",
            re.IGNORECASE,
        ),
    },
]

UI_HUD_SUBTOPIC_BY_ID: dict[str, dict[str, Any]] = {s["id"]: s for s in UI_HUD_SUBTOPIC_SKILLS}


def list_ui_hud_subtopic_skills() -> list[dict[str, Any]]:
    """Return metadata for the 6 deep game UI/UX sub-topic Skills."""
    out: list[dict[str, Any]] = []
    for s in UI_HUD_SUBTOPIC_SKILLS:
        p = KNOWLEDGE_DIR / s["file"]
        out.append(
            {
                "id": s["id"],
                "label": s["label"],
                "file": s["file"],
                "exists": p.is_file(),
                "sizeBytes": p.stat().st_size if p.is_file() else 0,
            }
        )
    return out


def resolve_ui_hud_subtopics(
    domain: str,
    user_text: str,
    *,
    max_skills: int = 2,
) -> list[dict[str, Any]]:
    """Select up to 2 most relevant UI/UX sub-topic Skills when triggered."""
    txt = user_text or ""
    if domain not in ("ui_hud", "debug_qa_opt"):
        return []

    if domain == "debug_qa_opt":
        perf_skill = UI_HUD_SUBTOPIC_BY_ID["ui_rendering_performance_state_management"]
        if perf_skill["pattern"].search(txt):
            return [perf_skill]
        return []

    scored: list[tuple[int, int, dict[str, Any]]] = []
    for skill in UI_HUD_SUBTOPIC_SKILLS:
        hits = len(skill["pattern"].findall(txt))
        if hits > 0:
            affinity = 1 if domain in skill["domains"] else 0
            scored.append((hits, affinity, skill))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    chosen = [item[2] for item in scored[:max_skills]]
    if chosen:
        return chosen

    return [UI_HUD_SUBTOPIC_BY_ID["responsive_multiscreen_safearea_layout"]]


# 6 deep full-workflow Game Audio, Mixing & Spatial Sound sub-topic Skills (under knowledge/audio/)
AUDIO_SUBTOPIC_SKILLS: list[dict[str, Any]] = [
    {
        "id": "audio_architecture_buses_loudness_mixing",
        "label": "音频母线架构、响度标准（LUFS）与动态混音/闪避",
        "file": "audio/audio_architecture_buses_loudness_mixing.md",
        "domains": ("gameplay_system", "ui_hud", "debug_qa_opt"),
        "pattern": re.compile(
            r"(母线|总线|音频架构|混音|响度|lufs|lkfs|dbtp|侧链|闪避|ducking|sidechain|高通|频段让位|eq\s*carving|hdr\s*audio|audiofader|audiocompressor|audioequalizer|audiodeviceoutput|soundgroup|aswg-r001|bs\.1770)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "combat_foley_sfx_layering_variation",
        "label": "战斗打击音效、拟音三层叠加与反疲劳变体设计",
        "file": "audio/combat_foley_sfx_layering_variation.md",
        "domains": ("gameplay_system", "animation_vfx", "ui_hud"),
        "pattern": re.compile(
            r"(打击音效|战斗音效|战斗打击.*音效|分层音效|拟音|foley|三层叠加|瞬态|反疲劳|机枪效应|洗牌袋|轮播变体|脚步声|地面材质音效|连击音高|ui\s*音效|ui\s*sfx|shuffle-?bag|round-?robin|machine-?gun|playbackspeed|audiopitchshifter|pitchshiftsoundeffect|floormaterial)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "spatial_3d_audio_attenuation_occlusion_reverb",
        "label": "3D 空间声场、距离衰减曲线、遮挡与环境混响",
        "file": "audio/spatial_3d_audio_attenuation_occlusion_reverb.md",
        "domains": ("map_level", "gameplay_system", "debug_qa_opt"),
        "pattern": re.compile(
            r"(空间音频|3d\s*音频|3d\s*声场|距离衰减|衰减曲线|隔墙|遮挡|阻挡|低通滤波|声学模拟|环境混响|区域混响|多普勒|听者定位|audioemitter|audiolistener|audioreverb|audiofilter|acousticsimulationenabled|audiocancollide|setdistanceattenuation|rolloffmode|inversetapered|ambientreverb|reverbsoundeffect|dopplerscale|occlusion|obstruction)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "adaptive_interactive_music_bgm_systems",
        "label": "自适应动态配乐、垂直分层与水平无缝切段",
        "file": "audio/adaptive_interactive_music_bgm_systems.md",
        "domains": ("gameplay_system", "map_level"),
        "pattern": re.compile(
            r"(动态配乐|自适应音乐|动态\s*bgm|垂直分层|水平切段|多轨分茎|等功率|交叉淡化|节拍切段|无缝循环|战斗切歌|过门|adaptive\s*music|vertical\s*layer|horizontal\s*re-?sequenc|equal-?power|crossfade|stinger|loopregion|playbackregion|getmixertime|respectfilteringenabled)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "ambient_soundscapes_weather_environmental_audio",
        "label": "环境声景、天气动态声场与世界沉浸感",
        "file": "audio/ambient_soundscapes_weather_environmental_audio.md",
        "domains": ("map_level", "gameplay_system"),
        "pattern": re.compile(
            r"(环境声景|环境音|底噪|房间底噪|鸟鸣|虫鸣|河流声|瀑布声|伪样条|天气声场|雨声|雷声|声速延迟|室内躲雨|室内外低通|soundscape|ambience|room\s*tone|volumetricaudio|getpartboundsinbox|thunder\s*delay)",
            re.IGNORECASE,
        ),
    },
    {
        "id": "audio_performance_voice_budget_streaming_memory",
        "label": "音频性能预算、复音上限、对象池与客户端防爆音",
        "file": "audio/audio_performance_voice_budget_streaming_memory.md",
        "domains": ("gameplay_system", "debug_qa_opt"),
        "pattern": re.compile(
            r"(音频性能|音频优化|音频卡顿|复音|声道上限|声音窃取|音频对象池|防爆音|削波|限幅器|音频预加载|私有音频|音频权限|voice\s*budget|voice\s*stealing|audiolimiter|compressorsoundeffect|preloadasync|playonremove|isready|audio\s*privacy|clipping|rolloffmaxdistance)",
            re.IGNORECASE,
        ),
    },
]

AUDIO_SUBTOPIC_BY_ID: dict[str, dict[str, Any]] = {s["id"]: s for s in AUDIO_SUBTOPIC_SKILLS}


def list_audio_subtopic_skills() -> list[dict[str, Any]]:
    """Return metadata for the 6 deep game audio, mixing & spatial sound sub-topic Skills."""
    out: list[dict[str, Any]] = []
    for s in AUDIO_SUBTOPIC_SKILLS:
        p = KNOWLEDGE_DIR / s["file"]
        out.append(
            {
                "id": s["id"],
                "label": s["label"],
                "file": s["file"],
                "exists": p.is_file(),
                "sizeBytes": p.stat().st_size if p.is_file() else 0,
            }
        )
    return out


def resolve_audio_subtopics(
    domain: str,
    user_text: str,
    *,
    max_skills: int = 2,
) -> list[dict[str, Any]]:
    """Select up to 2 most relevant audio sub-topic Skills when audio intent is explicitly present."""
    txt = user_text or ""
    if domain not in ("gameplay_system", "map_level", "animation_vfx", "ui_hud", "debug_qa_opt"):
        return []

    scored: list[tuple[int, int, dict[str, Any]]] = []
    for skill in AUDIO_SUBTOPIC_SKILLS:
        if domain == "debug_qa_opt" and domain not in skill["domains"]:
            continue
        hits = len(skill["pattern"].findall(txt))
        if hits > 0:
            affinity = 1 if domain in skill["domains"] else 0
            scored.append((hits, affinity, skill))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in scored[:max_skills]]


_COLLOQUIAL_SKILL_PATTERNS: dict[str, re.Pattern[str]] = {
    # --- Modeling (12) ---
    "trees_foliage": re.compile(
        r"(大树|小树|松树|樱花树|枯树|棕榈树|灌木|草丛|树林|森林|树干|树冠|树枝|树叶|藤蔓|花草|植物|竹林|落叶|花坛)",
        re.IGNORECASE,
    ),
    "rocks_terrain_props": re.compile(
        r"(石头|岩石|巨石|山石|悬崖|峭壁|山崖|山体|礁石|碎石|石柱|溶洞石|钟乳石|山洞口|坡道石|地貌)",
        re.IGNORECASE,
    ),
    "modular_architecture": re.compile(
        r"(房子|房屋|屋子|城堡|酒馆|塔楼|神庙|宫殿|小屋|木屋|民居|高楼|写字楼|城墙|走廊|拱门|楼梯|屋顶|窗户|门框|大厅|室内房间|建筑|街区)",
        re.IGNORECASE,
    ),
    "scene_props_mechanisms": re.compile(
        r"(宝箱|箱子|木桶|桌子|椅子|路灯|篝火|火把|栅栏|长椅|货架|铁门|拉杆|机关|陷阱|压力板|吊桥|传送门|电梯|齿轮门|开关|摆件|家具|道具)",
        re.IGNORECASE,
    ),
    "weapons_gear": re.compile(
        r"(大剑|长剑|宝剑|太刀|武士刀|匕首|战斧|长枪|法杖|弓箭|手枪|步枪|狙击枪|霰弹枪|盾牌|头盔|护盾|背包装备|武器|枪械|刀剑)",
        re.IGNORECASE,
    ),
    "humanoid_characters_outfits": re.compile(
        r"(主角|人物|人形角色|NPC|骑士|法师|战士|刺客|少女|少年|盔甲|铠甲|披风|斗篷|外套|裙子|长袍|衣服|服饰|套装|装扮|角色模型)",
        re.IGNORECASE,
    ),
    "creatures_monsters": re.compile(
        r"(怪物|巨龙|恶龙|BOSS|boss|野兽|恶狼|蜘蛛|史莱姆|哥布林|僵尸|丧尸|骷髅|触手|四足|恐龙|异形|魔兽|怪兽|宠物生物)",
        re.IGNORECASE,
    ),
    "water_stylized_materials_pbr": re.compile(
        r"(水面|河流|湖泊|池塘|大海|海浪|瀑布|溪流|水潭|泳池|岩浆|玻璃材质|金属质感|木纹|砖墙材质|贴图|材质球|反光|粗糙度|波光)",
        re.IGNORECASE,
    ),
    "vehicles_mechs": re.compile(
        r"(越野车|跑车|汽车|轿车|卡车|货车|警车|消防车|救护车|吉普|房车|公交|巴士|拖拉机|坦克|装甲车|摩托车|机车|自行车|单车|电动车|三轮车|"
        r"飞机|直升机|飞船|战舰|潜艇|潜水艇|小船|快艇|帆船|木船|渔船|火车|赛车|机甲|机器人|车轮|轮胎|底盘|载具|"
        r"(?:一|两|这|那|几)?(?:辆|台|部)车(?![库站位道票牌险漆厂间队厢])|"
        r"(?:做|造|建|画|来|弄|设计)(?:一个|个|辆|台|部)?(?:新|小|大|复古|科幻|卡通|越野|赛|跑|汽|货)?车(?![库站位道票牌险漆厂间队厢]))",
        re.IGNORECASE,
    ),
    "faces_hair_eyes": re.compile(
        r"(捏脸|五官|脸部|面部|眼睛|瞳孔|眼神|发型|头发|刘海|马尾|长发|胡子|眉毛|表情|嘴巴|头部|脸型)",
        re.IGNORECASE,
    ),
    "stylized_lowpoly_npr_voxel": re.compile(
        r"(低多边形|低模|方块风|像素块|体素|我的世界风|卡通风|二次元风格|手绘风|赛璐璐|三渲二|描边|极简几何|折纸风)",
        re.IGNORECASE,
    ),
    "destructibles_damage_states": re.compile(
        r"(打碎|砸碎|击碎|炸碎|破碎|碎裂|坍塌|倒塌|爆破|可破坏|木箱碎|玻璃碎|墙壁打穿|裂纹|残骸|碎片|战损)",
        re.IGNORECASE,
    ),
    # --- Level Design (9) ---
    "blockout_metrics_scale": re.compile(
        r"(白盒|灰盒|粗模|比例尺|尺寸规范|门多宽|跳多高|台阶高度|走廊宽度|尺度|占位块|先搭框架|先拉白模)",
        re.IGNORECASE,
    ),
    "spatial_flow_guiding_pacing": re.compile(
        r"(迷路|找不到路|引导玩家|动线|路线引导|视线引导|地标|一眼看到|一眼认出|节奏|松紧节奏|探索方向|指路)",
        re.IGNORECASE,
    ),
    "terrain_biomes_environment_storytelling": re.compile(
        r"(生态区|地形过渡|雪山|沙漠|沼泽|草原|废墟|战场遗迹|环境叙事|讲故事的场景|地貌分区|群落|植被分布)",
        re.IGNORECASE,
    ),
    "open_world_hubs_towns": re.compile(
        r"(主城|小镇|村庄|集市|广场|大世界|开放世界|枢纽|安全区|中心城|城镇布局|商业街|出生点城镇)",
        re.IGNORECASE,
    ),
    "combat_arenas_stealth_encounters": re.compile(
        r"(打架场地|战斗场地|Boss房|竞技场|掩体|躲掩体|潜行|暗杀|绕后|伏击|遭遇战|刷怪房|交火区)",
        re.IGNORECASE,
    ),
    "dungeons_interiors_verticality": re.compile(
        r"(地下城|地牢|迷宫|古墓|下水道|捷径|单向门|绕回起点|上下多层|立体空间|垂直落差|室内关卡|密室)",
        re.IGNORECASE,
    ),
    "platforming_obby_puzzles": re.compile(
        r"(跑酷|跳跳乐|跳台|平台跳跃|移动平台|机关解谜|推箱子|踩踏板|激光阵|障碍赛|关卡谜题|存档点跑酷)",
        re.IGNORECASE,
    ),
    "pvp_multiplayer_wave_arenas": re.compile(
        r"(对战地图|红蓝对抗|占点|夺旗|推车|大逃杀|缩圈|吃鸡地图|塔防路线|守波次|尸潮|多人对抗|对称地图)",
        re.IGNORECASE,
    ),
    "level_optimization_streaming_collision": re.compile(
        r"(地图卡顿|掉帧|加载慢|远处看不见|空气墙|卡墙|穿墙|寻路卡住|怪物过不去|碰撞体积|流式加载|大地图优化)",
        re.IGNORECASE,
    ),
    # --- Lighting & Atmosphere (6) ---
    "outdoor_daylight_sky_atmosphere": re.compile(
        r"(白天|黄昏|日落|日出|傍晚|夜晚|黑夜|星空|昼夜交替|太阳光|阳光|天空盒|蓝天白云|户外光|室外光)",
        re.IGNORECASE,
    ),
    "interior_architectural_lighting": re.compile(
        r"(室内灯光|房间灯光|走廊灯|台灯|吊灯|壁灯|火把光|手电筒|地牢太黑|房间太暗|补光|灯调暖|调亮|暖光|冷光|提灯.{0,4}(?:光效|灯光|光)|灯的光效|加.{0,4}灯|灯光太冷|光效)",
        re.IGNORECASE,
    ),
    "color_grading_post_processing_tonemapping": re.compile(
        r"(发灰|泛白|过曝|太刺眼|偏色|调色|滤镜|电影感|赛博朋克色调|暗角|景深|泛光|辉光|画面发闷|对比度|饱和度)",
        re.IGNORECASE,
    ),
    "weather_fog_volumetrics_mood": re.compile(
        r"(下雨|暴雨|下雪|暴雪|起雾|大雾|迷雾|沙尘暴|雷电|打雷|丁达尔|耶稣光|体积光|光束|恐怖氛围|阴森|天气系统)",
        re.IGNORECASE,
    ),
    "stylized_anime_lighting_cel_rim": re.compile(
        r"(二次元光影|卡通光照|动漫感|轮廓光|边缘光|赛璐璐光影|清新明亮|童话风灯光|非写实光|手绘光影)",
        re.IGNORECASE,
    ),
    "lighting_performance_shadows_optimization": re.compile(
        r"(阴影卡顿|灯光掉帧|手机太卡|阴影闪烁|光源太多|阴影距离|低配画质|关阴影|光照性能|开灯卡)",
        re.IGNORECASE,
    ),
    # --- Gameplay (6) ---
    "character_movement_camera_3c_feel": re.compile(
        r"(移动手感|移速|移动速度|跳跃高度|跳高|跳跃力度|转身生硬|跑步|冲刺|翻滚|闪避|滑铲|二段跳|攀爬|镜头跟随|视角卡顿|穿墙镜头|镜头拉近|锁敌视角|操控手感|角色手感|按键延迟)",
        re.IGNORECASE,
    ),
    "combat_state_machines_hitboxes_juice": re.compile(
        r"(普攻|连招|轻重击|格挡|弹反|招架|霸体|硬直|受击|击飞|击退|打中判定|砍不到|判定框|打击感|顿帧|震屏|技能释放|冷却CD|战斗系统)",
        re.IGNORECASE,
    ),
    "enemy_ai_fsm_behavior_pathfinding": re.compile(
        r"(小怪AI|敌人AI|怪物追人|巡逻|仇恨|警戒|视野发现|脱战回血|绕障寻路|Boss招式|怪物发呆|敌人太蠢|自动寻路|追击)",
        re.IGNORECASE,
    ),
    "economy_progression_loot_configs": re.compile(
        r"(金币|钻石|货币|商店买东西|物价|通胀|掉率|抽卡|开箱|保底|升级经验|数值曲线|战力膨胀|成长曲线|任务奖励|数值表|掉落表)",
        re.IGNORECASE,
    ),
    "multiplayer_server_authority_anticheat": re.compile(
        r"(外挂|作弊|刷钱|刷装备|穿墙挂|飞天挂|加速挂|改数据|多人同步|延迟补偿|服务端校验|防作弊|联机不同步|瞬移挂)",
        re.IGNORECASE,
    ),
    "persistence_datastore_session_locking": re.compile(
        r"(存档|读档|丢档|回档|数据丢失|切服丢装备|复制装备|保存进度|云存档|玩家数据保存|离线保存|自动保存)",
        re.IGNORECASE,
    ),
    # --- Animation & VFX (6) ---
    "rigging_skinning_weights_motor6d": re.compile(
        r"(绑骨|骨骼|骨架|蒙皮|权重|穿模变形|关节拧巴|武器绑手|拿武器|四足骨架|翅膀骨骼|尾巴骨骼|倒挂骨骼)",
        re.IGNORECASE,
    ),
    "locomotion_combat_animation_blending": re.compile(
        r"(待机动作|走路动作|跑步动画|攻击动作|挥剑动画|动作衔接|动作生硬|滑步|切换动画|上半身动作|融合过渡|关键帧事件)",
        re.IGNORECASE,
    ),
    "physics_ragdoll_secondary_motion": re.compile(
        r"(布娃娃|倒地物理|尸体软倒|披风飘动|头发飘|裙摆飘|绳子晃动|挂件晃动|惯性摆动|物理晃动|次级运动)",
        re.IGNORECASE,
    ),
    "vfx_particles_flipbooks_trails_beams": re.compile(
        r"(刀光|剑气|拖尾|火焰|爆炸|火星|火花|发射率|烟雾|烟雾层|焰心|核心火焰|闪电|激光束|魔法阵|技能特效|粒子特效|冲击波|治愈光效|落叶粒子|火球)",
        re.IGNORECASE,
    ),
    "stylized_shader_vfx_materials_decals": re.compile(
        r"(溶解消失|能量护盾|护盾波纹|受击闪白|高亮描边|脚印|血迹|弹孔|地面裂痕|水波纹|贴花|发光材质|传送门漩涡)",
        re.IGNORECASE,
    ),
    "vfx_animation_performance_pooling": re.compile(
        r"(放技能卡顿|粒子太多|特效掉帧|满屏特效卡|对象池|特效不销毁|内存泄漏|手机特效卡|同屏特效优化)",
        re.IGNORECASE,
    ),
    # --- UI/HUD (6) ---
    "hud_information_architecture_clarity": re.compile(
        r"(血条|蓝条|体力条|小地图|任务追踪|准星|技能栏|伤害飘字|连击数|主界面HUD|画面太乱|看不清血量|信息层级)",
        re.IGNORECASE,
    ),
    "responsive_multiscreen_safearea_layout": re.compile(
        r"(刘海屏|灵动岛|手机挡住|平板错位|宽屏拉伸|分辨率适配|屏幕适配|按钮变形|UI跑偏|安全区|横竖屏|多端适配)",
        re.IGNORECASE,
    ),
    "ui_juice_microinteractions_feedback": re.compile(
        r"(按钮回弹|按下缩小|弹窗动效|缓动|血条延迟|残影掉血|数字滚动|领奖弹窗|红点提示|微交互|按钮反馈|点击手感)",
        re.IGNORECASE,
    ),
    "inventory_shop_dialog_modals_ux": re.compile(
        r"(背包|物品栏|装备栏|拖拽道具|商店界面|商城|购买确认|NPC对话|对话框|弹窗穿透|点穿地图|二级弹窗|任务面板|设置面板)",
        re.IGNORECASE,
    ),
    "gamepad_touch_accessibility_localization": re.compile(
        r"(手柄操作|手柄焦点|触屏按钮|摇杆太小|色盲模式|字体太小|多语言|英文翻译|本地化|字太长爆框|无障碍|键盘导航)",
        re.IGNORECASE,
    ),
    "ui_rendering_performance_state_management": re.compile(
        r"(打开背包卡|列表滑动卡|UI掉帧|渲染批次|界面内存高|列表几百项|虚拟列表|界面重绘卡|CanvasGroup|UI性能)",
        re.IGNORECASE,
    ),
    # --- Audio (6) ---
    "audio_architecture_buses_loudness_mixing": re.compile(
        r"(音量太大|声音太吵|背景音盖过|混音|音量分组|设置调音量|总音量|语音闪避|压低背景音乐|响度统一|炸耳)",
        re.IGNORECASE,
    ),
    "combat_foley_sfx_layering_variation": re.compile(
        r"(脚步声|挥剑声|砍中声音|打击音效|开枪声|爆炸声|按钮点击声|音效单调|声音重复|拟音|受击声|升级音效)",
        re.IGNORECASE,
    ),
    "spatial_3d_audio_attenuation_occlusion_reverb": re.compile(
        r"(隔着墙|隔墙|闷一点|闷声|声音从哪来|辨位|听声辨位|远处声音|距离衰减|回声|回音|山洞回音|大厅混响|空间音效|3D音效|立体声定位|"
        r"(?:隔壁|门外|墙后|墙外|楼上|楼下|屋里|屋外|走廊|室内外).{0,12}(?:耳边|旁边|声音|音效|响|吵|听|衰减|闷|传)|"
        r"像在耳边|贴在耳边|贴着耳朵|没有距离感|没距离感|听不出远近|分不清远近|远近不分|远近感|没有衰减|没衰减|听不清方向|方向感|漏音|声音穿墙|穿墙声音|距离没变化|远了还是大声)",
        re.IGNORECASE,
    ),
    "adaptive_interactive_music_bgm_systems": re.compile(
        r"(背景音乐|BGM|bgm|进战斗切歌|Boss战音乐|音乐切换生硬|动态配乐|紧张音乐|配乐过渡|节拍切段)",
        re.IGNORECASE,
    ),
    "ambient_soundscapes_weather_environmental_audio": re.compile(
        r"(环境音|风声|雨声|鸟叫|虫鸣|海浪声|流水声|森林声音|城市嘈杂|恐怖环境声|白噪音|天气声音|氛围音)",
        re.IGNORECASE,
    ),
    "audio_performance_voice_budget_streaming_memory": re.compile(
        r"(爆音|破音|滋滋声|声音截断|音效播不出来|同时播太多|音频卡顿|音频内存|复音上限|声音消失)",
        re.IGNORECASE,
    ),
}


# Additional official references are available on demand. They have no
# routing patterns and are never selected from the user's phrasing.
CATALOG_GUIDES = {
    "2d_art": [
        {"id": "pixel_art_and_spritesheet_guide", "label": "像素美术与精灵表",
         "file": "2d_art/pixel_art_and_spritesheet_guide.md"},
        {"id": "autotile_and_2d_maps_guide", "label": "自动瓦片与 2D 地图",
         "file": "2d_art/autotile_and_2d_maps_guide.md"},
    ],
    "audio": [
        {"id": "procedural_sfx_guide", "label": "程序化音效 SFX",
         "file": "audio/procedural_sfx_guide.md"},
    ],
}


def _all_subtopic_clusters() -> list[tuple[str, list[dict[str, Any]]]]:
    return [
        ("modeling", MODELING_SUBTOPIC_SKILLS),
        ("level_design", LEVEL_DESIGN_SUBTOPIC_SKILLS),
        ("lighting_atmosphere", LIGHTING_ATMOSPHERE_SUBTOPIC_SKILLS),
        ("gameplay", GAMEPLAY_SUBTOPIC_SKILLS),
        ("animation_vfx", ANIMATION_VFX_SUBTOPIC_SKILLS),
        ("ui_hud", UI_HUD_SUBTOPIC_SKILLS),
        ("audio", AUDIO_SUBTOPIC_SKILLS),
    ]


def select_turn_subtopic_skills(
    domain: str,
    sub_track: str,
    user_text: str,
    *,
    max_total: int = 3,
) -> dict[str, list[dict[str, Any]]]:
    """Cross-domain joint recall & re-rank across ALL 51 Skills (<= max_total per turn).

    Fixes v0.10.3 Step-1 lock-in: evaluates all 7 clusters jointly with both technical
    and colloquial Chinese patterns before ranking, eliminating blind anti-cheat fallbacks.
    """
    txt = _strip_negated_clauses(user_text)
    clusters = _all_subtopic_clusters()
    out: dict[str, list[dict[str, Any]]] = {k: [] for k, _ in clusters}

    ranked: list[tuple[int, int, int, str, dict[str, Any]]] = []
    for cluster_name, skills in clusters:
        for item in skills:
            tech_hits = len(item["pattern"].findall(txt))
            cpat = _COLLOQUIAL_SKILL_PATTERNS.get(item["id"])
            colloq_hits = len(cpat.findall(txt)) if cpat is not None else 0
            if tech_hits <= 0 and colloq_hits <= 0:
                continue
            score = tech_hits * 2 + colloq_hits * 2
            affinity = 1 if domain in item.get("domains", ()) else 0
            # Small bonus when sub_track directly aligns
            if sub_track == "creature_monster" and item["id"] == "creatures_monsters":
                score += 1
            elif sub_track == "foliage_organic" and item["id"] in ("trees_foliage", "rocks_terrain_props"):
                score += 1
            elif sub_track == "vfx_juice" and item["id"].startswith("vfx_"):
                score += 1
            ranked.append((score, tech_hits, affinity, cluster_name, item))

    if ranked:
        ranked.sort(key=lambda r: (r[0], r[1], r[2]), reverse=True)
        seen_files: set[str] = set()
        for _, _, _, cluster_name, item in ranked:
            if len(seen_files) >= max_total:
                break
            if item["file"] in seen_files:
                continue
            seen_files.add(item["file"])
            out[cluster_name].append(item)
        return out

    # Only when ZERO explicit/colloquial keywords matched across all 51 Skills,
    # fall back to lightweight domain defaults (no blind anti-cheat fallback).
    raw_groups: list[tuple[str, list[dict[str, Any]]]] = [
        ("modeling", resolve_modeling_subtopics(domain, sub_track, txt)),
        ("level_design", resolve_level_design_subtopics(domain, txt)),
        ("lighting_atmosphere", resolve_lighting_atmosphere_subtopics(domain, txt)),
        ("gameplay", resolve_gameplay_subtopics(domain, txt)),
        ("animation_vfx", resolve_animation_vfx_subtopics(domain, sub_track, txt)),
        ("ui_hud", resolve_ui_hud_subtopics(domain, txt)),
        ("audio", resolve_audio_subtopics(domain, txt, max_skills=max_total)),
    ]
    seen_files = set()
    for cluster_name, items in raw_groups:
        for item in items:
            if len(seen_files) >= max_total:
                break
            if item["file"] in seen_files:
                continue
            seen_files.add(item["file"])
            out[cluster_name].append(item)
    return out


def list_workflow_domains(*, include_legacy: bool = False) -> list[dict[str, Any]]:
    """Return the public routing catalog.

    The default public surface exposes only model-owned routing. Historical
    concrete domains require the explicit ``include_legacy`` switch.
    """
    catalog = WORKFLOW_DOMAIN_CATALOG if include_legacy else WORKFLOW_DOMAIN_CATALOG[:1]
    return [
        {
            "id": d["id"],
            "label": d["label"],
            "shortLabel": d["shortLabel"],
            "icon": d["icon"],
            "desc": d["desc"],
            "preferredTools": list(d["preferredTools"]),
            "gateKind": d["gateKind"],
            "routingMode": AI_NATIVE_ROUTING_MODE if d["id"] == "auto" else "explicit_hint",
            "modelDecides": d["id"] == "auto",
            "keywordRouting": False,
            "domainLocked": False,
        }
        for d in catalog
    ]


# AI-native execution policy
#
# The historical domain catalog remains available for explicit user hints and
# old inspection APIs.  It must never be used as an automatic dispatcher.  The
# live Agent receives the complete host-approved tool catalog and makes its own
# capability and sequencing decisions from the user goal and observations.
AI_NATIVE_ROUTING_MODE = "model_decides"

AI_NATIVE_CAPABILITY_GROUPS: tuple[dict[str, str], ...] = (
    {"id": "observe", "label": "观察与证据", "description": "读取工程、场景、画面、资产和运行结果"},
    {"id": "project", "label": "工程文件", "description": "搜索、读取、创建、修改和校验项目文件"},
    {"id": "studio", "label": "实机引擎", "description": "读取、修改、保存和回读当前引擎场景"},
    {"id": "asset", "label": "资产与建模", "description": "生成、检查和精修模型、材质、部件与资源"},
    {"id": "effect", "label": "效果与交互", "description": "处理动画、特效、界面、玩法和可交互内容"},
    {"id": "verify", "label": "验证与恢复", "description": "运行检查、试玩、冲突保护、撤销和证据闭环"},
    {"id": "memory", "label": "项目记忆", "description": "按需检索项目记忆并隔离不同工程与会话"},
)


def build_model_decides_context(
    *,
    requested_domain: str | None = None,
    user_hint: str = "",
) -> dict[str, Any]:
    """Build the neutral routing context used by the live Agent.

    This function deliberately does not inspect user text.  The model sees the
    user request, the full host-approved tool contracts, and live observations.
    A concrete value is retained only as an explicit user hint for explanation
    and audit.  It never grants, removes, or orders a capability.
    """
    requested = str(requested_domain or "auto").strip().lower() or "auto"
    explicit_hint = requested if requested in VALID_CONCRETE_DOMAINS else ""
    return {
        "routingMode": AI_NATIVE_ROUTING_MODE,
        "modelDecides": True,
        "keywordRouting": False,
        "fixedWorkflow": False,
        "requestedDomain": requested,
        "userHint": str(user_hint or explicit_hint or "")[:240],
        "domain": "model_decides",
        "domainLabel": "模型自主选择能力",
        "domainShortLabel": "模型自主",
        "domainIcon": "🧠",
        "domainLocked": False,
        "autoDetected": False,
        "skipWorkflowPrompt": True,
        "preferredTools": [],
        "secondaryDomains": [],
        "capabilityGroups": [dict(item) for item in AI_NATIVE_CAPABILITY_GROUPS],
        "reason": "模型根据用户目标、实时观察和工具契约自主选择能力与顺序，宿主不做关键词分流。",
    }


def build_model_decides_prompt(
    *,
    requested_domain: str | None = None,
    user_hint: str = "",
) -> str:
    """Return the short policy block for an AI-native turn.

    It describes available capability families without selecting one for the
    model.  Detailed tool contracts remain the source of truth in the prompt.
    """
    ctx = build_model_decides_context(requested_domain=requested_domain, user_hint=user_hint)
    groups = "、".join(f"{x['label']}（{x['description']}）" for x in ctx["capabilityGroups"])
    hint = str(ctx.get("userHint") or "").strip()
    hint_line = f"用户额外提示的能力方向：{hint}。请自行判断是否需要，不能把它当成强制流程。" if hint else "用户没有指定能力方向，请完全根据目标和证据判断。"
    return (
        "=== AI 原生能力选择 ===\n"
        "本轮由模型自主理解目标、选择工具和安排顺序。宿主不会根据关键词替模型选择工种，"
        "也不会因为某个能力标签而隐藏其他可用工具。\n"
        f"可组合的能力族：{groups}\n"
        f"{hint_line}\n"
        "先用必要的只读观察获得依据，再选择最小充分的操作并回读验证。发现需求跨越多个能力族时自行组合，"
        "不要输出或等待一个预设工作流名称。权限、工程范围、事务、人工修改保护和撤销由宿主强制执行。"
    )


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


_FOLLOWUP_CONFIRM_RE = re.compile(
    r"(?:确认(?:执行|一下|修改|继续|吧|了|方案)?|执行吧?|继续(?:执行|吧|做)?|开始(?:执行|吧|做)?|"
    r"按(?:这个|该|上述|你的?|你说的|默认)?(?:方案|计划|建议|默认)|照(?:这个|你说的|上述|方案)?(?:做|来|执行)|"
    r"就这样|就这个|就它|就是(?:这|那|左|右|上|下|前|后|中间|里面|外面|上面|下面|旁边)|"
    r"(?:左边|右边|左侧|右侧|前面|后面|上面|下面|中间|第\s*[一二三四五六七八九十\d]+)\s*(?:那|这)?(?:栋|座|个|盏|扇|根|处|块|台|棵|辆|把|只|套|件)|"
    r"(?:选|要|改|指的是?|说的?是?)\s*(?:第\s*[一二三四五六七八九十\d]+[个栋座盏扇]?|[a-d]\b|左边的?|右边的?)|"
    r"坐标\s*[:：]?\s*[\(\[（]?\s*-?\d|(?:\bx\s*=\s*-?\d+|\bz\s*=\s*-?\d+|\by\s*=\s*-?\d+)|"
    r"^\s*[\(\[（]\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?(?:\s*,\s*-?\d+(?:\.\d+)?)?\s*[\)\]）]\s*$|"
    r"^\s*(?:好[的吧呀]?|行[吧啊]?|对[的呀]?|是[的呀]?|嗯[嗯啊]?|可以[的吧]?|没问题|同意|通过|批准|收到|没错|ok|okay|yes|yep|yeah|confirm(?:ed)?|proceed|go\s+ahead|approved?)\s*[，,。！!.吧啊呀]*\s*$|"
    r"\b(?:go\s+ahead|proceed|confirm(?:ed)?|yes\s*,|the\s+(?:left|right|first|second|top|bottom)\s+one)\b)",
    re.IGNORECASE,
)
_CONFIRM_ONLY_PLAN_RE = re.compile(
    r"^(?:好的?|行|对|嗯|可以|没问题|ok|yes)?[，,、\s]*(?:就|都)?(?:按|照|依照|按照)(?:这个|该|上述|你的?|你说的|前面说的?)?(?:方案|计划|建议)(?:来|做|执行|改|办|走|处理)?(?:吧|啊|呀|就行|即可)?[。！!.]*$",
    re.IGNORECASE,
)
_EXPLICIT_NON_INHERIT_RE = re.compile(
    r"(相机|镜头|跳跃|移动|操控|手感|土狼|缓冲|穿墙|弹簧臂|传送门|门禁|墙跑|战斗|伤害|血条|血量|技能|系统|玩法|脚本|remote|改做|新建|从零|顺便加|另外加|再加个)",
    re.IGNORECASE,
)


def is_followup_confirmation_text(user_text: str) -> bool:
    """Return True for short/deictic confirmation, selection, or coordinate clarification replies."""
    txt = str(user_text or "").strip()
    if not txt or len(txt) > 80:
        return False
    if _AUDIO_CAMERA_FEEL_RE.search(txt) or _EXPLICIT_NON_INHERIT_RE.search(txt):
        return False
    return bool(_FOLLOWUP_CONFIRM_RE.search(txt))


def classify_workflow_domain(
    user_text: str,
    *,
    requested_domain: str | None = None,
    mode: str = "agent",
    has_reference: bool = False,
    has_picks: bool = False,
    picks: list[dict[str, Any]] | None = None,
    mentioned_files: list[str] | None = None,
    prior_domain: str | None = None,
    prior_sub_track: str | None = None,
    prior_user_text: str | None = None,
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

    txt = _strip_negated_clauses(user_text).strip()
    eff_prior_domain = str(prior_domain or "").strip().lower()
    eff_prior_sub_track = str(prior_sub_track or "").strip()
    if eff_prior_domain not in VALID_CONCRETE_DOMAINS:
        eff_prior_domain = ""
        if prior_user_text and str(prior_user_text).strip():
            prior_res = classify_workflow_domain(
                str(prior_user_text),
                requested_domain="auto",
                mode=mode,
                has_reference=False,
                has_picks=False,
            )
            if not prior_res.get("skipWorkflowPrompt") and float(prior_res.get("topScore") or 0.0) >= 1.0:
                cand_pd = str(prior_res.get("domain") or "").strip().lower()
                if cand_pd in VALID_CONCRETE_DOMAINS:
                    eff_prior_domain = cand_pd
                    if not eff_prior_sub_track:
                        eff_prior_sub_track = str(prior_res.get("subTrack") or "").strip()

    scores: dict[str, float] = {d: 0.0 for d in VALID_CONCRETE_DOMAINS}

    def _hits(pat: re.Pattern[str]) -> int:
        return len(pat.findall(txt))

    h_char = _hits(_CHAR_OUTFIT_RE)
    h_prop = _hits(_SCENE_PROP_RE)
    h_model = _hits(_MODEL_ACTION_RE)
    h_map = _hits(_MAP_STRONG_RE)
    h_game = _hits(_GAMEPLAY_RE)
    if re.search(r"(?:采集|拾取|掉落|交互)(?:系统|机制|脚本|玩法)|(?:添加|写|实现).{0,8}脚本", txt):
        scores["gameplay_system"] += 4.0
    h_ui = _hits(_UI_HUD_RE)
    h_anim = _hits(_ANIM_VFX_RE)
    h_debug = _hits(_DEBUG_QA_RE)
    h_orch = _hits(_ORCH_RE)
    if eff_prior_domain and _CONFIRM_ONLY_PLAN_RE.match(txt):
        h_orch = 0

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
        # Static architectural/practical lighting ("提灯的光效", "暖黄窗户") belongs to map_level, NOT animation_vfx
        if re.search(r"(光效|灯光|提灯|壁灯|吊灯|路灯|暖黄|窗户)", txt) and not re.search(
            r"(动画|动作|骨骼|粒子|火星|火花|烟雾|刀光|火焰|爆炸|闪电|技能特效|拖尾|震屏|顿帧|hitstop|trail|beam|particle|rig|animation|keyframe|vfx)",
            txt,
            re.IGNORECASE,
        ):
            scores["animation_vfx"] = max(0.0, scores["animation_vfx"] - 2.6)
            scores["map_level"] += 2.6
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
    neg_constraints = extract_negative_constraints(user_text)
    low_conf_default = False
    inherited_from_prior = False
    if top_score < 1.0:
        if mode == "plan":
            top_domain = "design_orchestration"
        elif eff_prior_domain and is_followup_confirmation_text(user_text):
            top_domain = eff_prior_domain
            top_score = 1.2
            inherited_from_prior = True
        elif has_reference or has_picks:
            top_domain = "map_level"
        elif re.search(
            r"(窗户|屋顶|墙壁|墙面|木门|大门|灯光|灯效|暖光|冷光|灯留着|提灯|台灯|路灯|颜色|改回|恢复原|暖黄|暖色|冷色|蓝色|黄色|红色|亮度|材质)",
            txt,
        ) and not re.search(
            r"(相机|镜头|跳跃|移动|操控|手感|土狼|缓冲|穿墙|弹簧臂|角色|传送门|门禁|墙跑|战斗|伤害|技能|系统|玩法|脚本|remote)",
            txt,
        ):
            # Pure appearance/color/revert edits (e.g. "窗户颜色改回去，灯留着") belong to map_level lookdev, NOT gameplay_system
            top_domain = "map_level"
            if top_score <= 0.0:
                top_score = 1.5
        else:
            top_domain = "gameplay_system"
            low_conf_default = True

    secondary = [d for d, sc in ranked[1:4] if sc >= 2.8 and d != top_domain]
    meta = DOMAIN_BY_ID[top_domain]
    if inherited_from_prior and eff_prior_sub_track:
        sub_track = eff_prior_sub_track
    else:
        sub_track = _resolve_sub_track(top_domain, txt)
    sub_hint = _sub_track_display_hint(sub_track)
    skip_workflow_prompt = False
    if low_conf_default and not neg_constraints:
        matched_subtopics = select_turn_subtopic_skills(top_domain, sub_track, user_text, max_total=1)
        if not any(matched_subtopics.values()):
            skip_workflow_prompt = True

    return {
        "requestedDomain": "auto",
        "domain": top_domain,
        "domainLabel": meta["label"],
        "domainShortLabel": meta["shortLabel"],
        "domainIcon": meta["icon"],
        "subTrack": sub_track,
        "domainLocked": False,
        "autoDetected": True,
        "inheritedFromPrior": inherited_from_prior,
        "topScore": round(float(top_score), 3),
        "skipWorkflowPrompt": skip_workflow_prompt,
        "creationEntryMode": classify_creation_entry_mode(
            user_text,
            top_domain,
            has_reference=has_reference,
            has_picks=has_picks,
        ),
        "reason": (
            f"追问/确认沿用上一轮工作流：{meta['icon']} {meta['label']}{sub_hint}"
            if inherited_from_prior
            else ("闲聊或无明确工种信号，已跳过重型工作流注入" if skip_workflow_prompt else f"自动识别为 {meta['icon']} {meta['label']}{sub_hint}")
        ),
        "secondaryDomains": secondary,
        "negativeConstraints": neg_constraints,
    }


_DIRECT_3D_SKIP_CONCEPT_RE = re.compile(
    r"(?:不用|不要|跳过|免|别先|不需要|省去).{0,8}(?:效果图|示意图|概念图|三视图|画图|2d图)"
    r"|(?:直接|先直接|马上|立刻).{0,6}(?:出|做|建|搭|生成|看|来)(?:一个|个|张|棵|栋|套)?(?:3d|三维|白模|地图|场景|树|建筑|道具|模型|角色)"
    r"|先(?:做|搭|建|出)(?:一个|个|张)?(?:3d|地图|场景|白模|模型|树|建筑|角色).{0,8}(?:看看|看一下|预览)"
    r"|(?:skip|no|without)\s+(?:concept|2d|reference)\s*(?:art|image)?"
    r"|direct\s+3d",
    re.I,
)

_LOCAL_REFINEMENT_RE = re.compile(
    r"(?:拉进|导入|抽到|送进).{0,6}(?:建模|工作台|精修)"
    r"|(?:原位写回|写回地图|局部改造|局部精修|换树种|换材质|改这棵|改这个|选中这个|把这[个棵栋盏])",
    re.I,
)


def classify_creation_entry_mode(
    user_text: str,
    domain: str,
    *,
    has_reference: bool = False,
    has_picks: bool = False,
    wants_concept_art: bool = False,
    is_minor_tweak: bool = False,
) -> str:
    """Classify which of the 5 non-linear creation flow entry points the turn enters from."""
    txt = (user_text or "").strip()
    if wants_concept_art:
        return "concept_first"
    if is_minor_tweak or (has_picks and _LOCAL_REFINEMENT_RE.search(txt)) or _LOCAL_REFINEMENT_RE.search(txt):
        return "local_refinement"
    direct_3d = bool(_DIRECT_3D_SKIP_CONCEPT_RE.search(txt))
    if domain == "map_level":
        return "direct_3d_map" if (direct_3d or has_reference) else "concept_first"
    if domain == "scene_prop_foliage":
        return "standalone_prop_asset"
    if domain == "character_outfit":
        return "standalone_character"
    if has_picks:
        return "local_refinement"
    return "direct_3d_map" if direct_3d else "concept_first"


def _should_insert_stage_0(
    domain: str,
    user_text: str,
    *,
    has_reference: bool,
    multi_view_count: int = 0,
    wants_concept_art: bool = False,
    wants_angle_expand: bool = False,
    is_minor_tweak: bool = False,
    has_picks: bool = False,
) -> tuple[bool, str]:
    """Decide whether Stage 0 (native multi-angle concept art generation/expansion + user lock) is required.

    Supports non-linear creation flows: explicit direct-3D requests or local refinement bypass Stage 0.
    """
    if wants_concept_art:
        if wants_angle_expand and has_reference:
            return True, "expand_angles"
        return True, "generate_fresh"
    if is_minor_tweak:
        return False, ""
    txt = user_text or ""
    if _DIRECT_3D_SKIP_CONCEPT_RE.search(txt):
        return False, "direct_3d_bypass"
    if _LOCAL_REFINEMENT_RE.search(txt) or (has_picks and domain in ("map_level", "scene_prop_foliage", "character_outfit")):
        return False, "local_refinement_bypass"
    if domain in ("character_outfit", "scene_prop_foliage"):
        if not has_reference:
            return True, "missing_ref"
        return False, ""
    if domain == "map_level":
        if not has_reference:
            return True, "missing_ref"
        return False, ""
    if domain == "ui_hud":
        if not has_reference and _BIG_SYSTEM_RE.search(txt):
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
        has_picks=has_picks,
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


def build_stage_execution_footer(
    domain_info: dict[str, Any],
    stage: dict[str, Any],
    *,
    strength_profile: dict[str, Any] | None = None,
) -> str:
    """Build a domain-, stage-, and model-strength-aware execution footer."""
    dom = str(domain_info.get("domain") or "gameplay_system")
    st_id = str(stage.get("id") or "")
    is_readonly_or_plan = bool(stage.get("readOnlyOrPlanning")) or st_id in ("stage_0_concept", "repro_evidence", "scope_decision")
    ro_steps = int((strength_profile or {}).get("readonlyMaxSteps") or 10)
    st_steps = int((strength_profile or {}).get("stageMaxSteps") or 14)
    tier = str((strength_profile or {}).get("tier") or "S3")
    is_probe = bool((strength_profile or {}).get("explorationProbe"))
    if tier == "S1_S2":
        pace_note = "\n- 轻量模型稳健约束：每次只执行 1 个聚焦子改动并立即回读核验，优先调用确定性工具/黄金代码片段。"
    elif tier == "S5_PLUS":
        probe_suffix = "（当前为受控试探回合，一次通过将固化 S5+，若返工将自动回落）" if is_probe else ""
        pace_note = (
            f"\n- S5+ 质变自主模式{probe_suffix}：已开放动态阶段折叠与全工具面，可直接跨阶段一次性直出完成核心构造与调优；但终验硬门禁绝不跳过或降级。"
        )
    elif tier == "S4":
        probe_suffix = "（当前为受控试探回合）" if is_probe else ""
        pace_note = f"\n- 强模型快车道（S4）{probe_suffix}：可合并相邻探测与批量修改提升效率，但终验硬门禁绝不省略。"
    else:
        pace_note = ""

    if st_id == "stage_0_concept":
        return (
            f"本阶段执行铁律（预算 {ro_steps} 步 · 视觉锚点单次直出与用户审图阶段）：\n"
            "1. 优先调 `generate_concept_art`（或 Antigravity CLI 内置 `image-generator`），**每个视角严格只生成 1 次**（子代理 Prompt 首行必写 `STRICT: Call generate_image ONCE only. Do NOT generate v2/v3`，最多 2 并发防 429），严禁 AI 私自重画烧额度，也严禁在用户确认前抢先开雕或建图。\n"
            "2. 拿到首版图立刻落盘并拼四视角总览推到画布，**效果图质检交由用户决定**，立即调 `ask_user`（或输出 `gamecraft-choice`）请用户选择「全部选用，按此图开做」「指定某视角修改」「我先自己拖图」。"
        )
    if is_readonly_or_plan:
        return (
            f"本阶段执行铁律（预算 {ro_steps} 步 · 只读取证/规划拍板阶段）：\n"
            "1. 本阶段专注只读诊断或方案拆解，**严禁提前盲改代码或场景**；用最少次数查询工具一次拿全证据。\n"
            "2. 清晰列出根因或按工种拆解的依赖清单；涉及方向/风险抉择时调 `ask_user` 请用户拍板。"
        )
    if dom in ("character_outfit", "scene_prop_foliage"):
        return (
            f"本阶段执行铁律（预算 {st_steps} 步 · 3D 建模专精阶段）：\n"
            "1. 禁止重复读取 AGENTS.md / MODELING_PIPELINE.md；直接用 `blender_run` / `sculta_eval` + `model_part_sculpt` 落地真实几何与材质改动，严禁空改或只写口头计划。\n"
            "2. 导出 `.glb/.fbx` 后必调 `qa_check_model(deep_audit=True)` 干净回读，并产出多角度四视图 / `compare_sheet` 左右对照图核验；需导入 Roblox Studio 时可直接调 `roblox_open_cloud_upload_asset` 经 Open Cloud 自动上传并入场（免手点 Import 弹窗）。\n"
            "3. 角色/怪物逐件精雕锁母版节点必须调 `ask_user` 请用户拍板锁定后再进入下一件。"
            + pace_note
        )
    if dom == "map_level":
        return (
            f"本阶段执行铁律（预算 {st_steps} 步 · 地图关卡专精阶段）：\n"
            "1. 禁止重复读取 AGENTS.md / MODELING_PIPELINE.md；先用 1 次 `studio_scene_graph(render_contour=True)` 获取 AABB/高程等高线/多层垂直表面，再合并为 1–2 个 `studio_apply_scene_patch` 事务一次性落地（5 点贴地/陡坡石基/三级生态簇/道路净空避让）。\n"
            "2. 严禁只做只读探测或口头计划就交卷；改完调 `studio_capture_snapshot(multi_angle=True)` 联拍 4 视角核验，回复末尾附 1 行关键地标/海拔坐标供下阶段复用。\n"
            "3. 仅遇必须由用户拍板的阻塞分歧时调 `ask_user`。"
            + pace_note
        )
    if dom in ("gameplay_system", "ui_hud"):
        verify_hint = (
            "改完跑 `qa_check_ui` 四端体检 + `studio_verify_gameplay` 首屏验效。"
            if dom == "ui_hud"
            else "改完跑 `qa_check_scripts` + `qa_check_security` + 带本轮业务断言的 `studio_verify_gameplay`。"
        )
        return (
            f"本阶段执行铁律（预算 {st_steps} 步 · 脚本与界面工程阶段）：\n"
            "1. 禁止重复读取冗余规则文档；直接通过 `read_file` → `write_file`/`edit_file` → `studio_sync_script` 落地真实代码（数值收口标准 Config 表，ModuleScript 热更注意 `:Clone()`）。\n"
            f"2. 严禁只输出口头设计计划不写代码；{verify_hint}\n"
            "3. 仅遇大系统方向或接口分歧时调 `ask_user`。"
            + pace_note
        )
    if dom == "animation_vfx":
        return (
            f"本阶段执行铁律（预算 {st_steps} 步 · 骨骼动作与特效阶段）：\n"
            "1. 直接落地真实骨架/动画关键帧/粒子 VFX 改动，将判定点绑至 `KeyframeMarker`、临时特效接对象池/`Debris`、调参收口 Config。\n"
            "2. 验收阶段必调 `studio_capture_motion_preview(dual_angle=True)` 输出双机位 8 帧 WebP + 2×4 分解条图（离线 Blender 亦必出多帧分解图，严禁静图或 `.html` 上画布）。"
            + pace_note
        )
    return (
        f"本阶段执行铁律（预算 {st_steps} 步）：\n"
        "1. 禁止重复读取 AGENTS.md 等静态规则文档；合并探测与写入步骤直接落地实际改动，严禁仅口头承诺「我会做…」。\n"
        "2. 改动完成后按所属工种运行对应专项质检与实机验收，并在末尾给出简洁的验证结果摘要。"
        + pace_note
    )


def build_domain_workflow_prompt(
    domain_info: dict[str, Any],
    *,
    user_text: str = "",
    model_name: str = "",
    effort: str = "",
    strength_profile: dict[str, Any] | None = None,
    compact_cards: bool = True,
) -> str:
    """Build dynamic per-turn workflow directive + model-strength-adapted playbooks."""
    if domain_info.get("skipWorkflowPrompt") and not domain_info.get("domainLocked"):
        return ""
    dom = str(domain_info.get("domain") or "gameplay_system")
    meta = DOMAIN_BY_ID.get(dom) or DOMAIN_BY_ID["gameplay_system"]
    sub = str(domain_info.get("subTrack") or _resolve_sub_track(dom, user_text))
    profile = strength_profile or resolve_model_strength_profile(model_name, dom, effort=effort)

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

    entry_mode = str(domain_info.get("creationEntryMode") or classify_creation_entry_mode(user_text, dom))
    entry_hints = {
        "concept_first": "效果图先行（可选，拍板后再建图/建模）",
        "direct_3d_map": "免示意图直出 3D 地图（已跳过 Stage 0 硬门禁，直接出可看可改 3D 初版场景）",
        "standalone_prop_asset": "单件部件独立切入（可先独立做单件 3D，完成后用 `creation_flow_action(action='promote_to_map')` 入库并投放/撒播进地图）",
        "standalone_character": "角色/生物独立切入（独立建模型与挂点，可随时入库并投放任意地图）",
        "local_refinement": "地图局部精修（用 `creation_flow_action(action='extract_from_map')` 拉进工作台精修，再用 `writeback_to_map` 原位写回）",
    }
    lines: list[str] = [
        f"=== 【本轮智能工作流路由：{meta['icon']} {meta['label']}（{dom}{('/' + sub) if sub else ''}）】 ===",
        f"- 路由说明：{domain_info.get('reason') or meta['desc']}",
        f"- 非强制线性创作流入口（`{entry_mode}`）：{entry_hints.get(entry_mode, '')}",
        f"- 工种边界铁律：{boundary_notes.get(dom, meta['desc'])}",
        format_tool_calling_directive(profile, dom),
    ]
    if meta.get("preferredTools"):
        lines.append("- 本工作流优先工具链：" + " → ".join(f"`{t}`" for t in meta["preferredTools"]))
    sec = domain_info.get("secondaryDomains") or []
    if sec:
        sec_lbls = [f"{DOMAIN_BY_ID[d]['icon']}{DOMAIN_BY_ID[d]['shortLabel']}" for d in sec if d in DOMAIN_BY_ID]
        if sec_lbls:
            lines.append(f"- 伴随关联工种：{'、'.join(sec_lbls)}（主次分明，先守住主工种门禁再衔接）")
    neg_constraints = domain_info.get("negativeConstraints") or extract_negative_constraints(user_text)
    if neg_constraints:
        lines.append(f"- 本轮明确排除项（严禁触碰或附带生成）：{'；'.join(neg_constraints)}")

    playbook_files = list(meta.get("playbookFiles") or [])
    selected_subtopics = select_turn_subtopic_skills(dom, sub, user_text, max_total=3)
    modeling_subtopics = selected_subtopics["modeling"]
    if modeling_subtopics:
        lines.append(
            "- 本轮精准挂载专项建模 Skill："
            + "、".join(f"{s['label']}（`{s['file']}`）" for s in modeling_subtopics)
        )
        for s in modeling_subtopics:
            playbook_files.append(s["file"])
    level_design_subtopics = selected_subtopics["level_design"]
    if level_design_subtopics:
        lines.append(
            "- 本轮精准挂载专项关卡 Skill："
            + "、".join(f"{s['label']}（`{s['file']}`）" for s in level_design_subtopics)
        )
        for s in level_design_subtopics:
            playbook_files.append(s["file"])
    lighting_subtopics = selected_subtopics["lighting_atmosphere"]
    if lighting_subtopics:
        lines.append(
            "- 本轮精准挂载专项光影氛围 Skill："
            + "、".join(f"{s['label']}（`{s['file']}`）" for s in lighting_subtopics)
        )
        for s in lighting_subtopics:
            playbook_files.append(s["file"])
    gameplay_subtopics = selected_subtopics["gameplay"]
    if gameplay_subtopics:
        lines.append(
            "- 本轮精准挂载专项玩法 Skill："
            + "、".join(f"{s['label']}（`{s['file']}`）" for s in gameplay_subtopics)
        )
        for s in gameplay_subtopics:
            playbook_files.append(s["file"])
    animation_vfx_subtopics = selected_subtopics["animation_vfx"]
    if animation_vfx_subtopics:
        lines.append(
            "- 本轮精准挂载专项动作特效 Skill："
            + "、".join(f"{s['label']}（`{s['file']}`）" for s in animation_vfx_subtopics)
        )
        for s in animation_vfx_subtopics:
            playbook_files.append(s["file"])
    ui_hud_subtopics = selected_subtopics["ui_hud"]
    if ui_hud_subtopics:
        lines.append(
            "- 本轮精准挂载专项 UI/UX Skill："
            + "、".join(f"{s['label']}（`{s['file']}`）" for s in ui_hud_subtopics)
        )
        for s in ui_hud_subtopics:
            playbook_files.append(s["file"])
    audio_subtopics = selected_subtopics["audio"]
    if audio_subtopics:
        lines.append(
            "- 本轮精准挂载专项音频 Skill："
            + "、".join(f"{s['label']}（`{s['file']}`）" for s in audio_subtopics)
        )
        for s in audio_subtopics:
            playbook_files.append(s["file"])
    if _AUDIO_CAMERA_FEEL_RE.search(_strip_negated_clauses(user_text or "")):
        playbook_files.append("audio_camera_feel_experience.md")

    subtopic_file_to_id: dict[str, str] = {}
    for _cname, _items in selected_subtopics.items():
        for _it in _items:
            subtopic_file_to_id[_it["file"]] = _it["id"]

    from .knowledge import build_compact_skill_card

    tier = str(profile.get("tier") or "S3")
    seen_files: set[str] = set()
    for fname in playbook_files:
        if fname in seen_files:
            continue
        seen_files.add(fname)
        txt = _read_knowledge_file(fname)
        if not txt:
            continue
        if compact_cards and fname in subtopic_file_to_id:
            txt = build_compact_skill_card(
                txt,
                skill_id=subtopic_file_to_id[fname],
                tier=tier,
            )
        else:
            txt = adapt_skill_markdown_for_strength(txt, profile)
        if txt:
            lines.append("")
            lines.append(txt)

    return "\n".join(lines)


def compute_workflow_routing_telemetry(
    domain_info: dict[str, Any],
    *,
    user_text: str = "",
    prompt_text: str = "",
    compact_cards: bool = True,
) -> dict[str, Any]:
    """Compute structured routing & token telemetry for wf_meta and ModelExperienceLedger."""
    from .knowledge import estimate_tokens

    dom = str(domain_info.get("domain") or "gameplay_system")
    sub = str(domain_info.get("subTrack") or _resolve_sub_track(dom, user_text))
    selected = select_turn_subtopic_skills(dom, sub, user_text, max_total=3)
    skill_ids: list[str] = []
    skill_clusters: list[str] = []
    for cname, items in selected.items():
        for it in items:
            skill_ids.append(it["id"])
            if cname not in skill_clusters:
                skill_clusters.append(cname)
    return {
        "skillIds": skill_ids,
        "skillClusters": skill_clusters,
        "skillMode": "compact_card" if compact_cards else "full_markdown",
        "experienceTokens": estimate_tokens(prompt_text),
        "negativeConstraints": domain_info.get("negativeConstraints") or extract_negative_constraints(user_text),
    }
