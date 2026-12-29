"""Phase 2 Track C runtime tool handlers for project-isolated long-term memory (4-arg async contract)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sqlite3
from typing import Any

from ...memory import (
    DEFAULT_FRAGMENT_MAX_CHARS,
    DEFAULT_FRAGMENT_MAX_TOKENS,
    DEFAULT_QUERY_MAX_CHARS,
    DEFAULT_QUERY_MAX_TOKENS,
    ProjectMemoryStore,
    resolve_revision,
    summarize_project_continuity,
)
from ...memory.index import normalize_project_root
from .g0_contracts import ScopeRef, make_error

SCHEMAS: dict[str, str] = {
    "memory.query": (
        "{category?:string, search?:string, state?:string, limit?:number, cursor?:string} "
        "query project-scoped long-term memories on demand"
    ),
    "memory.continuity": (
        "{limit?:number} read a compact budget-bounded continuity digest for the active project "
        "(excludes stale and unknown decisions)"
    ),
    "memory.remember": (
        "{category:string, title:string, content:string, tags?:string[], evidenceRefs?:string[], "
        "memoryId?:string, expectedRevision?:number, dependencies?:object[], subjectRef?:string, supersedes?:string} "
        "save a candidate memory scoped strictly to the active project"
    ),
    "memory.forget": "{memoryId:string} mark a project memory as forgotten",
}

LABELS: dict[str, str] = {
    "memory.query": "检索当前工程记忆",
    "memory.continuity": "读取当前工程续接摘要",
    "memory.remember": "写入当前工程记忆",
    "memory.forget": "遗忘指定工程记忆",
}

_READ_TOOLS: frozenset[str] = frozenset({"memory.query", "memory.continuity"})
_WRITE_TOOLS: frozenset[str] = frozenset({"memory.remember", "memory.forget"})


def _get_store(ctx: dict[str, Any], *, create: bool = False) -> ProjectMemoryStore | None:
    """Resolve project memory store.

    Read-only probes (create=False) NEVER create .gamecraft/ or memory.sqlite3.
    Write creation (create=True) is only allowed when memoryEnabled is not False
    and mode is not read-only ('ask').
    """
    store = ctx.get("memoryStore")
    if isinstance(store, ProjectMemoryStore):
        if create and store.read_only:
            return None
        return store

    db_path_raw = ctx.get("memoryDbPath")
    root_raw = ctx.get("projectRoot") or ctx.get("root")
    if db_path_raw:
        target = Path(db_path_raw)
    elif root_raw:
        target = Path(root_raw).resolve() / ".gamecraft" / "memory.sqlite3"
    else:
        return None

    if not create:
        return ProjectMemoryStore.open_readonly(target)

    if ctx.get("memoryEnabled") is False:
        return None
    if str(ctx.get("memoryMode") or "").strip().lower() == "off":
        return None
    if str(ctx.get("mode") or "agent").strip().lower() == "ask":
        return None
    return ProjectMemoryStore(target)


def _wrap_tx(
    res: dict[str, Any],
    *,
    mutated: bool,
    summary: str,
    top_scalars: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Build compact non-redundant tool envelope without duplicating large lists at top level."""
    ok = bool(res.get("ok"))
    data = {k: v for k, v in res.items() if k not in ("data", "ok", "httpStatus")}
    out: dict[str, Any] = {
        "ok": ok,
        "verified": ok,
        "mutated": bool(mutated) if ok else False,
        "status": "verified" if ok else str(res.get("status") or "rejected"),
        "summary": summary,
        "data": data,
    }
    if not ok:
        if "code" in res:
            out["code"] = res["code"]
        if "error" in res:
            out["error"] = res["error"]
    for key in top_scalars:
        if key in res:
            out[key] = res[key]
    return out


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    args = dict(args or {})
    pid = str(ctx.get("projectId") or "").strip()
    if not pid:
        err = make_error(
            "SCOPE_CHANGED",
            name,
            "Active projectId is required for memory access.",
            scope_ref=ScopeRef(projectId=""),
        )
        return _wrap_tx(err, mutated=False, summary=err["error"])

    # Explicit feature-off guard: never open, query, or create DB, and never fall back to old index/session/file notes.
    if ctx.get("memoryEnabled") is False or str(ctx.get("memoryMode") or "").strip().lower() == "off":
        err = make_error(
            "CAPABILITY_DENIED",
            name,
            "Project memory is disabled.",
            scope_ref=ScopeRef(projectId=pid),
            safe_details={"reason": "MEMORY_DISABLED", "invalidationReason": "memory_disabled"},
        )
        err["code"] = "MEMORY_DISABLED"
        err["disabled"] = True
        err["invalidationReason"] = "memory_disabled"
        err["inheritsApprovals"] = False
        if name == "memory.query":
            err.update({"count": 0, "items": [], "nextCursor": "", "hasMore": False, "budgetTruncated": False})
        elif name == "memory.continuity":
            err.update(
                {
                    "memoryCount": 0,
                    "freshCount": 0,
                    "staleCount": 0,
                    "unknownCount": 0,
                    "supersededCount": 0,
                    "staleMemoryIds": [],
                    "unknownMemoryIds": [],
                    "supersededMemoryIds": [],
                    "keyDecisions": [],
                    "recentFixes": [],
                    "entries": [],
                    "budgetTruncated": False,
                }
            )
        return _wrap_tx(err, mutated=False, summary=err["error"], top_scalars=("disabled",))

    if name not in _READ_TOOLS and name not in _WRITE_TOOLS:
        err = make_error("TARGET_UNAVAILABLE", name, f"Unknown memory tool: {name}")
        return _wrap_tx(err, mutated=False, summary=err["error"])

    is_write = name in _WRITE_TOOLS
    mode = str(ctx.get("mode") or "agent").strip().lower()
    if is_write and mode == "ask":
        err = make_error(
            "CAPABILITY_DENIED",
            name,
            "Memory writes are disabled in ask (read-only) mode.",
            scope_ref=ScopeRef(projectId=pid),
            safe_details={"reason": "read_only_mode"},
        )
        return _wrap_tx(err, mutated=False, summary=err["error"])

    db_path_raw = ctx.get("memoryDbPath")
    root_raw = ctx.get("projectRoot") or ctx.get("root")
    candidate_db = (
        Path(db_path_raw)
        if db_path_raw
        else (Path(root_raw).resolve() / ".gamecraft" / "memory.sqlite3" if root_raw else None)
    )
    db_file_exists = bool(candidate_db is not None and candidate_db.is_file())
    try:
        store = _get_store(ctx, create=is_write)
    except (sqlite3.Error, OSError):
        err = make_error(
            "TARGET_UNAVAILABLE",
            name,
            "Project memory database is unreadable or corrupted; continuing in degraded mode.",
            scope_ref=ScopeRef(projectId=pid),
        )
        err["code"] = "MEMORY_DB_CORRUPT"
        err["degraded"] = True
        return _wrap_tx(err, mutated=False, summary=err["error"], top_scalars=("degraded",))

    if store is None and db_file_exists and not isinstance(ctx.get("memoryStore"), ProjectMemoryStore):
        err = make_error(
            "TARGET_UNAVAILABLE",
            name,
            "Project memory database is unreadable or corrupted; continuing in degraded mode.",
            scope_ref=ScopeRef(projectId=pid),
        )
        err["code"] = "MEMORY_DB_CORRUPT"
        err["degraded"] = True
        return _wrap_tx(err, mutated=False, summary=err["error"], top_scalars=("degraded",))

    cur_rev = str(ctx.get("sourceRevision") or "")
    engine_kind = str(ctx.get("engineKind") or "roblox").strip().lower() or "roblox"
    norm_root = normalize_project_root(root_raw)
    prev_pid = str(ctx.get("previousProjectId") or "").strip()
    prev_root = normalize_project_root(ctx.get("previousProjectRoot"))
    project_switched = bool((prev_pid and prev_pid != pid) or (prev_root and norm_root and prev_root != norm_root))

    # Unified revision resolution (non-web engines never fall back to web asset hashing).
    dep_versions: dict[str, str] | None = None
    deleted_refs: list[str] | None = None
    if root_raw and (ctx.get("_sourceRevisionDirty") or engine_kind in ("web", "mini_wx", "mini_tt")):
        rev_info = await asyncio.to_thread(
            resolve_revision,
            {
                "projectId": pid,
                "engineKind": engine_kind,
                "projectRoot": str(root_raw),
                "sourceRevision": cur_rev,
                "studioId": ctx.get("studioId", ""),
                "sceneIdentityKey": ctx.get("sceneIdentityKey", ""),
                "bindingRev": ctx.get("bindingRev", ""),
            },
        )
        if rev_info.get("revision"):
            cur_rev = str(rev_info["revision"])
            ctx["sourceRevision"] = cur_rev
            ctx["_sourceRevisionDirty"] = False
        elif engine_kind in ("web", "mini_wx", "mini_tt"):
            cur_rev = ""
        dep_versions = dict(rev_info.get("dependencyVersions") or {}) or None
        del_list = list(rev_info.get("deletedRefs") or [])
        deleted_refs = del_list or None

    if store is None:
        if name == "memory.query":
            empty = {
                "ok": True,
                "disabled": False,
                "projectId": pid,
                "normalizedProjectRoot": norm_root,
                "projectSwitched": project_switched,
                "dbExists": False,
                "memoryEpoch": 0,
                "searchMode": "none",
                "count": 0,
                "items": [],
                "nextCursor": "",
                "hasMore": False,
                "budgetTruncated": False,
                "inheritsApprovals": False,
            }
            return _wrap_tx(empty, mutated=False, summary=f"工程 {pid} 尚未建立长期记忆库（0 条）。")
        if name == "memory.continuity":
            empty = {
                "ok": True,
                "disabled": False,
                "projectId": pid,
                "normalizedProjectRoot": norm_root,
                "projectSwitched": project_switched,
                "currentRevision": cur_rev,
                "memoryEpoch": 0,
                "authoritative": False,
                "inheritsApprovals": False,
                "dbExists": False,
                "memoryCount": 0,
                "freshCount": 0,
                "staleCount": 0,
                "unknownCount": 0,
                "supersededCount": 0,
                "staleMemoryIds": [],
                "unknownMemoryIds": [],
                "supersededMemoryIds": [],
                "staleHint": "",
                "unknownHint": "",
                "keyDecisions": [],
                "recentFixes": [],
                "entries": [],
                "budgetTruncated": False,
            }
            return _wrap_tx(
                empty,
                mutated=False,
                summary=f"工程 {pid} 尚未建立长期记忆库（有效决定 0 条，过期 0 条）。",
                top_scalars=("staleCount",),
            )
        err = make_error(
            "TARGET_UNAVAILABLE",
            name,
            "Project memory store is not configured.",
            scope_ref=ScopeRef(projectId=pid),
        )
        return _wrap_tx(err, mutated=False, summary=err["error"])

    if name == "memory.query":
        try:
            res = await asyncio.to_thread(
                store.query,
                project_id=pid,
                category=str(args.get("category") or ""),
                search=str(args.get("search") or ""),
                state=str(args.get("state") or ""),
                current_revision=cur_rev,
                limit=int(args.get("limit") or 20),
                cursor=str(args.get("cursor") or ""),
                dependency_versions=dep_versions,
                deleted_refs=deleted_refs,
                project_root=norm_root or None,
                memory_enabled=True,
                max_chars=DEFAULT_QUERY_MAX_CHARS,
                max_tokens=DEFAULT_QUERY_MAX_TOKENS,
            )
        except (sqlite3.Error, OSError):
            err = make_error(
                "TARGET_UNAVAILABLE",
                name,
                "Project memory database is unreadable or corrupted; continuing in degraded mode.",
                scope_ref=ScopeRef(projectId=pid),
            )
            err["code"] = "MEMORY_DB_CORRUPT"
            err["degraded"] = True
            return _wrap_tx(err, mutated=False, summary=err["error"], top_scalars=("degraded",))
        if project_switched and isinstance(res, dict):
            res["projectSwitched"] = True
        summary = (
            f"检索到 {res.get('count', 0)} 条工程 {pid} 记忆。"
            if res.get("ok")
            else str(res.get("error") or "记忆检索失败。")
        )
        return _wrap_tx(res, mutated=False, summary=summary)

    if name == "memory.continuity":
        try:
            res = await asyncio.to_thread(
                summarize_project_continuity,
                store,
                project_id=pid,
                current_revision=cur_rev,
                limit=int(args.get("limit") or 8),
                max_chars=DEFAULT_FRAGMENT_MAX_CHARS,
                max_tokens=DEFAULT_FRAGMENT_MAX_TOKENS,
                dependency_versions=dep_versions,
                deleted_refs=deleted_refs,
                project_root=norm_root or None,
                memory_enabled=True,
            )
        except (sqlite3.Error, OSError):
            err = make_error(
                "TARGET_UNAVAILABLE",
                name,
                "Project memory database is unreadable or corrupted; continuing in degraded mode.",
                scope_ref=ScopeRef(projectId=pid),
            )
            err["code"] = "MEMORY_DB_CORRUPT"
            err["degraded"] = True
            return _wrap_tx(err, mutated=False, summary=err["error"], top_scalars=("degraded",))
        if project_switched and isinstance(res, dict):
            res["projectSwitched"] = True
        summary = (
            f"已生成工程 {pid} 续接摘要（有效决定 {len(res.get('keyDecisions') or [])} 条，"
            f"过期 {res.get('staleCount', 0)} 条，未知 {res.get('unknownCount', 0)} 条）。"
            if res.get("ok")
            else str(res.get("error") or "读取工程续接摘要失败。")
        )
        return _wrap_tx(res, mutated=False, summary=summary, top_scalars=("staleCount",))

    if name == "memory.remember":
        # Models are strictly forbidden from self-asserting confirmed or verified_fact authority.
        req_authority = args.get("authority")
        if req_authority is not None and str(req_authority).strip():
            norm_auth = str(req_authority).strip().lower()
            if norm_auth in ("confirmed", "verified_fact"):
                err = make_error(
                    "CAPABILITY_DENIED",
                    name,
                    f"memory.remember cannot set authority='{norm_auth}'; only user_ui or host_receipt may confirm facts.",
                    scope_ref=ScopeRef(projectId=pid, engineKind=engine_kind, sourceRevision=cur_rev),
                    safe_details={"reason": "authority_elevation_denied", "requestedAuthority": norm_auth},
                )
                return _wrap_tx(err, mutated=False, summary=err["error"])

        expected_rev_raw = args.get("expectedRevision")
        expected_rev: int | None = None
        if expected_rev_raw is not None:
            if type(expected_rev_raw) is not int or expected_rev_raw < 1:
                err = make_error(
                    "UNVERIFIED",
                    name,
                    "expectedRevision must be a positive integer.",
                    scope_ref=ScopeRef(projectId=pid),
                )
                return _wrap_tx(err, mutated=False, summary=err["error"])
            expected_rev = expected_rev_raw

        deps = args.get("dependencies") if isinstance(args.get("dependencies"), list) else None
        res = await asyncio.to_thread(
            store.remember,
            project_id=pid,
            category=str(args.get("category") or "journal"),
            title=str(args.get("title") or ""),
            content=str(args.get("content") or ""),
            engine_kind=engine_kind,
            source_revision=cur_rev,
            tags=args.get("tags") if isinstance(args.get("tags"), list) else None,
            evidence_refs=args.get("evidenceRefs") if isinstance(args.get("evidenceRefs"), list) else None,
            memory_id=str(args.get("memoryId") or "").strip() or None,
            expected_revision=expected_rev,
            request_id=str(args.get("requestId") or ctx.get("idempotencyKey") or ""),
            authority="candidate",
            authority_source="model",
            subject_ref=str(args.get("subjectRef") or "").strip(),
            supersedes=str(args.get("supersedes") or "").strip(),
            source_turn_id=str(ctx.get("runId") or ""),
            dependencies=deps,
            project_root=norm_root or None,
        )
        return _wrap_tx(
            res,
            mutated=bool(res.get("ok")),
            summary=f"已保存工程记忆：{res.get('title')}" if res.get("ok") else str(res.get("error") or "保存记忆失败。"),
        )

    if name == "memory.forget":
        res = await asyncio.to_thread(
            store.forget,
            project_id=pid,
            memory_id=str(args.get("memoryId") or ""),
            request_id=str(args.get("requestId") or ctx.get("idempotencyKey") or ""),
            project_root=norm_root or None,
        )
        return _wrap_tx(
            res,
            mutated=bool(res.get("ok")),
            summary=f"已遗忘工程记忆：{res.get('memoryId')}" if res.get("ok") else str(res.get("error") or "遗忘记忆失败。"),
        )

    err = make_error("TARGET_UNAVAILABLE", name, f"Unknown memory tool: {name}")
    return _wrap_tx(err, mutated=False, summary=err["error"])
