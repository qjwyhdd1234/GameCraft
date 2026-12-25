"""Batch 3.5 M1 runtime tool handlers for project-isolated long-term memory."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...memory import ProjectMemoryStore, summarize_project_continuity
from .g0_contracts import ScopeRef, make_error

SCHEMAS: dict[str, str] = {
    "memory.query": "{category?:string, search?:string, limit?:number} query project-scoped long-term memories",
    "memory.continuity": "{limit?:number} read a compact continuity digest for the active project",
    "memory.remember": "{category:string, title:string, content:string, tags?:string[], evidenceRefs?:string[], memoryId?:string} save a verified memory scoped strictly to the active project",
    "memory.forget": "{memoryId:string} mark a project memory as forgotten",
}

LABELS: dict[str, str] = {
    "memory.query": "检索当前工程记忆",
    "memory.continuity": "读取当前工程续接摘要",
    "memory.remember": "写入当前工程记忆",
    "memory.forget": "遗忘指定工程记忆",
}


def _get_store(ctx: dict[str, Any]) -> ProjectMemoryStore | None:
    store = ctx.get("memoryStore")
    if isinstance(store, ProjectMemoryStore):
        return store
    db_path = ctx.get("memoryDbPath")
    if db_path:
        return ProjectMemoryStore(db_path)
    root = ctx.get("projectRoot")
    if root:
        return ProjectMemoryStore(Path(root).resolve() / ".gamecraft" / "memory.sqlite3")
    return None


def invoke(name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    pid = str(ctx.get("projectId") or "").strip()
    if not pid:
        return make_error(
            "SCOPE_CHANGED",
            name,
            "Active projectId is required for memory access.",
            scope_ref=ScopeRef(projectId=""),
        )
    store = _get_store(ctx)
    if store is None:
        return make_error(
            "TARGET_UNAVAILABLE",
            name,
            "Project memory store is not configured.",
            scope_ref=ScopeRef(projectId=pid),
        )
    cur_rev = str(ctx.get("sourceRevision") or "")
    engine_kind = str(ctx.get("engineKind") or "roblox")

    if name == "memory.query":
        return store.query(
            project_id=pid,
            category=str(args.get("category") or ""),
            search=str(args.get("search") or ""),
            current_revision=cur_rev,
            limit=int(args.get("limit") or 20),
        )
    if name == "memory.continuity":
        return summarize_project_continuity(
            store,
            project_id=pid,
            current_revision=cur_rev,
            limit=int(args.get("limit") or 8),
        )
    if name == "memory.remember":
        return store.remember(
            project_id=pid,
            category=str(args.get("category") or "journal"),
            title=str(args.get("title") or ""),
            content=str(args.get("content") or ""),
            engine_kind=engine_kind,
            source_revision=cur_rev,
            tags=args.get("tags") if isinstance(args.get("tags"), list) else None,
            evidence_refs=args.get("evidenceRefs") if isinstance(args.get("evidenceRefs"), list) else None,
            memory_id=str(args.get("memoryId") or "").strip() or None,
        )
    if name == "memory.forget":
        return store.forget(project_id=pid, memory_id=str(args.get("memoryId") or ""))

    return make_error("TARGET_UNAVAILABLE", name, f"Unknown memory tool: {name}")
