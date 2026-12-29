"""Stable model-facing tool layers. The full live registry still owns authorization."""
import json
import os

CORE = frozenset({
    "project.list","project.read","project.read_range","project.search","project.create","project.patch",
    "tools.describe","operation.history","operation.undo","skills.search","skills.read","session.history",
})
PLATFORM = {
    "web": ("web.status","web.build","web.verify"),
    "roblox": ("scene.overview","scene.capture","scene.inspect","scene.patch"),
    "mini_wx": ("mini.check_portable","mini.export","mini.inspect_target"),
    "mini_tt": ("mini.check_portable","mini.export","mini.inspect_target"),
}
INDEX = {
    "cloud":"云端素材", "effect":"特效时间线", "entity":"实体属性", "evidence":"截图对比",
    "map":"地图区域与布置", "material":"材质", "media":"媒体检查", "memory":"项目记忆",
    "mesh":"网格建模", "mini":"小游戏导出", "model":"模型草稿", "operation":"历史与恢复",
    "playtest":"运行与输出", "project":"文件与暂存", "reference":"参考资源", "scene":"场景定位与编辑",
    "script":"脚本检查与同步", "skills":"经验", "sprite2d":"精灵、图集与瓦片", "stage":"工作台",
    "task":"多步任务", "vfx":"实机特效", "web":"网页预览与交互",
}
ALIASES = {"sprite2d":"sprite"}
# These two signatures describe the native wire only. Decode them before ToolBridge
# classifies calls, so a wrapped write cannot masquerade as a read or run in parallel.
WIRE = {
    "tools.load": "{domain:string} get currently permitted tools for a domain",
    "tools.call": "{tool:string,argsJson:string} run a loaded dotted tool with a JSON-encoded argument object",
}


def enabled(ctx):
    return ctx.get("deferredTools", os.getenv("GAMECRAFT_DEFERRED_TOOLS","1")) not in (False,"0","false","off")


def core_names(ctx):
    return CORE.union(PLATFORM.get(ctx.get("engineKind") or "roblox", ()))


def domain_index(names, *, native):
    groups = {name.partition(".")[0] for name in names}
    entries = [key+"="+desc for key,desc in INDEX.items() if ALIASES.get(key,key) in groups]
    how = ("tools.load(domain) → tools.call(tool,argsJson)" if native else
           "tools.describe(domain) → call returned dotted tool directly")
    return how + " | " + " ".join(entries)


def decode_call(name, args, loaded):
    if name == "tools.load":
        if set(args) != {"domain"} or not isinstance(args["domain"],str) or not args["domain"].strip():
            raise ValueError("Expected a tool domain")
        return "tools.describe", args
    if name != "tools.call":
        return name, args
    target = args.get("tool")
    if not isinstance(target,str) or target not in loaded or target in WIRE:
        raise ValueError("Tool must be loaded before calling")
    raw = args.get("argsJson")
    if not isinstance(raw,str) or not isinstance(parsed := json.loads(raw),dict):
        raise ValueError("Expected JSON object")
    return target, parsed
