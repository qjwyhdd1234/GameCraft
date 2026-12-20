"""Local, whole-utterance navigation. No generation, device or project mutations."""
import re
import unicodedata

_COMMAND = re.compile(
    r"(?:请|麻烦)?(?:帮我|给我|替我|带我)?"
    r"(打开|开启|展开|进入|切换到|切到|切换|回到|切回|显示|查看|看看|看下|调出|前往|去|关闭|关掉|收起|隐藏|退出)"
    r"(?:一下)?(.+?)(?:页面|界面|页)?(?:吧|一下|好吗)?[。.!?]*"
)

_CREATOR = {
    "entity": ("实体", "实体编辑器", "实体配置器", "角色配置器", "角色数据配置器", "实体数据编辑器", "角色编辑器", "角色属性", "角色数据", "属性编辑器"),
    "map": ("创作", "地图", "地图编辑", "地图编辑器", "地图编辑页面", "地图工作台", "地图编辑工具", "mapeditor", "地图与素材库", "地图素材库"),
    "playable": ("可玩样板", "可玩样板与手感", "可玩手感", "手感调试"),
    "workbench": ("建模", "建模与分层特效", "建模特效", "分层特效", "特效"),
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
    "design": ("画布", "设计画布", "设计", "设计图"),
    "assets": ("资产", "资产库", "素材库", "3d资产", "模型库", "资产画布"),
    "tuner": ("调参台", "实时调参台", "实时调参"),
}


def match_navigation(text: str) -> tuple[str, dict] | None:
    utterance = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or "").lower())
    match = _COMMAND.fullmatch(utterance)
    if not match:
        return None
    verb, target = match.groups()
    opening = verb not in ("关闭", "关掉", "收起", "隐藏", "退出")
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
    if target in ("统一对话", "主对话", "对话", "聊天"):
        return "ui.set_left_view", {"mode": "unified"}
    for tab, names in _VIEWS.items():
        if target in names:
            return "ui.navigate", {"tab": tab}
    # Bare “打开语音” is not a request to navigate, and must never toggle the mic.
    section = re.sub(r"^设置(?:里|中)?的?|设置$", "", target)
    if section == target and target in ("语音", "实时语音", "项目", "代理", "更新"):
        return None
    for tab, names in _SETTINGS.items():
        if section in names:
            return "ui.open_settings_tab", {"tab": tab}
    return None
