"""Route single-object creation to the editor Agent. Geometry comes only from its replies."""
from __future__ import annotations

import copy
import json
import re


_OTHER = re.compile(r"写实|高模|精雕|pbr|blender|gl[bt]|贴图|烘焙|导出|脚本|代码|系统|技能|学习模型|语言模型|训练模型|数据模型|采集|可交互|点击|掉落|拾取|游戏|菜单|界面|UI|地图|实机|场景|投放|放到|studio|动画|特效|角色|[?？]", re.I)
_REQUEST = re.compile(
    r"(?:请|麻烦)?你?(?:先|再)?(?:直接|快速)?(?:给我|帮我|为我)?(?:先|再)?(?:直接|快速)?"
    r"(?:制作|创建|新建|生成|建模|搭建|做|造|建|捏|来|出)(?:一下)?(?:给我)?"
    r"(?:一?[个棵颗块座栋盏把张堆段根]|一)?(?:简单的?|基础的?|普通的?)?(?:3d)?"
    r"(?P<subject>.+?)(?:的?(?:3d)?(?:模型|建模|白模|草稿|预览))?(?:吧|就行|即可)?[。.!！]?", re.I)
_OBJECT = re.compile(r"树木?|红枫|垂柳|石头堆?|石块|岩石堆?|巨石|山石|木屋|路灯|栅栏|篝火|营火|木箱子?|木桶|桌子|木桌|椅子|木椅")


def model_subject(text: str) -> str | None:
    text = re.sub(r"\s+", "", text or "")
    # These qualifiers never enable a separate generation path.
    text = re.sub(r"(?:不要|不用|别用|禁止|不使用|不要用|无需|使用|套用|用)?(?:现成的?)?(?:预设|模板|preset)", "", text, flags=re.I).strip("，,。 ")
    if len(text) > 100 or _OTHER.search(text) or re.search(r"不要|别做|禁止|不做|[两二三四五六七八九多2-9][个棵块张]|然后|并且|并|以及|[，,；;、]", text):
        return None
    match = _REQUEST.fullmatch(text)
    if not match:
        return text if _OBJECT.fullmatch(text) else None
    subject = match["subject"]
    if len(subject) > 32 or re.search(r"和|再|怎么|如何|修改|改成|换成|一堆树", subject):
        return None
    if re.search(r"模型|建模|白模", text) or re.fullmatch(r".{0,14}(?:" + _OBJECT.pattern + ")", subject):
        return subject
    return None


def editing_model(text, context):
    return bool(context.get("parts") and not context.get("targetObjectId") and not _OTHER.search(text)
                and not re.search(r"撤销|恢复|怎么|如何|能否|不需要|不要改成", text)
                and re.search(r"配色|改成|改为|改一下|改回|变粗|变细|变高|变大|变小|再高|再大|再小|再宽|再粗|再细|改[大少小高低宽窄粗细长短]|修改|调整|调[成高低大小亮暗]|换成|变成|放大|缩小|加粗|加高|细化|精修|增加|加上|添加|删掉|移除|改颜色|改[红白绿蓝黑黄]", text))


_RULES = (
    '按用户原话独立设计原创的可编辑 3D 几何，禁止套用预设。Y 向上，地面 y=0，部件坐标为中心，注意比例、衔接和可见性。'
    '只输出本阶段的 JSON {"edits":[...]}。新增部件必须含 index:"new"、唯一 name、shape (block/ball/cylinder/cone/wedge)、'
    'pos 和 size (正尺寸) 三维数组、color (#RRGGBB)，可选 rot (弧度三维数组)、transparency (0 到 1)。'
    '修改只给原数字 index (从 0 起)、对应原 name 和变化字段。删除只给 index、name、remove:true。每个旧部件每轮至多改一次。'
    '保留未要求改动的部件，指代不明确返回 {"error":"原因"}。不要输出说明或代码。'
)


def streamed_additions(text):
    """Only expose complete, validated additions. Patches require the entire response."""
    start = re.match(r'^\s*(?:```(?:json)?\s*)?\{\s*"edits"\s*:\s*\[\s*', text, re.I)
    if not start:
        return []
    decoder = json.JSONDecoder()
    entries = []
    pos = start.end()
    while len(entries) < 256:
        try:
            entry, pos = decoder.raw_decode(text, pos)
        except ValueError:
            break
        if not isinstance(entry, dict) or entry.get("index") != "new":
            break
        entries.append(entry)
        separator = re.match(r"\s*,\s*", text[pos:])
        if not separator:
            break
        pos += separator.end()
    return entries


async def build_parts(*, instruction, context, editing, plan, publish, drain, interrupted):
    """Retired legacy entry. Only the host runtime may commit a model decision."""
    raise RuntimeError("旧执行入口已停用，请通过 AgentOrchestrator.run_turn 提交。")


def _geometry_sig(parts):
    sig = []
    for p in parts or []:
        if not isinstance(p, dict):
            continue
        sig.append((
            str(p.get("name") or ""),
            str(p.get("shape") or "block").lower(),
            tuple(round(float(x), 6) for x in (p.get("pos") or (0.0, 0.0, 0.0))),
            tuple(round(float(x), 6) for x in (p.get("size") or (1.0, 1.0, 1.0))),
            tuple(round(float(x), 6) for x in (p.get("rot") or (0.0, 0.0, 0.0))),
        ))
    return sig


def invalidate_mesh_source_if_geometry_changed(mesh_source, origin_parts, new_parts, *, parent_draft_id="", parent_version_id=""):
    """Return a fresh meshSource copy, invalidating stale GLB refs when geometry changed."""
    if not isinstance(mesh_source, dict):
        return None
    ms = copy.deepcopy(mesh_source)
    try:
        changed = _geometry_sig(origin_parts) != _geometry_sig(new_parts)
    except (TypeError, ValueError):
        changed = True
    if not changed:
        return ms
    sup_path = str(ms.get("glbPath") or ms.get("supersededGlbPath") or "")
    sup_sha = str(ms.get("glbSha256") or ms.get("supersededGlbSha256") or "")
    ms["geometryStale"] = True
    ms["staleReason"] = "GEOMETRY_MODIFIED"
    ms["supersededGlbPath"] = sup_path
    ms["supersededGlbSha256"] = sup_sha
    ms["glbPath"] = ""
    ms["glbSha256"] = ""
    ms["qaPassed"] = False
    ms["preflightPassed"] = False
    if parent_draft_id:
        ms["parentDraftId"] = str(parent_draft_id)
    if parent_version_id:
        ms["parentVersionId"] = str(parent_version_id)
    return ms


def save_model(title, parts, context, *, manager=None):
    from ..config import APP_DATA_DIR
    from .creator_workbench_tools import AssetWorkbenchManager, workbench_service

    if manager is None:
        manager = workbench_service(AssetWorkbenchManager, APP_DATA_DIR)
    dimensions = [max(p["pos"][i] + p["size"][i]/2 for p in parts)
                  - min(p["pos"][i] - p["size"][i]/2 for p in parts) for i in range(3)]
    if not all(.05 < span <= 500 for span in dimensions):
        raise ValueError("部件尺寸超出草稿范围，未保存。")
    mesh_source = context.get("meshSource")
    if isinstance(mesh_source, dict) and isinstance(context.get("parentParts"), list):
        mesh_source = invalidate_mesh_source_if_geometry_changed(
            mesh_source,
            context.get("parentParts"),
            parts,
            parent_draft_id=str(context.get("draftId") or ""),
            parent_version_id=str(context.get("versionId") or ""),
        )
    elif isinstance(mesh_source, dict):
        mesh_source = copy.deepcopy(mesh_source)
    draft = manager.create_asset_draft(name=title, category=context.get("category") or "props", parts=parts, dimensions=dimensions,
                                       color_hex=parts[0]["color"], tags=list(context.get("tags") or ["agent_model"]), uv_verified=False,
                                       scale_xyz=context.get("scaleXYZ"), vfx_sockets=context.get("sockets"),
                                       materials=context.get("materials"),
                                       rig=context.get("rig"),
                                       damage_states=context.get("damageStates"),
                                       toon_profile=context.get("toonProfile"),
                                       mesh_source=mesh_source,
                                       procedural_type=str(context.get("proceduralType") or ""),
                                       tree_recipe=context.get("treeRecipe"),
                                       project_id=context.get("projectId"),
                                       task_id=context.get("taskId"),
                                       operation_id=context.get("operationId"))
    saved = manager.get_draft(draft["draftId"])
    if not saved or saved["status"] != "ready" or saved["parts"] != parts or saved["versionId"] != draft["versionId"]:
        raise ValueError("草稿校验失败，请检查当前预览。")
    return saved
