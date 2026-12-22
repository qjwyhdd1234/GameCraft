"""Tools registered by capability. No object noun or model name selects a handler."""

from ..knowledge import search_skills, load_skill_section
from . import project, editors

READS = frozenset(
    (
        "scene.inspect",
        "scene.overview",
        "stage.read",
        "model.inspect",
        "model.list",
        "project.list",
        "project.read",
        "project.check",
        "skills.search",
        "skills.read",
        "tools.describe",
    )
)
LABELS = {
    "scene.inspect": "读取实机对象",
    "scene.create": "创建并回读实机模型",
    "scene.patch": "修改并回读实机部件",
    "model.create": "生成模型草稿",
    "model.patch": "精修模型",
    "stage.read": "读取编辑器",
    "stage.edit": "更新并核对画布",
    "project.read": "读取项目文件",
    "project.create": "创建并校验文件",
    "project.patch": "应用并校验文件差异",
}


def registry(ctx):
    from .intake import read_only

    modules = [project]
    if not ctx["worker"]:
        modules.append(editors)
    if ctx["allowStudio"] and ctx.get("studioId"):
        from . import scene

        modules.append(scene)
    tools = {
        n: (desc, mod.invoke)
        for mod in modules
        for n, desc in mod.SCHEMAS.items()
        if not n.endswith(".undo") and (not read_only(ctx) or n in READS)
    }
    tools.update(
        {
            "skills.search": ("{query:string} search expert knowledge", knowledge),
            "skills.read": ("{id:string} read expert knowledge", knowledge),
        }
    )
    return tools


async def knowledge(agent, name, args, ctx):
    if name == "skills.search":
        data = search_skills(str(args["query"]), limit=4)
    else:
        data = load_skill_section(str(args["id"]), max_chars=3000)
    return {"ok": True, "verified": True, "mutated": False, "data": data, "summary": "已读取相关知识"}
