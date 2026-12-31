"""Typed operation-level authorization. Never reads user_text, prompt or assistant_text."""

from __future__ import annotations

import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .contracts import digest
from . import archive_tools, mcp_bridge, progress_tools, sfx2d, sprite2d, workspace_exec
from . import godot4

SPRITE_WRITES = frozenset(sprite2d.SCHEMAS) - sprite2d.READS
PROGRESS_WRITES = frozenset(progress_tools.SCHEMAS) - progress_tools.READS
SFX_WRITES = frozenset(sfx2d.SCHEMAS) - sfx2d.READS
MCP_WRITES = frozenset(mcp_bridge.SCHEMAS) - mcp_bridge.READS
EXEC_WRITES = frozenset(workspace_exec.SCHEMAS) - workspace_exec.READS
ARCHIVE_WRITES = frozenset(archive_tools.SCHEMAS) - archive_tools.READS
DEFERRED_EXTRA_WRITES = PROGRESS_WRITES | SFX_WRITES | MCP_WRITES | EXEC_WRITES | ARCHIVE_WRITES
GODOT_INSPECTION = frozenset({"godot.inspect", "godot.read_scene"})
GODOT_WRITES = frozenset(godot4.SCHEMAS) - godot4.READS

READS: frozenset[str] = frozenset(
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

_EFFECTS: dict[str, str] = {
    **godot4.EFFECTS,
    **sprite2d.EFFECTS,
    **mcp_bridge.EFFECTS,
    **progress_tools.EFFECTS,
    **sfx2d.EFFECTS,
    **workspace_exec.EFFECTS,
    **archive_tools.EFFECTS,
    # Opening the current draft changes the active preview, never the saved version.
    "model.reopen": "open",
    "operation.recover": "modify",
    "project.create": "create",
    "project.patch": "patch",
    "project.replace_file": "patch",
    "project.undo": "undo",
    "scene.create": "create",
    "scene.patch": "patch",
    "scene.place_model": "create",
    "scene.undo": "undo",
    "model.create": "create",
    "model.patch": "patch",
    "model.undo": "undo",
    "stage.edit": "edit",
    "stage.refine": "refine",
    "stage.undo": "undo",
    "mesh.capabilities": "read",
    "mesh.inspect_glb": "read",
    "mesh.generate": "create",
    "material.inspect": "read",
    "material.patch": "modify",
    "effect.list": "read",
    "effect.inspect": "read",
    "effect.create": "create",
    "effect.patch_layer": "modify",
    "effect.timeline": "modify",
    "effect.preview": "read",
    "cloud.capabilities": "read",
    "cloud.search_assets": "read",
    "reference.list": "read",
    "map.layers": "read",
    "map.scatter_preview": "read",
    "map.inspect_region": "read",
    "map.extract_to_workbench": "create",
    "media.inspect_2d": "read",
    "media.inspect_audio": "read",
    "media.inspect_animation": "read",
    "task.create": "task",
    "task.resume": "task",
    "task.revise": "task",
    "task.pause": "task",
    "task.cancel": "task",
    "task.complete": "task",
    "operation.history": "read",
    "session.history": "read",
    "operation.undo": "undo",
    "script.sync": "modify",
    "script.undo": "undo",
    "playtest.control": "run",
    "vfx.attach": "create",
    "vfx.trigger": "run",
    "vfx.remove": "delete",
    "vfx.undo": "undo",
    "entity.apply": "patch",
    "entity.undo": "undo",
    "web.initialize": "create",
    "web.build": "build",
    "web.preview": "run",
    "web.input": "run",
    "web.observe_frame": "read",
    "web.verify": "verify",
    "web.export": "export",
    "mini.export": "export",
    "mini.inspect_target": "read",
    "memory.remember": "write",
    "memory.forget": "delete",
    "project.stage": "write",
    "project.stage_begin": "write",
    "project.stage_patch": "write",
    "project.stage_write": "write",
    "project.stage_commit": "modify",
    "project.stage_apply": "modify",
    "project.commit_stage": "modify",
    "project.stage_abort": "undo",
    "project.stage_discard": "undo",
    "project.stage_rollback": "undo",
    "project.discard_stage": "delete",
    "project.stage_read": "read",
    "project.stage_inspect": "read",
    "project.stage_status": "read",
    "project.stage_diff": "read",
    "project.stage_info": "read",
}


def normalize_rel_path(path: Any) -> str:
    raw = str(path or "").strip().strip("`\"'「」『』").replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    return raw.lstrip("/")


def is_read_only(ctx: dict[str, Any]) -> bool:
    """Return True only for explicit non-agent modes or explicit previewOnly flag."""
    mode = ctx.get("mode", "agent")
    return bool(mode != "agent" or ctx.get("previewOnly") is True)


def visible_tools(ctx: dict[str, Any], modules: list[Any]) -> dict[str, tuple[str, Any]]:
    """Compute tool catalog solely from typed capability/mode state."""
    ro = is_read_only(ctx)
    return {
        name: (desc, mod.invoke)
        for mod in modules
        for name, desc in mod.SCHEMAS.items()
        if not name.endswith(".undo") and (not ro or name in READS or name in GODOT_INSPECTION)
    }


def operation_effect(tool: str) -> str:
    if tool in READS or tool in GODOT_INSPECTION:
        return "read"
    return _EFFECTS.get(tool, "write")


def operation_target(tool: str, args: dict[str, Any] | None = None) -> str:
    if not isinstance(args, dict):
        return ""
    if tool.startswith(("project.", "godot.")):
        return normalize_rel_path(args.get("path", ""))
    if tool == "scene.create":
        return str(args.get("name", "")).strip()
    if tool == "scene.place_model":
        return str(args.get("name") or args.get("draftId") or "").strip()
    if tool == "scene.patch":
        changes = args.get("changes")
        if isinstance(changes, list):
            ids = sorted(str(c.get("id", "")).strip() for c in changes if isinstance(c, dict) and c.get("id"))
            return ",".join(ids)
        return ""
    if tool == "model.create":
        return str(args.get("title", "")).strip()
    if tool == "model.patch":
        return str(args.get("draftId", "") or "workbench").strip()
    if tool in ("stage.read", "stage.edit"):
        return str(args.get("editor", "")).strip()
    if tool == "stage.refine":
        return str(args.get("objectId", "")).strip()
    if tool.startswith("task."):
        return str(args.get("taskId", "")).strip()
    if tool == "operation.undo":
        return str(
            args.get("operationId")
            or args.get("turnId")
            or args.get("itemObjectId")
            or args.get("atmosphereOpId")
            or ""
        ).strip()
    if tool.startswith("script."):
        return str(args.get("studioPath") or args.get("localPath") or args.get("undoToken") or "").strip()
    if tool.startswith("playtest."):
        return str(args.get("action") or "output").strip()
    if tool.startswith("vfx."):
        return str(args.get("targetObjectId") or args.get("socketName") or args.get("vfxId") or args.get("undoToken") or "").strip()
    if tool.startswith("sprite."):
        return str(args.get("assetId") or args.get("path") or args.get("exportDir")
                   or args.get("outputDir") or args.get("title") or "").strip()
    if tool.startswith("sfx."):
        return str(args.get("assetId") or args.get("path") or args.get("exportDir") or args.get("title") or "").strip()
    if tool.startswith("progress."):
        return str(args.get("featureId") or args.get("goal") or "progress_ledger").strip()
    if tool.startswith("mcp."):
        sid = str(args.get("serverId") or "").strip()
        tn = str(args.get("tool") or args.get("uri") or "").strip()
        return f"{sid}:{tn}".strip(":")
    if tool.startswith("exec."):
        argv = args.get("argv")
        return str(argv[0]).strip() if isinstance(argv, list) and argv else "exec"
    if tool.startswith("archive."):
        return normalize_rel_path(args.get("destDir") or args.get("path") or "")
    if tool.startswith("effect."):
        return str(args.get("vfxId") or "").strip()
    if tool.startswith("media."):
        return normalize_rel_path(args.get("path") or args.get("subdir") or "")
    if tool.startswith("entity."):
        return str(args.get("path") or args.get("id") or args.get("handle") or args.get("undoToken") or "").strip()
    if tool.startswith("web."):
        return str(args.get("artifactId") or args.get("action") or args.get("title") or "web").strip()
    if tool.startswith("memory."):
        return str(args.get("memoryId") or args.get("category") or args.get("title") or "memory").strip()
    if tool.startswith("mini."):
        return str(args.get("target") or "portable2d").strip()
    return ""


def _locked_keys(ctx: dict[str, Any]) -> set[str]:
    locked: set[str] = set()
    for field in ("lockedObjects", "lockedPartPaths"):
        values = ctx.get(field) or ()
        if isinstance(values, str):
            values = (values,)
        if isinstance(values, (list, tuple, set, frozenset)):
            for item in values:
                text = str(item or "").strip()
                if text:
                    locked.add(text.lower())
                    locked.add(normalize_rel_path(text).lower())
    return locked


def locked_project_path(ctx: dict[str, Any], paths: Iterable[str]) -> str | None:
    """Match each resolved member separately, even when a filename contains a comma."""
    locked = _locked_keys(ctx)
    if locked:
        for path in paths:
            target = normalize_rel_path(path)
            if target.lower() in locked:
                return target
    return None


def _is_path_within_root(raw_path: Any, root: Any) -> bool:
    if not isinstance(raw_path, str) or not raw_path.strip():
        return False
    if "\0" in raw_path:
        return False
    normalized = raw_path.replace("\\", "/")
    if normalized.startswith("/") or ":" in normalized:
        return False
    parts = [p for p in normalized.split("/") if p]
    if not parts or any(p == ".." for p in parts):
        return False
    if root is None:
        return True
    try:
        root_resolved = Path(root).resolve()
        candidate = (root_resolved / "/".join(parts)).resolve()
        return candidate.is_relative_to(root_resolved)
    except (OSError, ValueError):
        return False


def _collect_edit_targets(args: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for key in ("objectId", "draftId", "editor"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            found.append(val.strip())
    edits = args.get("edits")
    if isinstance(edits, list):
        for item in edits:
            if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip():
                found.append(item["name"].strip())
    batches = args.get("batches")
    if isinstance(batches, list):
        for batch in batches:
            if isinstance(batch, list):
                for item in batch:
                    if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip():
                        found.append(item["name"].strip())
    return found


def _verify_approval(
    ctx: dict[str, Any],
    tool: str,
    args: dict[str, Any] | None,
    approval: dict[str, Any],
) -> tuple[bool, str, str]:
    project_id = approval.get("project") if "project" in approval else approval.get("projectId")
    session_id = approval.get("session") if "session" in approval else approval.get("sessionId")
    if project_id != ctx.get("projectId") or session_id != ctx.get("sessionId"):
        return False, "approval_scope_mismatch", "审批记录与当前工程或会话不匹配。"
    if approval.get("tool") != tool:
        return False, "approval_tool_mismatch", "审批记录与当前工具不匹配。"
    expected_digest = approval.get("argsDigest")
    if expected_digest and expected_digest != digest([tool, args or {}]):
        return False, "approval_args_changed", "操作参数已改变，审批已失效，请重新确认。"
    state = approval.get("state")
    if state not in ("approved", "pending"):
        return False, "approval_invalid_state", "审批记录已失效或已使用。"
    expires_at = approval.get("expiresAt")
    if isinstance(expires_at, (int, float)) and expires_at <= time.time():
        return False, "approval_expired", "审批记录已过期，请重新确认。"
    approved_ver = str(approval.get("targetVersion") or "")
    if approved_ver:
        current_ver = ""
        if isinstance(args, dict):
            current_ver = str(
                args.get("baseVersion") or args.get("baseRevision") or args.get("expectedVersion") or args.get("versionId") or ""
            )
        if not current_ver and approval.get("currentVersion"):
            current_ver = str(approval.get("currentVersion"))
        if current_ver != approved_ver:
            return False, "approval_stale", "目标版本已变化，审批已失效，请重新确认。"
    return True, "ok", ""


def _verdict(
    allowed: bool,
    *,
    requires_approval: bool = False,
    reason: str = "",
    code: str = "ok",
    target: str = "",
    effect: str = "",
) -> dict[str, Any]:
    return {
        "allowed": allowed,
        "requiresApproval": requires_approval,
        "reason": reason,
        "code": code,
        "target": target,
        "effect": effect,
    }


def authorize_operation(
    ctx: dict[str, Any],
    tool: str,
    args: dict[str, Any] | None = None,
    *,
    approval: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Authorize one typed tool call without inspecting any natural language text."""
    target = operation_target(tool, args)
    effect = operation_effect(tool)
    if tool == "godot.undo":
        return _verdict(False, reason="场景撤销须由宿主核对操作记录。", code="host_only",
                        target=target, effect=effect)
    engine_kind = str(ctx.get("engineKind") or "").strip().lower()
    if not engine_kind:
        engine_kind = "roblox"
    elif engine_kind not in ("roblox", "web", "mini_wx", "mini_tt", "godot"):
        engine_kind = "unsupported"
    if engine_kind == "roblox" and tool.startswith(("web.", "mini.")):
        return _verdict(
            False,
            reason="当前工程引擎（roblox）不支持 Web 或小游戏工具。",
            code="engine_mismatch",
            target=target,
            effect=effect,
        )
    if engine_kind != "roblox" and (tool.startswith(("scene.", "script.", "playtest.", "vfx.", "entity.")) or tool in ("cloud.search_assets", "map.inspect_region", "map.extract_to_workbench")):
        return _verdict(
            False,
            reason=f"当前工程引擎（{engine_kind}）不支持 Roblox Studio 工具。",
            code="engine_mismatch",
            target=target,
            effect=effect,
        )
    if engine_kind in ("unsupported", "godot") and tool.startswith(("web.", "mini.")):
        return _verdict(
            False,
            reason=f"当前工程引擎（{engine_kind}）不受支持。",
            code="engine_mismatch",
            target=target,
            effect=effect,
        )
    if tool == "cloud.search_assets" and not ctx.get("allowStudio", True):
        return _verdict(
            False,
            reason="当前上下文已禁用 Studio 访问，无法检索 Open Cloud 素材目录。",
            code="studio_disabled",
            target=target,
            effect=effect,
        )
    if tool in READS or tool in GODOT_INSPECTION:
        return _verdict(True, target=target, effect=effect)

    context_ok = ctx.get("context_ok")
    if callable(context_ok) and not context_ok():
        return _verdict(
            False,
            reason="目标工程或会话已改变，禁止写入。",
            code="context_changed",
            target=target,
            effect=effect,
        )

    if is_read_only(ctx) or ctx.get("readOnly") is True:
        reason = "当前为预览模式，禁止写入。" if ctx.get("previewOnly") is True else "当前为只读模式，禁止写入。"
        return _verdict(False, reason=reason, code="read_only", target=target, effect=effect)

    if tool == "mini.export" and engine_kind == "web" and ctx.get("miniExportEnabled") is False:
        return _verdict(
            False,
            reason="当前 Web 工程未开启小游戏导出开关。",
            code="feature_disabled",
            target=target,
            effect=effect,
        )
    if tool in ("memory.remember", "memory.forget") and ctx.get("memoryEnabled") is False:
        return _verdict(
            False,
            reason="当前未开启项目长期记忆。",
            code="feature_disabled",
            target=target,
            effect=effect,
        )

    locked = _locked_keys(ctx)
    if locked:
        if tool.startswith(("project.", "godot.")) and target and target.lower() in locked:
            return _verdict(
                False,
                reason=f"目标已锁定，禁止修改：{target}",
                code="locked",
                target=target,
                effect=effect,
            )
        if tool == "scene.patch" and isinstance(args, dict):
            for change in args.get("changes") or []:
                cid = str(change.get("id", "")).strip() if isinstance(change, dict) else ""
                if cid and cid.lower() in locked:
                    return _verdict(
                        False,
                        reason=f"实机对象已锁定，禁止修改：{cid}",
                        code="locked",
                        target=target,
                        effect=effect,
                    )
        if tool in ("model.patch", "stage.edit", "stage.refine") and isinstance(args, dict):
            for name in _collect_edit_targets(args):
                if name.lower() in locked or normalize_rel_path(name).lower() in locked:
                    return _verdict(
                        False,
                        reason=f"目标已锁定，禁止修改：{name}",
                        code="locked",
                        target=target,
                        effect=effect,
                    )
        if tool.startswith("vfx.") and target and (target.lower() in locked or normalize_rel_path(target).lower() in locked):
            return _verdict(
                False,
                reason=f"特效目标对象已锁定，禁止修改：{target}",
                code="locked",
                target=target,
                effect=effect,
            )
        if tool == "entity.apply" and isinstance(args, dict):
            for key in ("path", "id", "handle"):
                val = str(args.get(key) or "").strip()
                if val and (val.lower() in locked or normalize_rel_path(val).lower() in locked):
                    return _verdict(
                        False,
                        reason=f"实体目标已锁定，禁止修改：{val}",
                        code="locked",
                        target=target,
                        effect=effect,
                    )

    if tool.startswith("project."):
        if ctx.get("worker") and tool in ("project.stage", "project.commit_stage", "project.discard_stage"):
            return _verdict(
                False,
                reason="后台工作任务无权执行多文件暂存或提交。",
                code="worker_forbidden",
                target=target,
                effect=effect,
            )
        # Only new stage items are available on the wire. Appends, commits and
        # recovery also check their private records at the file write boundary.
        if tool == "project.stage" and locked:
            items = args.get("items") if isinstance(args, dict) else None
            if not isinstance(items, list) or not items or any(
                not isinstance(it, dict) or not isinstance(it.get("path"), str) or not it["path"].strip()
                for it in items
            ):
                return _verdict(False, reason="无法核对暂存文件路径。", code="invalid_arguments", effect=effect)
            blocked = locked_project_path(ctx, (it["path"] for it in items))
            if blocked:
                return _verdict(False, reason=f"目标已锁定，禁止修改：{blocked}",
                                code="locked", target=blocked, effect=effect)
        if tool in ("project.create", "project.patch", "project.replace_file") and isinstance(args, dict) and "path" in args:
            if not _is_path_within_root(args.get("path"), ctx.get("root")):
                return _verdict(
                    False,
                    reason="目标路径超出当前工程目录。",
                    code="path_escape",
                    target=target,
                    effect=effect,
                )
    elif tool.startswith(("scene.", "script.", "playtest.", "vfx.", "entity.")):
        if not ctx.get("studioId") or not ctx.get("allowStudio", True):
            return _verdict(
                False,
                reason="没有可写的实机目标，未执行。",
                code="studio_unavailable",
                target=target,
                effect=effect,
            )
        if tool == "script.sync" and isinstance(args, dict) and args.get("localPath"):
            if not _is_path_within_root(args.get("localPath"), ctx.get("root")):
                return _verdict(
                    False,
                    reason="本地脚本路径超出当前工程目录。",
                    code="path_escape",
                    target=target,
                    effect=effect,
                )
    elif tool.startswith(("model.", "stage.", "task.", "web.", "mini.")) or tool in (
        "operation.undo",
        "user.ask",
        "memory.remember",
        "memory.forget",
        "project.stage",
        "project.commit_stage",
        "project.discard_stage",
        *SPRITE_WRITES,
        *DEFERRED_EXTRA_WRITES,
        *GODOT_WRITES,
        "operation.recover",
        "mesh.generate",
        "material.patch",
        "effect.create",
        "effect.patch_layer",
        "effect.timeline",
        "map.extract_to_workbench",
    ):
        if ctx.get("worker"):
            return _verdict(
                False,
                reason="后台工作任务无权修改编辑器预览、任务状态、暂存、记忆、导出或执行撤销。",
                code="worker_forbidden",
                target=target,
                effect=effect,
            )

    if approval is not None:
        ok, code, reason = _verify_approval(ctx, tool, args, approval)
        if not ok:
            return _verdict(
                False,
                requires_approval=True,
                reason=reason,
                code=code,
                target=target,
                effect=effect,
            )
    else:
        require_tools = ctx.get("requireApprovalTools") or ()
        if tool in require_tools:
            return _verdict(
                False,
                requires_approval=True,
                reason=f"操作 {tool} 需要用户明确审批。",
                code="approval_required",
                target=target,
                effect=effect,
            )

    return _verdict(True, target=target, effect=effect)


def check_write(
    ctx: dict[str, Any],
    name: str,
    args: dict[str, Any] | None = None,
    *,
    approval: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compatibility wrapper over authorize_operation; raises ValueError when denied."""
    verdict = authorize_operation(ctx, name, args, approval=approval)
    if not verdict["allowed"]:
        raise ValueError(verdict["reason"])
    return verdict
