"""Batch 3.5 M1: Project-isolated SQLite memory store with fail-closed scope guard."""

from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

from ..agent.runtime.g0_contracts import ScopeRef, make_error

MEMORY_CATEGORIES: frozenset[str] = frozenset(
    {
        "decision",
        "architecture",
        "asset",
        "bug_fix",
        "preference",
        "journal",
        "milestone",
    }
)


class ProjectMemoryStore:
    """Local SQLite store enforcing strict project_id isolation and revision freshness.

    Fail-closed rules (G0 / P0-02):
    - Empty project_id is ALWAYS rejected for read, write, query, and forget.
    - Cross-project reads/writes are impossible because every SQL predicate binds project_id.
    - Stale entries (whose source_revision != current_revision when provided) are flagged explicitly.
    """

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS project_memories (
                    memory_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    engine_kind TEXT NOT NULL DEFAULT 'roblox',
                    category TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    source_revision TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    evidence_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    forgotten INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_pm_project_active
                ON project_memories (project_id, forgotten, updated_at DESC)
                """
            )
            conn.commit()

    @staticmethod
    def _validate_project_id(project_id: str, stage: str) -> dict[str, Any] | None:
        pid = str(project_id or "").strip()
        if not pid:
            return make_error(
                "SCOPE_CHANGED",
                stage,
                "Active project_id is required; private memory access is blocked when project scope is empty.",
                scope_ref=ScopeRef(projectId=""),
                retryable=False,
                mutated=False,
                verified=False,
                next_available_actions=["select_active_project"],
            )
        return None

    def remember(
        self,
        *,
        project_id: str,
        category: str,
        title: str,
        content: str,
        engine_kind: str = "roblox",
        source_revision: str = "",
        tags: list[str] | None = None,
        evidence_refs: list[str] | None = None,
        memory_id: str | None = None,
    ) -> dict[str, Any]:
        err = self._validate_project_id(project_id, "memory.remember")
        if err is not None:
            return err
        pid = str(project_id).strip()
        cat = str(category or "journal").strip().lower()
        if cat not in MEMORY_CATEGORIES:
            cat = "journal"
        ttl = str(title or "").strip()
        body = str(content or "").strip()
        if not ttl or not body:
            return make_error(
                "UNVERIFIED",
                "memory.remember",
                "Both title and content are required to save a project memory.",
                scope_ref=ScopeRef(projectId=pid, engineKind=engine_kind, sourceRevision=source_revision),
            )
        mid = str(memory_id or f"mem_{uuid.uuid4().hex[:12]}").strip()
        now = time.time()
        tags_list = [str(t).strip() for t in (tags or []) if str(t).strip()]
        ev_list = [str(e).strip() for e in (evidence_refs or []) if str(e).strip()]
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT project_id FROM project_memories WHERE memory_id = ?",
                (mid,),
            ).fetchone()
            if existing is not None and str(existing["project_id"]) != pid:
                return make_error(
                    "SCOPE_CHANGED",
                    "memory.remember",
                    f"Memory {mid} belongs to another project and cannot be modified from project {pid}.",
                    scope_ref=ScopeRef(projectId=pid, engineKind=engine_kind, sourceRevision=source_revision),
                )
            if existing is not None:
                conn.execute(
                    """
                    UPDATE project_memories
                    SET engine_kind = ?, category = ?, title = ?, content = ?,
                        source_revision = ?, tags_json = ?, evidence_json = ?,
                        updated_at = ?, forgotten = 0
                    WHERE memory_id = ? AND project_id = ?
                    """,
                    (
                        str(engine_kind or "roblox"),
                        cat,
                        ttl,
                        body,
                        str(source_revision or ""),
                        json.dumps(tags_list, ensure_ascii=False),
                        json.dumps(ev_list, ensure_ascii=False),
                        now,
                        mid,
                        pid,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO project_memories (
                        memory_id, project_id, engine_kind, category, title, content,
                        source_revision, tags_json, evidence_json, created_at, updated_at, forgotten
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        mid,
                        pid,
                        str(engine_kind or "roblox"),
                        cat,
                        ttl,
                        body,
                        str(source_revision or ""),
                        json.dumps(tags_list, ensure_ascii=False),
                        json.dumps(ev_list, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
            conn.commit()
        return {
            "ok": True,
            "memoryId": mid,
            "projectId": pid,
            "engineKind": str(engine_kind or "roblox"),
            "category": cat,
            "title": ttl,
            "sourceRevision": str(source_revision or ""),
            "updatedAt": now,
        }

    def query(
        self,
        *,
        project_id: str,
        category: str = "",
        search: str = "",
        current_revision: str = "",
        limit: int = 20,
        include_forgotten: bool = False,
    ) -> dict[str, Any]:
        err = self._validate_project_id(project_id, "memory.query")
        if err is not None:
            return err
        pid = str(project_id).strip()
        clauses = ["project_id = ?"]
        params: list[Any] = [pid]
        if not include_forgotten:
            clauses.append("forgotten = 0")
        if category and str(category).strip():
            clauses.append("category = ?")
            params.append(str(category).strip().lower())
        if search and str(search).strip():
            like = f"%{str(search).strip()}%"
            clauses.append("(title LIKE ? OR content LIKE ? OR tags_json LIKE ?)")
            params.extend([like, like, like])
        lim = max(1, min(100, int(limit or 20)))
        sql = (
            "SELECT * FROM project_memories WHERE "
            + " AND ".join(clauses)
            + " ORDER BY updated_at DESC LIMIT ?"
        )
        params.append(lim)
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        cur_rev = str(current_revision or "").strip()
        items: list[dict[str, Any]] = []
        for r in rows:
            rev = str(r["source_revision"] or "").strip()
            cat = str(r["category"])
            # User preferences persist across code revisions unless explicitly updated;
            # code/design/bug/build memories become stale when sourceRevision changes.
            stale = bool(cat != "preference" and cur_rev and rev and rev != cur_rev)
            items.append(
                {
                    "memoryId": str(r["memory_id"]),
                    "projectId": str(r["project_id"]),
                    "engineKind": str(r["engine_kind"]),
                    "category": str(r["category"]),
                    "title": str(r["title"]),
                    "content": str(r["content"]),
                    "sourceRevision": rev,
                    "stale": stale,
                    "tags": json.loads(r["tags_json"] or "[]"),
                    "evidenceRefs": json.loads(r["evidence_json"] or "[]"),
                    "createdAt": float(r["created_at"]),
                    "updatedAt": float(r["updated_at"]),
                    "forgotten": bool(r["forgotten"]),
                }
            )
        return {
            "ok": True,
            "projectId": pid,
            "count": len(items),
            "items": items,
        }

    def forget(self, *, project_id: str, memory_id: str) -> dict[str, Any]:
        err = self._validate_project_id(project_id, "memory.forget")
        if err is not None:
            return err
        pid = str(project_id).strip()
        mid = str(memory_id or "").strip()
        if not mid:
            return make_error(
                "UNVERIFIED",
                "memory.forget",
                "memory_id is required.",
                scope_ref=ScopeRef(projectId=pid),
            )
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT project_id FROM project_memories WHERE memory_id = ?",
                (mid,),
            ).fetchone()
            if row is None:
                return make_error(
                    "TARGET_UNAVAILABLE",
                    "memory.forget",
                    f"Memory {mid} was not found.",
                    scope_ref=ScopeRef(projectId=pid),
                )
            if str(row["project_id"]) != pid:
                return make_error(
                    "SCOPE_CHANGED",
                    "memory.forget",
                    f"Memory {mid} belongs to another project and cannot be forgotten from {pid}.",
                    scope_ref=ScopeRef(projectId=pid),
                )
            conn.execute(
                "UPDATE project_memories SET forgotten = 1, updated_at = ? WHERE memory_id = ? AND project_id = ?",
                (time.time(), mid, pid),
            )
            conn.commit()
        return {"ok": True, "projectId": pid, "memoryId": mid, "forgotten": True}


def _compact_excerpt(text: str, max_len: int = 160) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max(1, max_len - 1)].rstrip() + "…"


def summarize_project_continuity(
    store: ProjectMemoryStore,
    *,
    project_id: str,
    current_revision: str = "",
    limit: int = 8,
    max_chars: int = 3600,
) -> dict[str, Any]:
    """Build a compact, budget-bounded continuity digest strictly scoped to project_id.

    Stale memories (sourceRevision != current_revision) are excluded from active
    keyDecisions / recentFixes and never dumped verbatim into the L1 digest.
    """
    res = store.query(project_id=project_id, current_revision=current_revision, limit=limit)
    if not res.get("ok"):
        return res
    items = list(res.get("items") or [])
    fresh_items = [it for it in items if not it.get("stale")]
    stale_items = [it for it in items if it.get("stale")]
    decisions = [
        _compact_excerpt(it["title"], 96)
        for it in fresh_items
        if it.get("category") in ("decision", "architecture")
    ][:4]
    recent_fixes = [
        _compact_excerpt(it["title"], 96)
        for it in fresh_items
        if it.get("category") == "bug_fix"
    ][:3]

    budget = max(600, int(max_chars or 3600))
    used = 0
    compact_entries: list[dict[str, Any]] = []
    truncated = False
    for it in fresh_items:
        entry = {
            "memoryId": it["memoryId"],
            "category": it["category"],
            "title": _compact_excerpt(it["title"], 96),
            "excerpt": _compact_excerpt(it.get("content", ""), 160),
            "sourceRevision": it.get("sourceRevision", ""),
            "stale": False,
        }
        est = len(json.dumps(entry, ensure_ascii=False))
        if used + est > budget:
            truncated = True
            break
        compact_entries.append(entry)
        used += est

    return {
        "ok": True,
        "projectId": str(project_id).strip(),
        "currentRevision": str(current_revision or "").strip(),
        "authoritative": False,
        "memoryCount": len(items),
        "freshCount": len(fresh_items),
        "staleCount": len(stale_items),
        "staleMemoryIds": [it["memoryId"] for it in stale_items[:8]],
        "staleHint": (
            "检测到工程磁盘源码已更新，部分历史记忆已过期；请先重新读取当前文件确认最新数值，切勿凭旧记忆覆盖或回滚。"
            if stale_items
            else ""
        ),
        "keyDecisions": decisions,
        "recentFixes": recent_fixes,
        "entries": compact_entries,
        "budgetTruncated": truncated,
    }
