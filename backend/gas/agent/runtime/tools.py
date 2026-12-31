"""Tools registered by capability. No object noun or model name selects a handler."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from ..knowledge import search_skills, load_skill_section
from . import (
    archive_tools,
    project,
    editors,
    evidence,
    memory_tools,
    mcp_bridge,
    mini as mini_tools,
    operations,
    progress_tools,
    session_history,
    sfx2d,
    sprite2d,
    godot4,
    playtest,
    scripts,
    tasks as task_tools,
    vfx_entities,
    web as web_tools,
    workspace_exec,
)
from .context_budget import _compact_structural_ws
from .g0_contracts import normalize_engine_kind, resolve_engine_feature_flags

SCHEMA_VERSION = "1.0"

READS = frozenset(
    (
        "scene.inspect",
        "scene.overview",
        "scene.probe",
        "scene.capture",
        "scene.resolve",
        "stage.read",
        "model.inspect",
        "model.list",
        "project.list",
        "project.read",
        "project.read_range",
        "project.read_many",
        "project.search",
        "project.check",
        "project.stage_info",
        "evidence.read",
        "evidence.compare",
        "skills.search",
        "skills.read",
        "tools.describe",
        "task.inspect",
        "session.history",
        "operation.history",
        "script.check",
        "script.inspect",
        "playtest.output",
        "entity.inspect",
        "web.inspect",
        "web.status",
        "web.logs",
        "web.observe_frame",
        "mini.check_portable",
        "mini.inspect_target",
        "mesh.capabilities",
        "mesh.inspect_glb",
        "material.inspect",
        "effect.list",
        "effect.inspect",
        "effect.preview",
        "cloud.capabilities",
        "cloud.search_assets",
        "reference.list",
        "map.layers",
        "map.scatter_preview",
        "map.inspect_region",
        "media.inspect_2d",
        "media.inspect_audio",
        "media.inspect_animation",
        "memory.query",
        "memory.continuity",
        *sprite2d.READS,
        *mcp_bridge.READS,
        *progress_tools.READS,
        *sfx2d.READS,
        *workspace_exec.READS,
        *archive_tools.READS,
    )
)
# Godot declares passive observations, but they still require the host's
# transaction/approval gate. Never promote them into the global READS allowlist.
BATCH_READS = READS | (godot4.READS & {"godot.inspect", "godot.read_scene"})
LABELS = {
    **sprite2d.LABELS,
    **mcp_bridge.LABELS,
    **progress_tools.LABELS,
    **sfx2d.LABELS,
    **workspace_exec.LABELS,
    **archive_tools.LABELS,
    "model.inspect": "检查模型草稿与版本",
    "model.list": "列出工程模型草稿",
    "model.reopen": "打开模型草稿或历史快照",
    "operation.recover": "预览或执行局部恢复",
    "scene.inspect": "读取实机对象",
    "scene.overview": "读取场景整体概览",
    "scene.probe": "探测地表与空间关系",
    "scene.capture": "截取当前实机画面",
    "scene.resolve": "只读定位视口候选与目标引用",
    "scene.create": "创建并回读实机模型",
    "scene.patch": "修改并回读实机部件",
    "scene.place_model": "将已保存模型草稿入场到实机",
    "model.create": "生成模型草稿",
    "model.patch": "精修模型",
    "stage.read": "读取编辑器",
    "stage.edit": "更新并核对画布",
    "stage.refine": "局部精修画布对象",
    "project.list": "列出项目目录",
    "project.read": "读取项目文件",
    "project.read_range": "分段读取大型项目文件",
    "project.read_many": "批量读取多个项目文件",
    "project.search": "搜索整个工程文件",
    "evidence.read": "读取截图与运行证据",
    "evidence.compare": "对比前后实机证据",
    "project.check": "检查项目文件",
    "project.create": "创建并校验文件",
    "project.patch": "应用并校验文件差异",
    "project.replace_file": "按版本整文件替换并校验",
    "project.stage": "隔离暂存多文件修改",
    "project.stage_info": "检查暂存摘要与冲突状态",
    "project.commit_stage": "校验并提交多文件暂存",
    "project.discard_stage": "丢弃未提交暂存",
    "mesh.capabilities": "探测本地 3D 建模与预检能力",
    "mesh.inspect_glb": "预检工程内 GLB 网格与材质结构",
    "mesh.generate": "受控沙箱生成 3D 网格草稿",
    "material.inspect": "读取草稿材质 PBR 与三渲二参数",
    "material.patch": "按版本修改草稿材质与三渲二参数",
    "effect.list": "列出当前工程本地特效预设",
    "effect.inspect": "读取本地特效图层、时间线与绑定",
    "effect.create": "创建本地分层特效预设",
    "effect.patch_layer": "局部修改本地特效单层参数",
    "effect.timeline": "配置本地特效时间线与事件元数据",
    "effect.preview": "离线预览本地特效粒子预算与时间线",
    "cloud.capabilities": "探测 Open Cloud 与素材库只读能力",
    "cloud.search_assets": "只读检索 Roblox 创作者目录素材",
    "reference.list": "列出当前工程参考图与贴图元数据",
    "map.layers": "读取当前工程地图图层、道路与锁定约束",
    "map.scatter_preview": "确定性离线规划资产散布候选坐标",
    "map.inspect_region": "读取 Studio 指定区域地形与可建摘要",
    "map.extract_to_workbench": "取回单个 Studio 对象为本地工作台草稿",
    "media.inspect_2d": "只读盘点与校验工程内 2D 图片资产",
    "media.inspect_audio": "只读盘点与校验工程内音频资产",
    "media.inspect_animation": "只读盘点与校验工程内动画与骨骼片段",
    "skills.search": "搜索经验知识",
    "skills.read": "读取经验知识",
    "tools.describe": "查看当前可用工具能力",
    "task.inspect": "读取任务进度",
    "session.history": "查阅本会话早期用户要求",
    "task.create": "创建新任务",
    "task.resume": "恢复历史任务",
    "task.revise": "修订任务目标",
    "task.pause": "暂停当前任务",
    "task.cancel": "取消当前任务",
    "task.complete": "关闭任务",
    "operation.history": "查看当前会话可撤回操作历史",
    "operation.undo": "安全撤回指定历史操作",
    "script.check": "执行 Luau 脚本静态检查",
    "script.inspect": "读取 Studio 脚本内容与身份",
    "script.sync": "安全同步脚本到 Studio 并回读校验",
    "script.undo": "撤回 Studio 脚本同步修改",
    "playtest.control": "控制 Studio 试玩运行状态",
    "playtest.output": "读取 Studio 试玩增量日志与报错",
    **vfx_entities.LABELS,
    **web_tools.LABELS,
    **memory_tools.LABELS,
    **mini_tools.LABELS,
}


def _module_for_name(name: str) -> str:
    return name.split(".", 1)[0] if "." in name else "runtime"


def catalog(ctx: dict[str, Any], *, include_unavailable: bool = False) -> list[dict[str, Any]]:
    """Single source of truth for runtime tool definitions, availability, and handlers."""
    from . import authz, scene

    is_worker = bool(ctx.get("worker"))
    ro = authz.is_read_only(ctx) or ctx.get('readOnly') is True
    engine_kind = normalize_engine_kind(ctx.get("engineKind") or "roblox")
    is_roblox_engine = engine_kind == "roblox"
    flags = resolve_engine_feature_flags(engine_kind, ctx)
    web_enabled = flags["webEnabled"]
    mini_enabled = flags["miniEnabled"]
    mini_export_enabled = flags["miniExportEnabled"]
    memory_enabled = flags["memoryEnabled"]

    has_studio_playtest = bool(is_roblox_engine and ctx.get("allowStudio") and ctx.get("studioId"))
    has_studio_edit = bool(
        has_studio_playtest
        and ctx.get("studioEditBound", True)
        and not ctx.get("playtestCrossTurn")
        and ctx.get("studioMode", "Edit") == "Edit"
    )

    playtest_reason = (
        ""
        if has_studio_playtest
        else (
            "engine_mismatch"
            if not is_roblox_engine
            else ("studio_disabled" if not ctx.get("allowStudio") else "studio_unavailable")
        )
    )
    edit_reason = (
        ""
        if has_studio_edit
        else (
            "studio_not_in_edit_mode"
            if (
                has_studio_playtest
                and (
                    ctx.get("playtestCrossTurn")
                    or ctx.get("studioEditBound") is False
                    or ctx.get("studioMode", "Edit") != "Edit"
                )
            )
            else playtest_reason
        )
    )
    editors_enabled = not is_worker
    editors_reason = "worker_forbidden" if is_worker else ""
    module_specs: list[tuple[Any, bool, str]] = [
        (project, True, ""),
        (sprite2d, True, ""),
        (mcp_bridge, True, ""),
        (progress_tools, not is_worker, "worker_forbidden" if is_worker else ""),
        (sfx2d, True, ""),
        (workspace_exec, True, ""),
        (archive_tools, True, ""),
        (session_history, not is_worker and not ctx.get("memoryExplicitlyDisabled"),
         "worker_forbidden" if is_worker else "feature_disabled"),
        (evidence, True, ""),
        (editors, editors_enabled, editors_reason),
        (task_tools, not is_worker, "worker_forbidden" if is_worker else ""),
        (operations, not is_worker, "worker_forbidden" if is_worker else ""),
        (scene, has_studio_edit, edit_reason),
        (vfx_entities, has_studio_edit, edit_reason),
        (scripts, is_roblox_engine, "" if is_roblox_engine else "engine_mismatch"),
        (playtest, has_studio_playtest, playtest_reason),
        (
            web_tools,
            bool(web_enabled and (not is_worker or ro)),
            "engine_mismatch" if not web_enabled else ("worker_forbidden" if (is_worker and not ro) else ""),
        ),
        (
            mini_tools,
            bool(mini_enabled and (not is_worker or ro)),
            "engine_mismatch" if not mini_enabled else ("worker_forbidden" if (is_worker and not ro) else ""),
        ),
        (memory_tools, bool(memory_enabled), "" if memory_enabled else "feature_disabled"),
    ]
    root = ctx.get("root") or ctx.get("projectRoot")
    if (ctx.get("engineKind") == "godot" or "godot" in (ctx.get("loadedDomains") or ())
            or ctx.get("godotDomainEnabled") is True or (root and (Path(root) / "project.godot").is_file())):
        module_specs.append((godot4, True, ""))
    try:
        from . import mesh as _mesh_tools

        module_specs.append((_mesh_tools, True, ""))
    except Exception:
        pass
    try:
        from . import effect as _effect_tools

        module_specs.append((_effect_tools, True, ""))
    except Exception:
        pass
    try:
        from . import assets_cloud as _cloud_tools

        module_specs.append((_cloud_tools, True, ""))
    except Exception:
        pass
    try:
        from . import map_tools as _map_tools

        module_specs.append((_map_tools, True, ""))
    except Exception:
        pass
    try:
        from . import media_assets as _media_tools

        module_specs.append((_media_tools, True, ""))
    except Exception:
        pass

    entries: list[dict[str, Any]] = []
    for mod, enabled, disabled_reason in module_specs:
        for name, desc in mod.SCHEMAS.items():
            if mod is project and name == "project.create":
                extensions = ", ".join(sorted(project.create_extensions(ctx)))
                desc = f"{{path, content}} create a new text/code file in current project only ({extensions}), max 32 KiB"
            if mod is project and project._web_project(ctx) and name == "project.read":
                desc = "{path} -> content, version, truncated?, nextCursor? (up to 64 KiB UTF-8). Continue incomplete data with project.read_range(path, cursor=nextCursor)."
            if mod is project and project._web_project(ctx) and name in ("project.create", "project.replace_file"):
                desc = desc.replace("32 KiB", "64 KiB UTF-8") + ". Prefer small independent modules for long outputs. Use project.read_range for files over 32 KiB."
            if name == "mini.export" and not mini_export_enabled:
                continue
            if name.endswith(".undo") and name not in ("script.undo", "operation.undo"):
                continue
            tool_enabled = enabled
            tool_reason = disabled_reason
            if name in ("script.inspect", "script.sync", "script.undo"):
                tool_enabled = has_studio_edit
                tool_reason = edit_reason
            elif name == "cloud.search_assets" and (not is_roblox_engine or not ctx.get("allowStudio")):
                tool_enabled = False
                tool_reason = "engine_mismatch" if not is_roblox_engine else "studio_disabled"
            elif name in ("map.inspect_region", "map.extract_to_workbench") and not has_studio_edit:
                tool_enabled = False
                tool_reason = edit_reason
            elif is_worker and name in (
                *authz.SPRITE_WRITES,
                *authz.DEFERRED_EXTRA_WRITES,
                "memory.remember",
                "memory.forget",
                "project.stage",
                "project.commit_stage",
                "project.discard_stage",
                "mesh.generate",
                "material.patch",
                "effect.create",
                "effect.patch_layer",
                "effect.timeline",
                "map.extract_to_workbench",
            ):
                tool_enabled = False
                tool_reason = "worker_forbidden"
            if not tool_enabled:
                if include_unavailable:
                    entries.append(
                        {
                            "name": name,
                            "description": desc,
                            "label": LABELS.get(name, name),
                            "group": _module_for_name(name),
                            "effect": authz.operation_effect(name),
                            "available": False,
                            "reason": tool_reason,
                            "schemaVersion": SCHEMA_VERSION,
                            "_handler": mod.invoke,
                            "_module": mod,
                        }
                    )
                continue
            if ro and name not in BATCH_READS:
                if include_unavailable:
                    entries.append(
                        {
                            "name": name,
                            "description": desc,
                            "label": LABELS.get(name, name),
                            "group": _module_for_name(name),
                            "effect": authz.operation_effect(name),
                            "available": False,
                            "reason": "preview_only" if ctx.get("previewOnly") is True else "read_only",
                            "schemaVersion": SCHEMA_VERSION,
                            "_handler": mod.invoke,
                            "_module": mod,
                        }
                    )
                continue
            entries.append(
                {
                    "name": name,
                    "description": desc,
                    "label": LABELS.get(name, name),
                    "group": _module_for_name(name),
                    "effect": authz.operation_effect(name),
                    "available": True,
                    "reason": "",
                    "schemaVersion": SCHEMA_VERSION,
                    "_handler": mod.invoke,
                    "_module": mod,
                }
            )

    builtin_reads = (
        (
            "skills.search",
            "{query:string, cluster?:string, limit?:number, include?:'none'|'first', sections?:string[], maxChars?:number} search expert knowledge (opt-in include='first' also loads top skill content)",
            knowledge,
        ),
        (
            "skills.read",
            "{id:string, section?:string, sections?:string[], cursor?:string, maxChars?:number} read expert knowledge (single section or multi-section array) with pagination",
            knowledge,
        ),
        (
            "tools.describe",
            "{domain?:str,domains?:str[],name?:str,names?:str[],includeUnavailable?:bool} 查工具",
            describe_tools,
        ),
    )
    for name, desc, handler in builtin_reads:
        entries.append(
            {
                "name": name,
                "description": desc,
                "label": LABELS.get(name, name),
                "group": _module_for_name(name),
                "effect": "read",
                "available": True,
                "reason": "",
                "schemaVersion": SCHEMA_VERSION,
                "_handler": handler,
            }
        )
    return entries


def _public_entry(entry: dict[str, Any], *, include_detailed: bool = False) -> dict[str, Any]:
    out = {k: v for k, v in entry.items() if k not in ("_handler", "_module")}
    if include_detailed:
        mod = entry.get("_module")
        ds = getattr(mod, "DETAILED_SCHEMAS", None)
        name = str(entry.get("name") or "")
        if isinstance(ds, dict) and name in ds:
            out["detailedSchema"] = ds[name]
    return out


def runtime_capabilities_snapshot(ctx: dict[str, Any], *, include_unavailable: bool = True) -> dict[str, Any]:
    """Return a clean JSON snapshot of the runtime's real capability catalog."""
    from . import authz
    from ...engines.adapters.capability_manifest import manifests_from_runtime_ctx

    items = [_public_entry(e) for e in catalog(ctx, include_unavailable=include_unavailable)]
    available = [e for e in items if e["available"]]
    unavailable = [e for e in items if not e["available"]]
    groups: dict[str, int] = {}
    for e in available:
        grp = e["group"]
        groups[grp] = groups.get(grp, 0) + 1
    active_manifest, all_manifests = manifests_from_runtime_ctx(
        ctx, available_tools={e["name"] for e in available}
    )
    return {
        "ok": True,
        "source": "agent_runtime",
        "schemaVersion": SCHEMA_VERSION,
        "mode": str(ctx.get("mode") or "agent"),
        "engineKind": normalize_engine_kind(ctx.get("engineKind") or "roblox"),
        "scopeEpoch": int(ctx.get("scopeEpoch") or 0),
        "readOnly": authz.is_read_only(ctx),
        "previewOnly": bool(ctx.get("previewOnly") is True),
        "worker": bool(ctx.get("worker")),
        "allowStudio": bool(ctx.get("allowStudio", True)) if normalize_engine_kind(ctx.get("engineKind") or "roblox") == "roblox" else False,
        "studioBound": bool(normalize_engine_kind(ctx.get("engineKind") or "roblox") == "roblox" and ctx.get("allowStudio") and ctx.get("studioId")),
        "engineManifest": active_manifest,
        "engineManifests": all_manifests,
        "availableCount": len(available),
        "unavailableCount": len(unavailable),
        "groups": groups,
        "tools": items,
    }


def registry(ctx: dict[str, Any]) -> dict[str, tuple[str, Any]]:
    return {
        entry["name"]: (entry["description"], entry["_handler"])
        for entry in catalog(ctx, include_unavailable=False)
    }


_HOT_TOOL_LIMIT = 4


def discovery_view(agent, ctx, live, *, data=None, used=None, schemas=None, native=False):
    """Remember names only. Never persist results, handlers, grants or user arguments."""
    from . import turn_context

    ctx["_loadedNames"] = ()
    sid = ctx.get("sessionId")
    if not sid or not ctx.get("projectId"):
        return {}
    cache = vars(agent).setdefault("_tool_discovery", {})
    previous, names, promoted = cache.pop(sid, (None, (), ()))
    if not turn_context.enabled(ctx) or ctx.get("worker"):
        ctx.pop("_priorAssets", None)
        ctx.pop("_priorWrites", None)
        return {}
    # A changed boundary replaces the session entry, including transitions back
    # to a previous mode. The live registry remains authoritative at dispatch.
    from .contracts import digest
    scope = digest([str(ctx.get(k)) for k in (
        "projectId", "rootIdentity", "projectRoot", "scopeEpoch", "scopeBootId", "bindingRev",
        "userId", "engineKind", "mode", "previewOnly", "readOnly", "allowStudio", "studioId",
        "studioMode", "activeEditor", "lockedFields", "lockedObjects", "lockedPartPaths",
        "editableFields", "requireApprovalTools", "approvalId", "approvals", "approval",
    )] + [sorted(live)])
    if previous != scope:
        ctx.pop("_priorAssets", None)
        ctx.pop("_priorWrites", None)
        names = promoted = ()
    known = dict.fromkeys(names)
    hot = dict.fromkeys(promoted)

    def remember(name, *, promote):
        if name not in live or (name.endswith(".undo") and name != "operation.undo"):
            return
        known.pop(name, None)
        known[name] = None
        if promote:
            hot.pop(name, None)
            hot[name] = None

    if used and used not in turn_context.core_names(ctx):
        remember(used, promote=True)
    if isinstance(data, dict):
        for item in data.get("tools") or [data.get("tool")]:
            if not isinstance(item, dict) or item.get("available") is not True:
                continue
            remember(item.get("name"), promote="tool" in data or "missing" in data)
    # Successful calls and individually requested tools outrank a later bulk listing.
    promoted = tuple(hot)[-_HOT_TOOL_LIMIT:]
    # Keep recent whole signatures, without ever truncating an argument contract.
    view = {}
    remaining = 6000
    order = dict.fromkeys((*reversed(promoted), *reversed(known)))
    for name in order:
        desc = live[name][0]
        cost = len(name) + len(desc) + 6
        if cost <= remaining:
            view[name] = desc
            remaining -= cost
        if len(view) == 48:
            break
    # Domain signatures alone often say only "layers?:arr". Include bounded
    # nested argument guidance from the current public schema, never examples.
    if view and data is None and used is None:
        entries = {e["name"]: e for e in catalog(ctx, include_unavailable=False) if e["name"] in view}
        details_by_name = {name: _public_entry(entries[name], include_detailed=True).get("detailedSchema")
                           for name in view if name in entries}
        if schemas is not None:
            schemas.update(_hot_schemas(view, details_by_name, promoted, native))
        for name, details in details_by_name.items():
            if schemas and name in schemas:
                continue
            args = details.get("args") if isinstance(details, dict) else None
            if not isinstance(args, dict):
                continue
            for key, spec in args.items():
                if not isinstance(spec, dict) or not isinstance(spec.get("description"), str):
                    continue
                hint = f" {key}: {spec['description']}"
                if len(hint) <= min(remaining, 480):
                    view[name] += hint
                    remaining -= len(hint)
    # Limit the prompt, not the set of permitted calls already loaded on
    # the native wire. This set is bounded by the live registry.
    ctx["_loadedNames"] = tuple(known)
    # A core write can need a scoped historical reference without loading
    # any deferred tool. Keep only its scope, never its arguments or result.
    if known or previous == scope or (used in live and used not in READS):
        cache[sid] = (scope, tuple(known), promoted)
    if len(cache) > 32:
        cache.pop(next(iter(cache)))
    return dict(sorted(view.items()))


def _hot_schemas(view, details, promoted, native):
    """Rebuild whole contracts, preferring recent detailed schemas to signatures."""
    from .native_tool_schema import _compact_schema_to_json_schema
    from .provider_contracts import strip_sensitive_payload

    schemas = {}
    budget = 12000 if native else 6000
    # Stable sort keeps recency within a priority class.
    for name in sorted(details, key=lambda n: (n not in promoted, not details[n])):
        detail = details[name]
        if not detail:
            schema = _compact_schema_to_json_schema(view[name])
        elif native:
            schema = detail
        else:
            schema = {k: v for k, v in detail.items() if k in ("args", "forbiddenArgs")}
        candidate = {**schemas, name: strip_sensitive_payload(schema)}
        if len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))) <= budget:
            schemas = candidate
        if len(schemas) == _HOT_TOOL_LIMIT:
            break
    return dict(sorted(schemas.items()))


def project_discovery(agent, ctx, registry, base, events, *, native=False):
    from . import turn_context
    from .provider_contracts import strip_sensitive_payload

    schemas = {}
    loaded = discovery_view(agent, ctx, registry, schemas=schemas, native=native)
    for key in ("loadedTools", "loadedDomains", "priorAssetVersions", "loadedToolSchemas", "priorVerifiedWrites"):
        base.pop(key, None)
    writes = [w for w in ctx.get("_priorWrites", ()) if w["tool"] in registry]
    if writes:
        base["priorVerifiedWrites"] = strip_sensitive_payload(writes)
    if not loaded:
        return loaded
    if schemas:
        base["loadedToolSchemas"] = schemas
    base["loadedTools"] = loaded
    # Domain aliases (e.g. sprite2d vs sprite.*) must be explicit. A partial
    # projection must never advertise a whole domain as loaded.
    remaining = {name.partition(".")[0] for name in registry.keys() - loaded.keys()
                 if not name.endswith(".undo")}
    groups = {name.partition(".")[0] for name in loaded} - remaining
    if groups:
        base["loadedDomains"] = sorted(groups | {a for a, g in turn_context.ALIASES.items() if g in groups})
    if not any(ev.get("mutated") for ev in events):
        refs = [r for r in ctx.get("_priorAssets", ()) if r["tool"] in loaded]
        if refs:
            base["priorAssetVersions"] = strip_sensitive_payload(refs)
    return loaded


def _balanced_arg_block_end(text: str) -> int:
    """Return index of closing '}' matching a leading '{', respecting quotes and escapes."""
    if not text.startswith("{"):
        return -1
    depth = 0
    quote: str | None = None
    escaped = False
    for idx, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if quote is not None:
            if ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return idx
    return -1


def compact_prompt_tools(
    reg: dict[str, tuple[str, Any]],
    *,
    max_desc_chars: int = 260,
    max_prose_chars: int = 0,
) -> dict[str, str]:
    """Return compact 1-line tool schemas for per-step LLM prompts (full schemas stay in tools.describe).

    Never truncates inside a balanced {...} argument block so required parameters stay intact.
    """
    out: dict[str, str] = {}
    for name, (desc, _handler) in reg.items():
        text = str(desc or "").strip()
        end = _balanced_arg_block_end(text)
        if end >= 0:
            arg_block = _compact_structural_ws(text[: end + 1])
            prose = " ".join(text[end + 1 :].split())
            allowed_prose = min(max_prose_chars, max(0, max_desc_chars - len(arg_block) - 1)) if max_desc_chars < 260 else max_prose_chars
            if len(prose) > allowed_prose:
                prose = (prose[: allowed_prose - 1].rstrip(" ,;.") + "…") if allowed_prose > 1 else ""
            out[name] = f"{arg_block} {prose}".strip() if prose else arg_block
        else:
            text = " ".join(text.split())
            out[name] = text[: max_desc_chars - 1].rstrip(" ,;.") + "…" if len(text) > max_desc_chars else text
    return out


async def describe_tools(agent, name, args, ctx):
    include_unavail = bool((args or {}).get("includeUnavailable", False))
    from . import turn_context

    all_raw = catalog(ctx, include_unavailable=True)
    if turn_context.enabled(ctx):
        # Token-taking handlers remain host-only even on unfiltered discovery.
        all_raw = [e for e in all_raw if not e["name"].endswith(".undo") or e["name"] == "operation.undo"]
    all_entries = [_public_entry(e) for e in all_raw]
    detailed_by_name = {e["name"]: _public_entry(e, include_detailed=True) for e in all_raw}
    by_name = {e["name"]: e for e in all_entries}

    requested_domains = []
    if isinstance((args or {}).get("domains"), list):
        requested_domains = [str(x).strip() for x in args["domains"] if str(x).strip()]
    if "domain" in (args or {}) and str(args["domain"]).strip():
        requested_domains.append(str(args["domain"]).strip())
    if requested_domains:
        prefixes = tuple(turn_context.ALIASES.get(group, group) + "." for group in dict.fromkeys(requested_domains))
        selected = [e for e in all_entries if e["available"] and e["name"].startswith(prefixes)
                    and (not e["name"].endswith(".undo") or e["name"] == "operation.undo")]
        selected.sort(key=lambda e: e["name"])
        return {"ok": bool(selected), "verified": bool(selected), "mutated": False,
                "data": {"domains": list(dict.fromkeys(requested_domains)), "tools": selected},
                "summary": f"{', '.join(dict.fromkeys(requested_domains))}: {len(selected)} available tools"}
    req_name = str((args or {}).get("name") or "").strip()
    req_names = (args or {}).get("names")
    if req_name:
        hit = detailed_by_name.get(req_name)
        if not hit:
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "error": f"Unknown tool: {req_name}",
                "data": {"requested": req_name, "availableTools": sorted(e["name"] for e in all_entries if e["available"])},
                "summary": f"未找到工具：{req_name}",
            }
        return {
            "ok": True,
            "verified": True,
            "mutated": False,
            "data": {"tool": hit},
            "summary": f"已读取工具能力：{req_name}",
        }

    if isinstance(req_names, list) and req_names:
        selected = [detailed_by_name[str(n).strip()] for n in req_names if str(n).strip() in detailed_by_name]
        missing = [str(n).strip() for n in req_names if str(n).strip() and str(n).strip() not in detailed_by_name]
        return {
            "ok": len(missing) == 0,
            "verified": len(missing) == 0,
            "mutated": False,
            "data": {"tools": selected, "missing": missing},
            "summary": f"已返回 {len(selected)} 项工具能力" + (f"（未找到：{', '.join(missing)}）" if missing else ""),
        }

    filtered = all_entries if include_unavail else [e for e in all_entries if e["available"]]
    return {
        "ok": True,
        "verified": True,
        "mutated": False,
        "data": {
            "schemaVersion": SCHEMA_VERSION,
            "availableCount": sum(1 for e in all_entries if e["available"]),
            "tools": filtered,
        },
        "summary": f"当前可用工具 {sum(1 for e in all_entries if e['available'])} 项",
    }


async def knowledge(agent, name, args, ctx):
    raw_args = args if isinstance(args, dict) else {}
    if name == "skills.search":
        allowed_search = {"query", "cluster", "limit", "include", "sections", "maxChars"}
        unknown = sorted(set(raw_args) - allowed_search)
        if unknown:
            err = f"Unsupported arguments for skills.search: {unknown}"
            return {"ok": False, "verified": False, "mutated": False, "error": err, "data": {}, "summary": err}
        include = str(raw_args.get("include") or "none").strip().lower()
        if include not in ("none", "first"):
            err = f"Unsupported include mode for skills.search: {include} (expected 'none' or 'first')"
            return {"ok": False, "verified": False, "mutated": False, "error": err, "data": {}, "summary": err}
        query = str(raw_args.get("query") or "")
        cluster = str(raw_args.get("cluster") or "")
        limit = int(raw_args.get("limit") or 6)
        data = await asyncio.to_thread(search_skills, query, cluster=cluster, limit=limit)
        if not data.get("ok", True):
            err = str(data.get("error") or "Skill 搜索失败")
            return {"ok": False, "verified": False, "mutated": False, "error": err, "data": data, "summary": err}
        summary = f"已搜索到 {data.get('total', 0)} 条相关知识"
        skill_hits = data.get("results") if isinstance(data.get("results"), list) else data.get("skills")
        if include == "first" and isinstance(skill_hits, list) and skill_hits:
            top_id = str((skill_hits[0] or {}).get("id") or "").strip()
            if top_id:
                raw_max = raw_args.get("maxChars")
                try:
                    max_chars = max(200, min(14000, int(raw_max))) if raw_max is not None else 3000
                except (TypeError, ValueError):
                    max_chars = 3000
                sections = raw_args.get("sections") if "sections" in raw_args else None
                first_data = await asyncio.to_thread(
                    load_skill_section, top_id,
                    section="full",
                    sections=sections,
                    max_chars=max_chars,
                )
                if not first_data.get("ok", False):
                    err = str(first_data.get("error") or f"Skill load failed: {top_id}")
                    return {"ok": False, "verified": False, "mutated": False, "error": err, "data": data, "summary": err}
                data = dict(data, firstSkillContent=first_data)
                summary += f"，并已附带首条知识 {top_id} 正文"
        return {"ok": True, "verified": True, "mutated": False, "data": data, "summary": summary}

    allowed_read = {"id", "section", "sections", "cursor", "maxChars"}
    unknown = sorted(set(raw_args) - allowed_read)
    if unknown:
        err = f"Unsupported arguments for skills.read: {unknown}"
        return {"ok": False, "verified": False, "mutated": False, "error": err, "data": {}, "summary": err}
    if "section" in raw_args and "sections" in raw_args and raw_args.get("section") and raw_args.get("sections"):
        err = "skills.read cannot specify both 'section' and 'sections'"
        return {"ok": False, "verified": False, "mutated": False, "error": err, "data": {}, "summary": err}

    skill_id = str(raw_args.get("id") or "").strip()
    section = str(raw_args.get("section") or "full").strip() or "full"
    sections = raw_args.get("sections") if "sections" in raw_args else None
    raw_cursor = raw_args.get("cursor")
    if raw_cursor is not None and not isinstance(raw_cursor, str):
        err = f"Invalid cursor type: expected string, got {type(raw_cursor).__name__}"
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "errorCode": "INVALID_CURSOR",
            "error": err,
            "data": {"ok": False, "errorCode": "INVALID_CURSOR", "error": err},
            "summary": err,
        }
    cursor = raw_cursor.strip() if isinstance(raw_cursor, str) else ""
    raw_max = raw_args.get("maxChars")
    try:
        max_chars = max(200, min(14000, int(raw_max))) if raw_max is not None else 3000
    except (TypeError, ValueError):
        max_chars = 3000
    data = await asyncio.to_thread(
        load_skill_section, skill_id,
        section=section,
        sections=sections,
        max_chars=max_chars,
        cursor=cursor,
    )
    if not data.get("ok", False):
        err = str(data.get("error") or f"Skill not found: {skill_id}")
        out: dict[str, Any] = {
            "ok": False,
            "verified": False,
            "mutated": False,
            "error": err,
            "data": data,
            "summary": err,
        }
        if data.get("errorCode"):
            out["errorCode"] = data["errorCode"]
        return out
    summary = f"已读取知识 {data.get('skillId') or skill_id}"
    if data.get("status") == "partial":
        summary += "（部分章节已读取，含未命中选择器）"
    if data.get("nextCursor"):
        summary += f"（分片返回，可传 cursor=\"{data['nextCursor']}\" 继续读取）"
    return {"ok": True, "verified": True, "mutated": False, "status": data.get("status", "ok"), "data": data, "summary": summary}
