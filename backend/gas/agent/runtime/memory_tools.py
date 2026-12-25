"""Batch 3.5 M1 runtime tool handlers for project-isolated long-term memory (production 4-arg async contract)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...memory import ProjectMemoryStore, summarize_project_continuity
from .g0_contracts import ScopeRef, make_error

SCHEMAS: dict[str, str] = {
    "memory.query": "{category?:string, search?:string, limit?:number} query project-scoped long-term memories on demand",
    "memory.continuity": "{limit?:number} read a compact budget-bounded continuity digest for the active project (excludes stale decisions)",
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
    root = ctx.get("projectRoot") or ctx.get("root")
    if root:
        return ProjectMemoryStore(Path(root).resolve() / ".gamecraft" / "memory.sqlite3")
    return None


def _wrap_tx(res: dict[str, Any], *, mutated: bool, summary: str) -> dict[str, Any]:
    ok = bool(res.get("ok"))
    out = dict(res)
    out["ok"] = ok
    out["verified"] = ok
    out["mutated"] = bool(mutated) if ok else False
    out["status"] = "verified" if ok else str(res.get("status") or "rejected")
    out["summary"] = summary
    out["data"] = {k: v for k, v in res.items() if k not in ("data",)}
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
    store = _get_store(ctx)
    if store is None:
        err = make_error(
            "TARGET_UNAVAILABLE",
            name,
            "Project memory store is not configured.",
            scope_ref=ScopeRef(projectId=pid),
        )
        return _wrap_tx(err, mutated=False, summary=err["error"])
    cur_rev = str(ctx.get("sourceRevision") or "")
    engine_kind = str(ctx.get("engineKind") or "roblox")
    if ctx.get("_sourceRevisionDirty") or (not cur_rev and engine_kind in ("web", "mini_wx", "mini_tt")):
        root_raw = ctx.get("projectRoot") or ctx.get("root")
        if root_raw:
            try:
                from ...engines.web.builder import _compute_source_revision

                p_root = Path(root_raw).resolve()
                if p_root.is_dir():
                    cur_rev = _compute_source_revision(p_root)
                    ctx["sourceRevision"] = cur_rev
                    ctx["_sourceRevisionDirty"] = False
            except Exception:
                pass

    if name == "memory.query":
        res = store.query(
            project_id=pid,
            category=str(args.get("category") or ""),
            search=str(args.get("search") or ""),
            current_revision=cur_rev,
            limit=int(args.get("limit") or 20),
        )
        return _wrap_tx(res, mutated=False, summary=f"检索到 {res.get('count', 0)} 条工程 {pid} 记忆。")
    if name == "memory.continuity":
        res = summarize_project_continuity(
            store,
            project_id=pid,
            current_revision=cur_rev,
            limit=int(args.get("limit") or 8),
        )
        return _wrap_tx(res, mutated=False, summary=f"已生成工程 {pid} 续接摘要（有效决定 {len(res.get('keyDecisions') or [])} 条，过期 {res.get('staleCount', 0)} 条）。")
    if name == "memory.remember":
        res = store.remember(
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
        return _wrap_tx(res, mutated=bool(res.get("ok")), summary=f"已保存工程记忆：{res.get('title') or res.get('error', '')}")
    if name == "memory.forget":
        res = store.forget(project_id=pid, memory_id=str(args.get("memoryId") or ""))
        return _wrap_tx(res, mutated=bool(res.get("ok")), summary=f"已遗忘工程记忆：{res.get('memoryId') or res.get('error', '')}")

    err = make_error("TARGET_UNAVAILABLE", name, f"Unknown memory tool: {name}")
    return _wrap_tx(err, mutated=False, summary=err["error"])
