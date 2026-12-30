"""Runtime MCP Client tool bridge (`mcp.servers`, `mcp.list_tools`, `mcp.call`, `mcp.read_resource`).

Exposes the uniform runtime tool contract (`TOOLS`, `SCHEMAS`, `DETAILED_SCHEMAS`,
`READS`, `LABELS`, `EFFECTS`, `invoke`) so GameCraft's Agent can mount external MCP
servers (Unity, Godot, Unreal, Blender, GitHub, audio/image servers, etc.) with
only 4 compact tools, zero upfront schema bloat, strict read-only/allowWrites policy,
secret redaction, project isolation, and honest non-undoable external receipts.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...engines.mcp_client import (
    McpClientManager,
    McpProtocolError,
    McpTimeoutError,
    McpTransportError,
)
from .. import editor_tasks as tasks

SCHEMA_VERSION = "1.0"

_SERVERS_ALLOWED_KEYS = frozenset({"includeDisabled"})
_LIST_TOOLS_ALLOWED_KEYS = frozenset({"serverId", "query", "limit", "refresh"})
_CALL_ALLOWED_KEYS = frozenset({"serverId", "tool", "arguments"})
_RESOURCE_ALLOWED_KEYS = frozenset({"serverId", "uri"})

TOOLS: list[tuple[str, str]] = [
    (
        "mcp.servers",
        "{includeDisabled?:bool} list configured external MCP servers for active project (redacted, read-only)",
    ),
    (
        "mcp.list_tools",
        "{serverId?:str,query?:str,limit?:int,refresh?:bool} discover tools and inputSchemas from external MCP servers",
    ),
    (
        "mcp.call",
        "{serverId:str,tool:str,arguments?:obj} invoke one external MCP server tool under project & write policy",
    ),
    (
        "mcp.read_resource",
        "{serverId:str,uri?:str} list MCP resources (omit uri) or read one resource URI (bounded, read-only)",
    ),
]

SCHEMAS: dict[str, str] = dict(TOOLS)

READS: frozenset[str] = frozenset({"mcp.servers", "mcp.list_tools", "mcp.read_resource"})

LABELS: dict[str, str] = {
    "mcp.servers": "查看当前工程已配置的外部 MCP 服务",
    "mcp.list_tools": "按需发现外部 MCP 服务可用工具与参数",
    "mcp.call": "受控调用外部 MCP 服务工具",
    "mcp.read_resource": "读取外部 MCP 服务资源列表或内容",
}

EFFECTS: dict[str, str] = {
    "mcp.servers": "read",
    "mcp.list_tools": "read",
    "mcp.call": "external",
    "mcp.read_resource": "read",
}

DETAILED_SCHEMAS: dict[str, dict[str, Any]] = {
    "mcp.servers": {
        "description": "List configured external MCP servers (project `.gamecraft/mcp_servers.json` + global config). Secret env/header values are never returned.",
        "args": {
            "includeDisabled": {"type": "boolean", "required": False, "default": False},
        },
        "example": {},
    },
    "mcp.list_tools": {
        "description": "Discover available tools, inputSchema, and readOnly/write policy from one or all enabled external MCP servers. Use `query` to filter large catalogs.",
        "args": {
            "serverId": {"type": "string", "required": False},
            "query": {"type": "string", "required": False},
            "limit": {"type": "integer", "required": False, "min": 1, "max": 100, "default": 40},
            "refresh": {"type": "boolean", "required": False, "default": False},
        },
        "example": {"serverId": "unity", "query": "scene"},
    },
    "mcp.call": {
        "description": (
            "Call a tool on an enabled external MCP server. Read-only / preview / worker modes only permit tools "
            "explicitly annotated with `readOnlyHint: true`. Mutating external tools require `allowWrites: true` on "
            "that server and are reported honestly as `externalSideEffect: true, undoable: false`."
        ),
        "args": {
            "serverId": {"type": "string", "required": True},
            "tool": {"type": "string", "required": True},
            "arguments": {"type": "object", "required": False, "default": {}},
        },
        "example": {"serverId": "unity", "tool": "scene_summary", "arguments": {}},
        "errorCodes": [
            "INVALID_ARGUMENT",
            "SCOPE_CHANGED",
            "USER_STEER_PENDING",
            "SERVER_NOT_FOUND",
            "SERVER_DISABLED",
            "TOOL_NOT_FOUND",
            "READ_ONLY_DENIED",
            "MCP_WRITE_DENIED",
            "MCP_TIMEOUT",
            "MCP_TRANSPORT_ERROR",
            "MCP_PROTOCOL_ERROR",
            "MCP_TOOL_ERROR",
        ],
    },
    "mcp.read_resource": {
        "description": "Omit `uri` to list resources exposed by `serverId`; pass `uri` to read bounded redacted resource content.",
        "args": {
            "serverId": {"type": "string", "required": True},
            "uri": {"type": "string", "required": False},
        },
        "example": {"serverId": "godot"},
    },
}

_DEFAULT_MANAGER = McpClientManager()


def _err(code: str, message: str, *, stage: str = "", data: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = dict(data or {})
    payload.setdefault("ok", False)
    payload.setdefault("code", code)
    payload.setdefault("errorCode", code)
    payload.setdefault("error", message)
    if stage:
        payload.setdefault("stage", stage)
    return {
        "ok": False,
        "verified": False,
        "mutated": False,
        "status": "rejected",
        "code": code,
        "errorCode": code,
        "error": message,
        "summary": message,
        "data": payload,
    }


def _ok(
    summary: str,
    data: dict[str, Any],
    *,
    mutated: bool = False,
    verified: bool = True,
    status: str = "verified",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": True,
        "verified": verified,
        "mutated": mutated,
        "status": status,
        "summary": summary,
        "data": data,
    }
    if extra:
        out.update(extra)
    return out


def _check_keys(args: Any, allowed: frozenset[str], stage: str) -> dict[str, Any] | None:
    if not isinstance(args, dict):
        return _err("INVALID_ARGUMENT", f"{stage} 参数必须为对象。", stage=stage)
    extra = sorted(set(args.keys()) - allowed)
    if extra:
        return _err("INVALID_ARGUMENT", f"{stage} 包含不支持的参数：{', '.join(extra)}", stage=stage)
    return None


def _resolve_scope(ctx: dict[str, Any]) -> tuple[str, Path | None, Path | None, dict[str, Any] | None]:
    pid = str(ctx.get("projectId") or "").strip()
    if not pid:
        return "", None, None, _err("SCOPE_CHANGED", "缺少当前工程 projectId，已拒绝访问 MCP 服务。")
    raw_root = ctx.get("projectRoot") or ctx.get("root")
    proj_root = Path(str(raw_root)).resolve() if raw_root else None
    raw_data = ctx.get("dataDir")
    data_dir = Path(str(raw_data)).resolve() if raw_data else (proj_root / ".gamecraft" if proj_root else None)
    return pid, proj_root, data_dir, None


def _get_manager(agent: Any, ctx: dict[str, Any]) -> McpClientManager:
    explicit = ctx.get("mcpClientManager")
    if isinstance(explicit, McpClientManager):
        return explicit
    if agent is not None:
        mgr = getattr(agent, "_mcp_client_manager", None)
        if isinstance(mgr, McpClientManager):
            return mgr
        mgr = McpClientManager()
        try:
            setattr(agent, "_mcp_client_manager", mgr)
            return mgr
        except Exception:
            pass
    return _DEFAULT_MANAGER


def _check_commit_boundary(ctx: dict[str, Any], stage: str) -> dict[str, Any] | None:
    boundary_fn = ctx.get("_checkCommitBoundary")
    if callable(boundary_fn):
        verdict = boundary_fn()
        if isinstance(verdict, dict) and verdict.get("ok") is False:
            code = str(verdict.get("code") or "SCOPE_CHANGED")
            msg = str(verdict.get("error") or verdict.get("message") or verdict.get("summary") or "提交边界已变更，已中止 MCP 调用。")
            return _err(code, msg, stage=stage, data=verdict)
    ctx_ok = ctx.get("context_ok")
    if (callable(ctx_ok) and not ctx_ok()) or ctx_ok is False:
        return _err("SCOPE_CHANGED", "当前工程或会话上下文已失效，已中止 MCP 调用。", stage=stage)
    guard = tasks.check_task_guard(
        ctx,
        stage=stage,
        initial_steering_seq=ctx.get("_initialSteeringSeq"),
    )
    if guard is not None:
        return _err(
            str(guard.get("code") or "USER_STEER_PENDING"),
            str(guard.get("summary") or "检测到新用户指令或上下文变更，已中止 MCP 调用。"),
            stage=stage,
            data=guard,
        )
    return None


def _is_read_only_ctx(ctx: dict[str, Any]) -> bool:
    mode = str(ctx.get("mode") or "agent").strip().lower()
    return bool(mode != "agent" or ctx.get("previewOnly") is True or ctx.get("worker") is True)


def _inline_servers(ctx: dict[str, Any]) -> dict[str, Any] | None:
    raw = ctx.get("mcpServers")
    return raw if isinstance(raw, dict) else None


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if name not in SCHEMAS:
        return _err("UNKNOWN_TOOL", f"未知 MCP 客户端工具：{name}", stage=name)

    pid, proj_root, data_dir, scope_err = _resolve_scope(ctx)
    if scope_err is not None:
        return scope_err

    mgr = _get_manager(agent, ctx)
    inline = _inline_servers(ctx)

    if name == "mcp.servers":
        kerr = _check_keys(args, _SERVERS_ALLOWED_KEYS, name)
        if kerr:
            return kerr
        include_disabled = bool(args.get("includeDisabled", False))
        summaries = mgr.list_server_summaries(data_dir=data_dir, project_root=proj_root, inline_servers=inline)
        if not include_disabled:
            summaries = [s for s in summaries if s.get("enabled")]
        data = {"projectId": pid, "count": len(summaries), "servers": summaries}
        return _ok(f"当前工程已配置 {len(summaries)} 个可用外部 MCP 服务。", data, mutated=False, verified=True, extra=data)

    cfgs = mgr.load_configs(data_dir=data_dir, project_root=proj_root, inline_servers=inline)

    if name == "mcp.list_tools":
        kerr = _check_keys(args, _LIST_TOOLS_ALLOWED_KEYS, name)
        if kerr:
            return kerr
        req_sid = str(args.get("serverId") or "").strip()
        query = str(args.get("query") or "").strip()
        limit = int(args.get("limit", 40)) if isinstance(args.get("limit", 40), int) else 40
        refresh = bool(args.get("refresh", False))

        if req_sid:
            cfg = cfgs.get(req_sid)
            if cfg is None:
                return _err("SERVER_NOT_FOUND", f"未找到外部 MCP 服务：{req_sid}", stage=name)
            if not cfg.enabled:
                return _err("SERVER_DISABLED", f"外部 MCP 服务 '{req_sid}' 当前已禁用。", stage=name)
            target_cfgs = [cfg]
        else:
            target_cfgs = [cfgs[k] for k in sorted(cfgs.keys()) if cfgs[k].enabled]

        all_tools: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for cfg in target_cfgs:
            try:
                found = await mgr.list_tools(pid, cfg, refresh=refresh, query=query, limit=limit)
                all_tools.extend(found)
            except McpTimeoutError as exc:
                errors.append({"serverId": cfg.server_id, "code": "MCP_TIMEOUT", "error": str(exc)})
            except McpProtocolError as exc:
                errors.append({"serverId": cfg.server_id, "code": "MCP_PROTOCOL_ERROR", "error": str(exc)})
            except McpTransportError as exc:
                errors.append({"serverId": cfg.server_id, "code": "MCP_TRANSPORT_ERROR", "error": str(exc)})

        if req_sid and errors and not all_tools:
            e0 = errors[0]
            return _err(e0["code"], e0["error"], stage=name, data={"serverId": req_sid, "errors": errors})

        bounded = all_tools[: max(1, min(100, limit))]
        data = {
            "projectId": pid,
            "count": len(bounded),
            "tools": bounded,
            **({"errors": errors} if errors else {}),
        }
        return _ok(
            f"从 {len(target_cfgs)} 个外部 MCP 服务发现 {len(bounded)} 个工具。",
            data,
            mutated=False,
            verified=True,
            extra=data,
        )

    if name == "mcp.read_resource":
        kerr = _check_keys(args, _RESOURCE_ALLOWED_KEYS, name)
        if kerr:
            return kerr
        sid = str(args.get("serverId") or "").strip()
        if not sid:
            return _err("INVALID_ARGUMENT", "mcp.read_resource 必须提供 serverId。", stage=name)
        cfg = cfgs.get(sid)
        if cfg is None:
            return _err("SERVER_NOT_FOUND", f"未找到外部 MCP 服务：{sid}", stage=name)
        if not cfg.enabled:
            return _err("SERVER_DISABLED", f"外部 MCP 服务 '{sid}' 当前已禁用。", stage=name)
        uri = str(args.get("uri") or "").strip()
        try:
            if not uri:
                resources = await mgr.list_resources(pid, cfg)
                data = {"serverId": sid, "count": len(resources), "resources": resources}
                return _ok(f"外部 MCP 服务 '{sid}' 共有 {len(resources)} 个资源。", data, mutated=False, verified=True, extra=data)
            res = await mgr.read_resource(pid, cfg, uri=uri)
            data = {
                "serverId": sid,
                "uri": uri,
                "text": res["result"]["text"],
                "blocks": res["result"]["blocks"],
                "truncated": res["result"]["truncated"],
            }
            return _ok(f"已读取外部 MCP 资源 '{sid}:{uri}'。", data, mutated=False, verified=True, extra=data)
        except McpTimeoutError as exc:
            return _err("MCP_TIMEOUT", str(exc), stage=name, data={"serverId": sid})
        except McpProtocolError as exc:
            return _err("MCP_PROTOCOL_ERROR", str(exc), stage=name, data={"serverId": sid})
        except McpTransportError as exc:
            return _err("MCP_TRANSPORT_ERROR", str(exc), stage=name, data={"serverId": sid})

    # mcp.call
    kerr = _check_keys(args, _CALL_ALLOWED_KEYS, name)
    if kerr:
        return kerr
    sid = str(args.get("serverId") or "").strip()
    tool_name = str(args.get("tool") or "").strip()
    tool_args = args.get("arguments")
    if tool_args is None:
        tool_args = {}
    if not sid or not tool_name:
        return _err("INVALID_ARGUMENT", "mcp.call 必须提供非空 serverId 与 tool。", stage=name)
    if not isinstance(tool_args, dict):
        return _err("INVALID_ARGUMENT", "mcp.call.arguments 必须为 JSON 对象。", stage=name)

    cfg = cfgs.get(sid)
    if cfg is None:
        return _err("SERVER_NOT_FOUND", f"未找到外部 MCP 服务：{sid}", stage=name)
    if not cfg.enabled:
        return _err("SERVER_DISABLED", f"外部 MCP 服务 '{sid}' 当前已禁用。", stage=name)

    if "_initialSteeringSeq" not in ctx:
        ctx["_initialSteeringSeq"] = tasks.read_steering_seq(ctx)
    b_err = _check_commit_boundary(ctx, name)
    if b_err is not None:
        return b_err

    ro = _is_read_only_ctx(ctx)
    try:
        call_res = await mgr.call_tool(
            pid,
            cfg,
            tool_name=tool_name,
            arguments=tool_args,
            read_only_mode=ro,
            artifact_dir=proj_root / ".gamecraft" / "mcp_images",
            project_root=proj_root,
        )
    except PermissionError as exc:
        msg = str(exc)
        code = "READ_ONLY_DENIED" if ro else "MCP_WRITE_DENIED"
        return _err(code, msg, stage=name, data={"serverId": sid, "tool": tool_name})
    except LookupError as exc:
        return _err("TOOL_NOT_FOUND", str(exc), stage=name, data={"serverId": sid, "tool": tool_name})
    except McpTimeoutError as exc:
        return _err("MCP_TIMEOUT", str(exc), stage=name, data={"serverId": sid, "tool": tool_name})
    except McpProtocolError as exc:
        return _err("MCP_PROTOCOL_ERROR", str(exc), stage=name, data={"serverId": sid, "tool": tool_name})
    except McpTransportError as exc:
        return _err("MCP_TRANSPORT_ERROR", str(exc), stage=name, data={"serverId": sid, "tool": tool_name})

    norm = call_res["result"]
    ext_mut = bool(call_res["externalSideEffect"])
    if norm.get("isError"):
        return _err(
            "MCP_TOOL_ERROR",
            norm.get("text") or f"外部 MCP 工具 '{sid}.{tool_name}' 返回错误。",
            stage=name,
            data={"serverId": sid, "tool": tool_name, "result": norm},
        )

    proj_res = proj_root.resolve()

    def _to_rel_image_path(item: dict[str, Any]) -> str:
        rel = str(item.get("relativePath") or item.get("path") or "").strip().replace("\\", "/")
        if rel and not Path(rel).is_absolute() and not rel.startswith("/"):
            return rel
        raw_saved = str(item.get("savedPath") or "").strip()
        if raw_saved:
            try:
                p = Path(raw_saved).resolve()
                if p.is_relative_to(proj_res):
                    return p.relative_to(proj_res).as_posix()
            except (OSError, ValueError):
                pass
        return ""

    safe_blocks: list[dict[str, Any]] = []
    for blk in (norm.get("blocks") or ()):
        if not isinstance(blk, dict):
            continue
        clean_blk = {k: v for k, v in blk.items() if k != "savedPath"}
        rel_p = _to_rel_image_path(blk)
        if rel_p:
            clean_blk["path"] = rel_p
            clean_blk["relativePath"] = rel_p
        safe_blocks.append(clean_blk)

    data = {
        "serverId": sid,
        "tool": tool_name,
        "readOnlyTool": bool(call_res["readOnlyTool"]),
        "externalSideEffect": ext_mut,
        "undoable": False,
        "verifiedLevel": "external_mcp",
        "text": norm["text"],
        "blocks": safe_blocks,
        **({"structuredContent": norm["structuredContent"]} if "structuredContent" in norm else {}),
        "truncated": norm["truncated"],
    }
    if isinstance(norm.get("savedImages"), list):
        rel_images: list[str] = []
        for item in norm["savedImages"]:
            if isinstance(item, dict):
                rp = _to_rel_image_path(item)
                if rp:
                    rel_images.append(rp)
            elif isinstance(item, str) and item.strip() and not Path(item.strip()).is_absolute():
                rel_images.append(item.strip().replace("\\", "/"))
        if rel_images:
            data["savedImages"] = rel_images
    summary = (
        f"已调用外部只读 MCP 工具 '{sid}.{tool_name}'。"
        if not ext_mut
        else f"已调用外部写入 MCP 工具 '{sid}.{tool_name}'（外部副作用，不支持本地 operation.undo）。"
    )
    return _ok(
        summary,
        data,
        mutated=ext_mut,
        verified=True,
        status="verified",
        extra={**data, "undoable": False},
    )
