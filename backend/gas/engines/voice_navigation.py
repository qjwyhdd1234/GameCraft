"""Local, whole-utterance navigation. No generation, device or project mutations."""
import re
import unicodedata

_COMMAND = re.compile(
    r"(?:请|麻烦)?(?:帮我|给我|替我|带我)?(?:专门|直接|先|再)?"
    r"(打开|开启|展开|进入|切换到|切到|切换|回到|切回|显示|查看|看看|看下|调出|前往|去|关闭|关掉|收起|隐藏|退出)"
    r"(?:一下)?(?:那个|这个)?(.+?)(?:页面|界面|页)?(?:吧|一下|看看|好吗)?[。.!?]*"
)

_CREATOR = {
    "entity": ("实体角色配置器", "实体", "实体编辑器", "实体配置器", "角色配置器", "角色数据配置器", "实体数据编辑器", "角色编辑器", "角色属性", "角色数据", "属性编辑器"),
    "map": ("创作", "地图", "地图编辑", "地图编辑器", "地图编辑页面", "地图工作台", "地图编辑工具", "mapeditor", "地图与素材库", "地图素材库"),
    "playable": ("可玩样板", "可玩样板与手感", "可玩手感", "手感调试"),
    "workbench": ("建模", "建模画面", "建模编辑", "建模编辑器", "建模工具", "3d建模", "资产建模", "模型编辑", "模型编辑器", "建模与分层特效", "建模特效", "资产与特效"),
    "vfx": ("特效", "特效画面", "特效编辑", "特效编辑器", "分层特效", "特效工作台", "粒子特效", "粒子编辑器"),
    "multi": ("多引擎", "多引擎适配"),
    "m4": ("m4", "m4创意卡", "m4创意卡与构筑", "创意卡"),
}
_SETTINGS = {
    "models": ("模型", "模型与通道", "模型通道", "模型管理"),
    "voice": ("语音", "实时语音", "语音与多key池", "语音引擎", "语音配置"),
    "knowledge": ("知识", "知识库", "经验库", "ai经验库"),
    "viewport": ("视口", "3d视口", "视口与视觉", "3d视口与视觉", "视觉", "画面"),
    "toolchain": ("工具链", "3d引擎与工具链", "引擎与工具链"),
    "workflow": ("工作流", "工作流与自动化", "自动化", "通用"),
    "workspaces": ("工作区", "工作区项目", "项目", "项目管理"),
    "system": ("系统", "外观", "网络", "代理", "更新", "外观、网络与更新", "外观网络与更新"),
    "shortcuts": ("快捷键", "快捷键列表"),
}
_PANELS = {
    "voice_panel": ("灵动岛", "语音面板", "灵动岛语音", "灵动岛语音面板", "灵动岛的语音面板", "语音控制面板"),
    "sidebar": ("侧边栏", "侧栏", "历史列表", "会话列表", "会话侧栏", "项目会话", "项目与会话", "项目会话列表", "会话"),
    "settings": ("设置", "工作台设置", "偏好设置", "设置面板", "配置"),
    "evolution": ("进化控制台", "自进化窗口", "自进化界面", "自进化控制台", "自进化", "进化面板"),
    "map_wizard": ("地图向导", "地图生成向导", "地图构建向导"),
    "command_palette": ("命令面板", "命令菜单"),
}
_DRAWERS = {
    "builds": ("构建", "构建清单", "构建列表", "构建面板", "构建与文件"),
    "files": ("文件", "项目文件", "文件列表", "文件面板", "文件树", "文件浏览器"),
    "diff": ("diff", "代码差异", "文件差异", "变更", "改动", "差异"),
    "workflow": ("运行", "运行记忆", "运行记录", "运行面板"),
}
_VIEWS = {
    "spatial": ("画面", "实机", "实机画面", "实时画面", "实机视口", "视口", "3d视口", "空间画布"),
    "design": ("画板", "设计画板", "创作画板", "灵感画板", "白板", "画布", "设计画布", "设计", "设计图", "canvas"),
    "assets": ("资产", "资产库", "素材库", "3d资产", "模型库", "资产画布", "资产画板"),
    "tuner": ("调参台", "实时调参台", "实时调参"),
}



VOICE_UI_ACTIONS = {"get_state", "ui.set_theme", "ui.set_layout", "ui.open_settings_tab", "ui.navigate",
                    "ui.toggle_panel", "ui.workbench_action", "ui.set_left_view", "ui.switch_project",
                    "ui.switch_session", "ui.replay_onboarding", "ui.onboarding_step", "ui.onboarding_next",
                    "ui.onboarding_finish", "ui.replay_splash"}
VOICE_VIEW_ACTIONS = {
    "camera", "wireframe", "sockets", "split_live", "manual_panels", "manual_cmd",
    "vfx_play", "vfx_speed", "vfx_backdrop", "vfx_on_prop", "model_select_part",
    "entity_jump", "load_studio_target",
    "gizmo", "model_add_part", "model_prop_preset", "model_palette",
    "model_ground_snap", "model_duplicate_part", "model_mirror_part",
    "model_undo", "model_redo", "model_add_socket",
}
VOICE_CONTENT_PREVIEW_ACTIONS = {
    "model_add_part", "model_prop_preset", "model_palette",
    "model_ground_snap", "model_duplicate_part", "model_mirror_part",
    "model_add_socket",
}
VOICE_GUARDED_WORKBENCH_ACTIONS = {
    "model_undo", "model_redo", "load_studio_target",
}
VOICE_MUTATING_WORKBENCH_ACTIONS = VOICE_CONTENT_PREVIEW_ACTIONS | VOICE_GUARDED_WORKBENCH_ACTIONS
VOICE_PURE_VIEW_ACTIONS = VOICE_VIEW_ACTIONS - VOICE_MUTATING_WORKBENCH_ACTIONS
CONTENT_REQUEST = re.compile(r"代码|脚本|编程|逻辑|修复|重构|编写|写回|应用到实机|替换回实机|改造|创建|生成|添加|新增|删除|重做|细化|制作|建造|修改|改成|改为|调整|调到|调成|变成|变大|变小|放大一点|缩小一点|树冠|树干|树枝|这棵|移速|跳跃高度|血量|模型变|模型染色|重置大小|重置缩放|变出|调为|设为|加快|加密|降低|提高|火星|焰心|烟雾层|移动速度|生命上限")

_HARD_AGENT_GUARD = re.compile(
    r"代码|脚本|编程|逻辑|修复|重构|编写|写回|应用到实机|替换回实机|树冠|树干|树枝|这棵|移速|跳跃高度|血量|火星|焰心|烟雾层|移动速度|生命上限|studio"
)
_LOCAL_NEGATION = re.compile(r"别|不要|不用|不想|禁止|严禁|不准")
_INTERROGATIVE_RE = re.compile(r"(?:怎么|如何|为什么|为何|能否|能不能|可不可以|是否|[？?]|吗$)")
_LOCAL_COMPOUND_OR_CONSTRAINT = re.compile(
    r"然后|接着|再把|并且|同时|并把|并改|并调|并[加放做建切挪涂删清]|"
    r"顺便|顺手|顺道|再[加放做建改调挪涂切]|把它|以及|(?<![一-龥])并(?=[加放做建改调挪涂把])|"
    r"改成|改为|调成|调为|变为|变成|染成|"
    r"保留|不变|别动|不要动|别改|不要改|锁定|清空|重置|删除全部|全部删除|除了|但是|不过|"
    r"[，,；;。！!？?（(）)\n]"
)
_LOCAL_PREFIX_RE = re.compile(r"^(?:麻烦|请|帮我|给我|替我|先)+")
_LOCAL_SUFFIX_RE = re.compile(r"(?:吧|一下|下|啊|呢|呀|了)+$")
_LOCAL_VERB_PREFIX_RE = re.compile(r"^(?:切到|切换到|切为|设为|打开|开启|调成|换成)")

_MODEL_LOCAL_EXACT = (
    # 3D Gizmo modes (deterministic local preview manipulation)
    (("移动操柄", "平移操柄", "切到移动", "移动模式"), {"action": "gizmo", "mode": "translate"}),
    (("旋转操柄", "切到旋转", "旋转模式"), {"action": "gizmo", "mode": "rotate"}),
    (("缩放操柄", "切到缩放", "缩放模式"), {"action": "gizmo", "mode": "scale"}),
    (("关闭操柄", "隐藏操柄", "取消操柄", "退出操柄"), {"action": "gizmo", "mode": "off"}),
    # Non-tree parametric prop presets (reversible local stage templates)
    (("营地木屋", "来个木屋", "生成木屋", "建个木屋", "木屋预设"), {"action": "model_prop_preset", "preset": "cabin"}),
    (("木栅栏", "栅栏预设", "生成栅栏", "来排栅栏"), {"action": "model_prop_preset", "preset": "fence"}),
    (("营地篝火", "来个篝火", "生成篝火", "篝火预设"), {"action": "model_prop_preset", "preset": "campfire"}),
    (("铁艺路灯", "生成路灯", "来个路灯", "路灯预设"), {"action": "model_prop_preset", "preset": "streetlamp"}),
    (("岩石堆", "石头堆", "生成岩石", "来堆石头", "岩石预设"), {"action": "model_prop_preset", "preset": "boulder"}),
    # One-click color palettes (reversible local preview recolor)
    (("写实营地配色", "营地配色", "换成营地色"), {"action": "model_palette", "palette": "camp_warm"}),
    (("魔法森林配色", "魔幻森林配色", "魔法配色"), {"action": "model_palette", "palette": "magic_forest"}),
    (("赛博霓虹配色", "赛博配色", "霓虹配色"), {"action": "model_palette", "palette": "cyber_neon"}),
    (("雪原遗迹配色", "雪原配色", "冰原配色"), {"action": "model_palette", "palette": "snow_ruin"}),
    # Direct modeling primitive creation & helpers (all backed by 30-step undo stack)
    (("加个方块", "新增方块", "添加方块", "来个方块"), {"action": "model_add_part", "shape": "block"}),
    (("加个球体", "加个球", "新增球体", "添加球体", "来个球"), {"action": "model_add_part", "shape": "ball"}),
    (("加个圆柱", "新增圆柱", "添加圆柱", "来个圆柱"), {"action": "model_add_part", "shape": "cylinder"}),
    (("加个圆锥", "新增圆锥", "添加圆锥", "来个圆锥"), {"action": "model_add_part", "shape": "cone"}),
    (("加个楔形", "加个斜坡", "新增楔形", "添加楔形", "来个斜坡"), {"action": "model_add_part", "shape": "wedge"}),
    (("部件贴地", "模型贴地", "贴地对齐", "落到地面"), {"action": "model_ground_snap"}),
    (("复制当前部件", "复制部件", "复制这个部件"), {"action": "model_duplicate_part"}),
    (("x轴镜像", "镜像当前部件", "镜像部件", "左右镜像"), {"action": "model_mirror_part"}),
    (("加个挂点", "新增挂点", "添加挂点"), {"action": "model_add_socket"}),
    (("撤销建模", "撤销上一步建模", "建模撤销"), {"action": "model_undo"}),
    (("重做建模", "重做上一步建模", "建模重做"), {"action": "model_redo"}),
)

_WB_EXACT = (
    (("顶视", "俯视", "从上看"), {"action": "camera", "preset": "top"}),
    (("前视", "正面看", "正视"), {"action": "camera", "preset": "front"}),
    (("侧视", "侧面看"), {"action": "camera", "preset": "side"}),
    (("透视", "默认视角", "复位视角", "重置视角"), {"action": "camera", "preset": "persp"}),
    (("适配视角", "居中适配", "聚焦模型", "适配模型"), {"action": "camera", "preset": "fit"}),
    (("暂停特效", "停止特效", "特效暂停"), {"action": "vfx_play", "value": False}),
    (("播放特效", "继续特效", "特效播放"), {"action": "vfx_play", "value": True}),
    (("慢放", "0.5倍速", "半速"), {"action": "vfx_speed", "value": 0.5}),
    (("二倍速", "2倍速", "快放"), {"action": "vfx_speed", "value": 2}),
    (("正常速度", "原速", "1倍速"), {"action": "vfx_speed", "value": 1}),
    (("暗夜背景", "夜景背景", "切到暗夜", "暗夜环境"), {"action": "vfx_backdrop", "value": "night"}),
    (("黄昏背景", "切到黄昏", "黄昏环境"), {"action": "vfx_backdrop", "value": "dusk"}),
    (("白天背景", "切到白天", "白天环境"), {"action": "vfx_backdrop", "value": "day"}),
    (("孤立看特效", "单独看特效"), {"action": "vfx_on_prop", "value": False}),
    (("挂在模型上看", "挂到模型上看", "挂在模型上"), {"action": "vfx_on_prop", "value": True}),
    (("试跳", "测试跳跃", "跳一下"), {"action": "entity_jump"}),
)


def _normalize_single_utterance(raw_u: str) -> str | None:
    stripped = (raw_u or "").strip()
    if not stripped:
        return None
    core = re.sub(r"[。.!?！？]+$", "", stripped).strip()
    if not core:
        return None
    if re.search(r"[\s\n]+", core):
        return None
    if _INTERROGATIVE_RE.search(stripped) or _LOCAL_NEGATION.search(core) or _LOCAL_COMPOUND_OR_CONSTRAINT.search(core):
        return None
    return core


def _exact_lookup(core: str, table: tuple[tuple[tuple[str, ...], dict], ...], *, strip_view_suffix: bool = False) -> dict | None:
    candidates = [core]
    c1 = _LOCAL_PREFIX_RE.sub("", core).strip()
    c2 = _LOCAL_SUFFIX_RE.sub("", c1).strip()
    for c in (c1, c2):
        if c and c not in candidates:
            candidates.append(c)
        cv = _LOCAL_VERB_PREFIX_RE.sub("", c).strip()
        if cv and cv not in candidates:
            candidates.append(cv)
        if strip_view_suffix:
            for base in list(candidates):
                b2 = re.sub(r"(?:视角|模式|图)$", "", base).strip()
                if b2 and b2 not in candidates:
                    candidates.append(b2)
    for keys, payload in table:
        if any(cand in keys for cand in candidates):
            return dict(payload)
    return None


_WB_TOGGLE_RE = re.compile(
    r"^(?:麻烦|请|帮我|给我|替我|先)*"
    r"(打开|开启|显示|展开|切到|切换到|关闭|关掉|隐藏|收起|退出|取消)?"
    r"(?:一下)?"
    r"(线框|挂点|实机对比|分屏对比|对比实机|手动面板|手动指令|指令栏|文字指令)"
    r"(?:模式|面板|显示|栏)?(?:吧|一下|下|啊|呢|呀|了)*$"
)


def _match_local_modeling_preview(u: str) -> tuple[str, dict] | None:
    u_core = _normalize_single_utterance(u)
    if not u_core or _HARD_AGENT_GUARD.search(u_core):
        return None
    payload = _exact_lookup(u_core, _MODEL_LOCAL_EXACT)
    if payload:
        return "ui.workbench_action", payload
    return None


def match_workbench_action(u: str) -> tuple[str, dict] | None:
    u_core = _normalize_single_utterance(u)
    if not u_core:
        return None
    local_hit = _match_local_modeling_preview(u_core)
    if local_hit:
        return local_hit
    if CONTENT_REQUEST.search(u_core):
        return None
    payload = _exact_lookup(u_core, _WB_EXACT, strip_view_suffix=True)
    if payload:
        return "ui.workbench_action", payload
    tm = _WB_TOGGLE_RE.fullmatch(u_core)
    if tm:
        verb, target = tm.groups()
        off = verb in ("关闭", "关掉", "隐藏", "收起", "退出", "取消")
        if target == "线框":
            return "ui.workbench_action", {"action": "wireframe", "value": not off}
        if target == "挂点":
            return "ui.workbench_action", {"action": "sockets", "value": not off}
        if target in ("实机对比", "分屏对比", "对比实机"):
            return "ui.workbench_action", {"action": "split_live", "value": not off}
        if target == "手动面板":
            return "ui.workbench_action", {"action": "manual_panels", "value": not off}
        if target in ("手动指令", "指令栏", "文字指令"):
            return "ui.workbench_action", {"action": "manual_cmd", "value": not off}
    return None


def match_navigation(text: str) -> tuple[str, dict] | None:
    raw_norm = unicodedata.normalize("NFKC", (text or "").strip()).lower()
    wb_hit = match_workbench_action(raw_norm)
    if wb_hit:
        return wb_hit
    utterance = re.sub(r"\s+", "", raw_norm)
    if _INTERROGATIVE_RE.search(raw_norm) or _LOCAL_COMPOUND_OR_CONSTRAINT.search(re.sub(r"[。.!?！？]+$", "", raw_norm)):
        return None
    match = _COMMAND.fullmatch(utterance)
    if not match:
        return None
    verb, raw_target = match.groups()
    opening = verb not in ("关闭", "关掉", "收起", "隐藏", "退出")
    stripped = re.sub(r"(?:画面|视图|窗口|面板|标签|模式)$", "", raw_target)
    cands = [raw_target] + ([stripped] if stripped and stripped != raw_target else [])
    for target in cands:
        for panel, names in _PANELS.items():
            if target in names:
                return "ui.toggle_panel", {"panel": panel, "open": opening}
        for tab, names in _CREATOR.items():
            if target.removesuffix("工作台") in names and target != "创作":
                return "ui.toggle_panel", {"panel": "creator_workbench", "open": opening, "tab": tab}
        for tab, names in _DRAWERS.items():
            if target in names:
                return "ui.toggle_panel", {"panel": "drawer", "open": opening, "tab": tab}
        if target in ("网页伴侣", "gemini网页", "gemini网页伴侣"):
            return "ui.set_left_view", {"mode": "gemini_web" if opening else "unified"}
    if not opening:
        return None
    for target in cands:
        if target in ("统一对话", "主对话", "对话", "聊天"):
            return "ui.set_left_view", {"mode": "unified"}
        for tab, names in _VIEWS.items():
            if target in names:
                return "ui.navigate", {"tab": tab}
    target = raw_target
    # Bare “打开语音” is not a request to navigate, and must never toggle the mic.
    section = re.sub(r"^设置(?:里|中)?的?|设置$", "", target)
    if section == target and target in ("语音", "实时语音", "项目", "代理", "更新"):
        return None
    for tab, names in _SETTINGS.items():
        if section in names:
            return "ui.open_settings_tab", {"tab": tab}
    return None
