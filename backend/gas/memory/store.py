"""Phase 2 Track C: Project-isolated SQLite memory store with CAS, side-table metadata,
short-CJK-safe search, revision/dependency freshness, and budgeted fragments."""

from __future__ import annotations

import asyncio
import base64
from contextlib import contextmanager
import hashlib
import json
import math
import sqlite3
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Iterator

from ..agent.runtime.g0_contracts import ScopeRef, make_error

SCHEMA_VERSION = 2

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

VALID_AUTHORITIES: frozenset[str] = frozenset({"candidate", "confirmed", "verified_fact", "legacy"})
ELEVATED_AUTHORITIES: frozenset[str] = frozenset({"confirmed", "verified_fact"})
VALID_VISIBILITIES: frozenset[str] = frozenset({"project", "session"})
VALID_ORIGINS: frozenset[str] = frozenset({"model", "user_ui", "host_receipt", "legacy", "system"})
VALID_STORED_STATES: frozenset[str] = frozenset({"active", "superseded", "conflict", "forgotten"})
VALID_EFFECTIVE_STATES: frozenset[str] = frozenset(
    {"fresh", "stale", "unknown", "superseded", "conflict", "forgotten"}
)
VALID_DEP_MODES: frozenset[str] = frozenset({"hard", "soft"})
VALID_PATCH_FIELDS: frozenset[str] = frozenset(
    {
        "title",
        "content",
        "category",
        "tags",
        "evidenceRefs",
        "authority",
        "visibility",
        "subjectRef",
        "dependencies",
        "state",
        "sourceRevision",
    }
)

DEFAULT_FRAGMENT_MAX_CHARS = 2400
DEFAULT_FRAGMENT_MAX_TOKENS = 800
DEFAULT_QUERY_MAX_CHARS = 4000
DEFAULT_QUERY_MAX_TOKENS = 1200


def estimate_tokens(text: str) -> int:
    """Deterministic zero-dependency conservative token estimate for mixed CJK/ASCII."""
    if not text:
        return 0
    cjk = 0
    other = 0
    for ch in text:
        cp = ord(ch)
        if (
            0x4E00 <= cp <= 0x9FFF
            or 0x3400 <= cp <= 0x4DBF
            or 0x3000 <= cp <= 0x303F
            or 0xFF00 <= cp <= 0xFFEF
            or 0x3040 <= cp <= 0x30FF
            or 0xAC00 <= cp <= 0xD7AF
        ):
            cjk += 1
        else:
            other += 1
    return cjk + math.ceil(other / 3.5)


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _encode_cursor(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(token: str) -> dict[str, Any] | None:
    if not token or not isinstance(token, str):
        return None
    try:
        pad = "=" * ((4 - len(token) % 4) % 4)
        data = base64.urlsafe_b64decode((token + pad).encode("ascii"))
        obj = json.loads(data.decode("utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _query_digest(category: str, search: str, state: str, current_revision: str, include_forgotten: bool) -> str:
    raw = f"{category}|{search}|{state}|{current_revision}|{int(include_forgotten)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _json_len(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


def _compact_excerpt(text: str, max_len: int = 160) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max(1, max_len - 1)].rstrip() + "…"


def _normalize_dependencies(raw_deps: Any) -> list[dict[str, str]]:
    if not raw_deps or not isinstance(raw_deps, list):
        return []
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in raw_deps[:32]:
        if not isinstance(item, dict):
            continue
        skind = str(item.get("sourceKind") or item.get("kind") or "file").strip().lower() or "file"
        sref = str(item.get("sourceRef") or item.get("ref") or "").strip()
        if not sref:
            continue
        key = (skind, sref)
        if key in seen:
            continue
        seen.add(key)
        sver = str(item.get("sourceVersion") or item.get("version") or "").strip()
        mode = str(item.get("dependencyMode") or item.get("mode") or "hard").strip().lower()
        if mode not in VALID_DEP_MODES:
            mode = "hard"
        out.append(
            {
                "sourceKind": skind,
                "sourceRef": sref,
                "sourceVersion": sver,
                "dependencyMode": mode,
            }
        )
    return out


def _scope_get(scope: Any, key: str, default: Any = "") -> Any:
    if isinstance(scope, dict):
        return scope.get(key, default)
    return getattr(scope, key, default)


def _sqlite_ro_uri(path: Path) -> str:
    resolved = path.resolve().as_posix()
    encoded = urllib.parse.quote(resolved, safe="/:")
    return f"file:{encoded}?mode=ro"


class ProjectMemoryStore:
    """Local SQLite store enforcing strict project_id isolation, CAS locking,
    side-table metadata/dependencies/events/generations, and revision/dependency freshness.

    Fail-closed rules:
    - Empty project_id is ALWAYS rejected for read, write, query, and forget.
    - Cross-project reads/writes are impossible because every SQL predicate binds project_id.
    - Unknown/unverifiable revision or hard dependencies produce state='unknown', never 'fresh'.
    - Forgotten entries are permanently non-resurrectable and have recallable content scrubbed.
    """

    def __init__(self, db_path: str | Path, *, read_only: bool = False) -> None:
        self.db_path = Path(db_path)
        self.read_only = bool(read_only)
        self._lock = threading.RLock()
        self._has_side_tables = False
        self._fts_available = False
        self.migration_backup_path: str = ""
        self.migration_degraded: bool = False
        if self.read_only:
            if not self.db_path.is_file():
                raise FileNotFoundError(f"Memory database does not exist: {self.db_path}")
            self._probe_schema_readonly()
        else:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._init_db()

    @classmethod
    def open_readonly(cls, db_path: str | Path) -> ProjectMemoryStore | None:
        """Open an existing memory database read-only without creating files or directories."""
        p = Path(db_path)
        if not p.is_file():
            return None
        try:
            return cls(p, read_only=True)
        except (OSError, sqlite3.Error):
            return None

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        if self.read_only:
            conn = sqlite3.connect(_sqlite_ro_uri(self.db_path), uri=True, check_same_thread=False)
        else:
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            if self.read_only:
                yield conn
            else:
                with conn:
                    yield conn
        finally:
            conn.close()

    def _table_exists(self, conn: sqlite3.Connection, name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name = ?",
            (name,),
        ).fetchone()
        return row is not None

    def _probe_schema_readonly(self) -> None:
        with self._lock, self._connect() as conn:
            self._has_side_tables = (
                self._table_exists(conn, "memory_meta")
                and self._table_exists(conn, "memory_dependencies")
                and self._table_exists(conn, "memory_events")
                and self._table_exists(conn, "memory_generation")
            )
            self._fts_available = self._table_exists(conn, "project_memories_fts")

    def _backup_before_migration(self) -> str:
        backup_path = self.db_path.parent / f"{self.db_path.name}.bak.pre_v{SCHEMA_VERSION}"
        if backup_path.exists():
            return str(backup_path)
        src = sqlite3.connect(str(self.db_path), check_same_thread=False)
        dst = sqlite3.connect(str(backup_path), check_same_thread=False)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return str(backup_path)

    def _init_db(self) -> None:
        with self._lock:
            # Check whether an existing legacy DB requires consistent backup before migration.
            if self.db_path.is_file() and self.db_path.stat().st_size > 0:
                needs_backup = False
                with self._connect() as check_conn:
                    has_pm = self._table_exists(check_conn, "project_memories")
                    if has_pm:
                        cnt = check_conn.execute("SELECT COUNT(*) FROM project_memories").fetchone()[0]
                        has_gen = self._table_exists(check_conn, "memory_generation")
                        if not has_gen:
                            needs_backup = cnt > 0
                        else:
                            min_ver_row = check_conn.execute(
                                "SELECT MIN(schema_version) FROM memory_generation"
                            ).fetchone()
                            min_ver = min_ver_row[0] if min_ver_row and min_ver_row[0] is not None else SCHEMA_VERSION
                            if int(min_ver) < SCHEMA_VERSION and cnt > 0:
                                needs_backup = True
                if needs_backup:
                    try:
                        self.migration_backup_path = self._backup_before_migration()
                    except sqlite3.Error:
                        self.migration_degraded = True
                        raise

            with self._connect() as conn:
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
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_pm_project_eligible
                    ON project_memories (project_id, forgotten, source_revision, updated_at DESC, memory_id DESC)
                    """
                )
                # Side tables (idempotent migration, zero breakage on raw 12-column inserts)
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS memory_meta (
                        project_id TEXT NOT NULL,
                        memory_id TEXT NOT NULL,
                        rev INTEGER NOT NULL DEFAULT 1,
                        state TEXT NOT NULL DEFAULT 'active',
                        origin TEXT NOT NULL DEFAULT 'legacy',
                        authority TEXT NOT NULL DEFAULT 'legacy',
                        visibility TEXT NOT NULL DEFAULT 'project',
                        subject_ref TEXT NOT NULL DEFAULT '',
                        source_turn_id TEXT NOT NULL DEFAULT '',
                        confirmed_at REAL,
                        supersedes TEXT NOT NULL DEFAULT '',
                        last_validated_at REAL,
                        PRIMARY KEY (project_id, memory_id)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS memory_dependencies (
                        project_id TEXT NOT NULL,
                        memory_id TEXT NOT NULL,
                        source_kind TEXT NOT NULL,
                        source_ref TEXT NOT NULL,
                        source_version TEXT NOT NULL DEFAULT '',
                        dependency_mode TEXT NOT NULL DEFAULT 'hard',
                        PRIMARY KEY (project_id, memory_id, source_kind, source_ref)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS memory_events (
                        project_id TEXT NOT NULL,
                        event_id TEXT NOT NULL,
                        memory_id TEXT NOT NULL,
                        from_rev INTEGER NOT NULL DEFAULT 0,
                        to_rev INTEGER NOT NULL DEFAULT 0,
                        event_kind TEXT NOT NULL,
                        op_ref TEXT NOT NULL DEFAULT '',
                        time REAL NOT NULL,
                        PRIMARY KEY (project_id, event_id)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS memory_generation (
                        project_id TEXT PRIMARY KEY,
                        memory_epoch INTEGER NOT NULL DEFAULT 1,
                        index_epoch INTEGER NOT NULL DEFAULT 0,
                        schema_version INTEGER NOT NULL DEFAULT 2,
                        last_applied_event TEXT NOT NULL DEFAULT ''
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_mm_project_state
                    ON memory_meta (project_id, state)
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_md_project_mem
                    ON memory_dependencies (project_id, memory_id)
                    """
                )
                # Backfill missing generation rows for legacy projects
                conn.execute(
                    """
                    INSERT OR IGNORE INTO memory_generation (project_id, memory_epoch, index_epoch, schema_version, last_applied_event)
                    SELECT DISTINCT project_id, 1, 0, ?, '' FROM project_memories
                    """,
                    (SCHEMA_VERSION,),
                )
                conn.execute(
                    "UPDATE memory_generation SET schema_version = ? WHERE schema_version < ?",
                    (SCHEMA_VERSION, SCHEMA_VERSION),
                )
                # Optional FTS5 trigram search index; failure never blocks normal queries.
                try:
                    conn.execute(
                        """
                        CREATE VIRTUAL TABLE IF NOT EXISTS project_memories_fts
                        USING fts5(memory_id UNINDEXED, project_id UNINDEXED, title, content, tags_text, tokenize='trigram')
                        """
                    )
                    self._fts_available = True
                except sqlite3.Error:
                    self._fts_available = False

                integrity = conn.execute("PRAGMA integrity_check").fetchone()
                if not integrity or str(integrity[0]).lower() != "ok":
                    self.migration_degraded = True
                    raise sqlite3.DatabaseError(f"SQLite integrity check failed: {integrity[0] if integrity else 'empty'}")
                self._has_side_tables = True

    @staticmethod
    def _validate_project_id(project_id: str, stage: str) -> dict[str, Any] | None:
        pid = str(project_id or "").strip()
        if not pid:
            err = make_error(
                "SCOPE_CHANGED",
                stage,
                "Active project_id is required; private memory access is blocked when project scope is empty.",
                scope_ref=ScopeRef(projectId=""),
                retryable=False,
                mutated=False,
                verified=False,
                next_available_actions=["select_active_project"],
            )
            err["httpStatus"] = 400
            return err
        return None

    def _bump_generation(self, conn: sqlite3.Connection, pid: str, event_id: str) -> int:
        row = conn.execute(
            "SELECT memory_epoch FROM memory_generation WHERE project_id = ?",
            (pid,),
        ).fetchone()
        next_epoch = (int(row["memory_epoch"]) if row is not None else 0) + 1
        conn.execute(
            """
            INSERT INTO memory_generation (project_id, memory_epoch, index_epoch, schema_version, last_applied_event)
            VALUES (?, ?, 0, ?, ?)
            ON CONFLICT(project_id) DO UPDATE SET
                memory_epoch = excluded.memory_epoch,
                schema_version = excluded.schema_version,
                last_applied_event = excluded.last_applied_event
            """,
            (pid, next_epoch, SCHEMA_VERSION, event_id),
        )
        return next_epoch

    def get_generation(self, project_id: str) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        if not pid or not self._has_side_tables:
            return {"memoryEpoch": 0, "indexEpoch": 0, "schemaVersion": SCHEMA_VERSION if self._has_side_tables else 1}
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT memory_epoch, index_epoch, schema_version, last_applied_event FROM memory_generation WHERE project_id = ?",
                (pid,),
            ).fetchone()
        if row is None:
            return {"memoryEpoch": 0, "indexEpoch": 0, "schemaVersion": SCHEMA_VERSION}
        return {
            "memoryEpoch": int(row["memory_epoch"]),
            "indexEpoch": int(row["index_epoch"]),
            "schemaVersion": int(row["schema_version"]),
            "lastAppliedEvent": str(row["last_applied_event"] or ""),
        }

    def _fts_upsert(
        self,
        conn: sqlite3.Connection,
        *,
        memory_id: str,
        project_id: str,
        title: str,
        content: str,
        tags_list: list[str],
    ) -> None:
        if not self._fts_available:
            return
        try:
            conn.execute(
                "DELETE FROM project_memories_fts WHERE project_id = ? AND memory_id = ?",
                (project_id, memory_id),
            )
            conn.execute(
                "INSERT INTO project_memories_fts (memory_id, project_id, title, content, tags_text) VALUES (?, ?, ?, ?, ?)",
                (memory_id, project_id, title, content, " ".join(tags_list)),
            )
        except sqlite3.Error:
            pass

    def _fts_delete(self, conn: sqlite3.Connection, *, project_id: str, memory_id: str) -> None:
        if not self._fts_available:
            return
        try:
            conn.execute(
                "DELETE FROM project_memories_fts WHERE project_id = ? AND memory_id = ?",
                (project_id, memory_id),
            )
        except sqlite3.Error:
            pass

    def _fetch_dependencies_map(
        self,
        conn: sqlite3.Connection,
        project_id: str,
        memory_ids: list[str],
    ) -> dict[str, list[dict[str, str]]]:
        if not self._has_side_tables or not memory_ids:
            return {}
        out: dict[str, list[dict[str, str]]] = {}
        chunk_size = 200
        for i in range(0, len(memory_ids), chunk_size):
            chunk = memory_ids[i : i + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT memory_id, source_kind, source_ref, source_version, dependency_mode "
                f"FROM memory_dependencies WHERE project_id = ? AND memory_id IN ({placeholders})",
                (project_id, *chunk),
            ).fetchall()
            for r in rows:
                out.setdefault(str(r["memory_id"]), []).append(
                    {
                        "sourceKind": str(r["source_kind"]),
                        "sourceRef": str(r["source_ref"]),
                        "sourceVersion": str(r["source_version"]),
                        "dependencyMode": str(r["dependency_mode"]),
                    }
                )
        return out

    @staticmethod
    def _evaluate_state(
        *,
        forgotten: bool,
        meta_state: str,
        category: str,
        source_revision: str,
        current_revision: str,
        dependencies: list[dict[str, str]],
        dependency_versions: dict[str, str] | None,
    ) -> tuple[str, bool]:
        """Return (effective_state, is_stale).

        Strict rule: missing current_revision / source_revision or unverifiable hard dependency
        always returns ('unknown', False), never ('fresh', False).
        """
        if forgotten or meta_state == "forgotten":
            return "forgotten", False
        if meta_state == "superseded":
            return "superseded", False
        if meta_state == "conflict":
            return "conflict", False

        hard_deps = [d for d in dependencies if d.get("dependencyMode") == "hard"]
        if hard_deps:
            if not dependency_versions:
                return "unknown", False
            saw_unknown = False
            for d in hard_deps:
                ref = d.get("sourceRef", "")
                expected_ver = d.get("sourceVersion", "")
                if ref not in dependency_versions:
                    saw_unknown = True
                    continue
                actual_ver = str(dependency_versions.get(ref) or "")
                if not actual_ver or not expected_ver:
                    saw_unknown = True
                    continue
                if actual_ver != expected_ver:
                    return "stale", True
            if saw_unknown:
                return "unknown", False

        # Preferences persist across code revisions unless explicitly invalidated by hard dep / user edit.
        if category == "preference":
            return "fresh", False

        cur_rev = str(current_revision or "").strip()
        src_rev = str(source_revision or "").strip()
        if not cur_rev or not src_rev:
            return "unknown", False
        if src_rev != cur_rev:
            return "stale", True
        return "fresh", False

    def _row_to_item(
        self,
        r: sqlite3.Row,
        *,
        current_revision: str,
        dependencies: list[dict[str, str]],
        dependency_versions: dict[str, str] | None,
    ) -> dict[str, Any]:
        keys = set(r.keys())
        meta_rev = int(r["meta_rev"]) if "meta_rev" in keys and r["meta_rev"] is not None else 1
        meta_state = str(r["meta_state"]) if "meta_state" in keys and r["meta_state"] else "active"
        origin = str(r["meta_origin"]) if "meta_origin" in keys and r["meta_origin"] else "legacy"
        authority = str(r["meta_authority"]) if "meta_authority" in keys and r["meta_authority"] else "legacy"
        visibility = str(r["meta_visibility"]) if "meta_visibility" in keys and r["meta_visibility"] else "project"
        subject_ref = str(r["meta_subject_ref"]) if "meta_subject_ref" in keys and r["meta_subject_ref"] else ""
        supersedes = str(r["meta_supersedes"]) if "meta_supersedes" in keys and r["meta_supersedes"] else ""
        confirmed_at = float(r["meta_confirmed_at"]) if "meta_confirmed_at" in keys and r["meta_confirmed_at"] is not None else None
        last_validated_at = (
            float(r["meta_last_validated_at"]) if "meta_last_validated_at" in keys and r["meta_last_validated_at"] is not None else None
        )
        forgotten = bool(r["forgotten"])
        rev = str(r["source_revision"] or "").strip()
        cat = str(r["category"])
        eff_state, stale = self._evaluate_state(
            forgotten=forgotten,
            meta_state=meta_state,
            category=cat,
            source_revision=rev,
            current_revision=current_revision,
            dependencies=dependencies,
            dependency_versions=dependency_versions,
        )
        return {
            "memoryId": str(r["memory_id"]),
            "projectId": str(r["project_id"]),
            "engineKind": str(r["engine_kind"]),
            "category": cat,
            "title": str(r["title"]),
            "content": str(r["content"]),
            "sourceRevision": rev,
            "rev": meta_rev,
            "state": eff_state,
            "storedState": meta_state,
            "origin": origin,
            "authority": authority,
            "visibility": visibility,
            "subjectRef": subject_ref,
            "supersedes": supersedes,
            "confirmedAt": confirmed_at,
            "lastValidatedAt": last_validated_at,
            "dependencies": dependencies,
            "stale": stale,
            "tags": json.loads(r["tags_json"] or "[]"),
            "evidenceRefs": json.loads(r["evidence_json"] or "[]"),
            "createdAt": float(r["created_at"]),
            "updatedAt": float(r["updated_at"]),
            "forgotten": forgotten,
        }

    def _select_prefix(self) -> str:
        if self._has_side_tables:
            return (
                "SELECT pm.*, "
                "COALESCE(mm.rev, 1) AS meta_rev, "
                "COALESCE(mm.state, 'active') AS meta_state, "
                "COALESCE(mm.origin, 'legacy') AS meta_origin, "
                "COALESCE(mm.authority, 'legacy') AS meta_authority, "
                "COALESCE(mm.visibility, 'project') AS meta_visibility, "
                "COALESCE(mm.subject_ref, '') AS meta_subject_ref, "
                "COALESCE(mm.supersedes, '') AS meta_supersedes, "
                "mm.confirmed_at AS meta_confirmed_at, "
                "mm.last_validated_at AS meta_last_validated_at "
                "FROM project_memories pm "
                "LEFT JOIN memory_meta mm ON mm.project_id = pm.project_id AND mm.memory_id = pm.memory_id"
            )
        return "SELECT pm.* FROM project_memories pm"

    def _check_idempotent_event(self, conn: sqlite3.Connection, pid: str, request_id: str) -> sqlite3.Row | None:
        rid = str(request_id or "").strip()
        if not rid or not self._has_side_tables:
            return None
        return conn.execute(
            "SELECT event_id, memory_id, from_rev, to_rev, event_kind, time FROM memory_events WHERE project_id = ? AND event_id = ?",
            (pid, rid),
        ).fetchone()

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
        expected_revision: int | None = None,
        request_id: str = "",
        authority: str | None = None,
        authority_source: str = "model",
        visibility: str = "project",
        subject_ref: str = "",
        source_turn_id: str = "",
        dependencies: list[dict[str, Any]] | None = None,
        supersedes: str = "",
        state: str = "active",
    ) -> dict[str, Any]:
        if self.read_only:
            err = make_error("CAPABILITY_DENIED", "memory.remember", "Memory store is opened read-only.")
            err["httpStatus"] = 403
            return err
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
            e = make_error(
                "UNVERIFIED",
                "memory.remember",
                "Both title and content are required to save a project memory.",
                scope_ref=ScopeRef(projectId=pid, engineKind=engine_kind, sourceRevision=source_revision),
            )
            e["httpStatus"] = 400
            return e

        src = str(authority_source or "model").strip().lower()
        if src not in VALID_ORIGINS:
            src = "model"
        if authority is not None and str(authority).strip():
            req_auth = str(authority).strip().lower()
            if req_auth not in VALID_AUTHORITIES:
                e = make_error(
                    "UNVERIFIED",
                    "memory.remember",
                    f"Invalid authority value: {req_auth}",
                    scope_ref=ScopeRef(projectId=pid, engineKind=engine_kind, sourceRevision=source_revision),
                )
                e["httpStatus"] = 400
                return e
            if req_auth in ELEVATED_AUTHORITIES and src not in ("user_ui", "host_receipt"):
                e = make_error(
                    "CAPABILITY_DENIED",
                    "memory.remember",
                    f"Caller ({src}) cannot set authority='{req_auth}'. Only user_ui or host_receipt may confirm facts.",
                    scope_ref=ScopeRef(projectId=pid, engineKind=engine_kind, sourceRevision=source_revision),
                    safe_details={"reason": "authority_elevation_denied", "requestedAuthority": req_auth},
                )
                e["httpStatus"] = 403
                return e
            resolved_auth = req_auth
        else:
            resolved_auth = "confirmed" if src == "user_ui" else ("verified_fact" if src == "host_receipt" else "candidate")

        vis = str(visibility or "project").strip().lower()
        if vis not in VALID_VISIBILITIES:
            vis = "project"
        stored_state = str(state or "active").strip().lower()
        if stored_state not in ("active", "conflict"):
            stored_state = "active"

        mid = str(memory_id or f"mem_{uuid.uuid4().hex[:12]}").strip()
        now = time.time()
        tags_list = [str(t).strip() for t in (tags or []) if str(t).strip()]
        ev_list = [str(e).strip() for e in (evidence_refs or []) if str(e).strip()]
        deps_list = _normalize_dependencies(dependencies)
        req_id = str(request_id or "").strip()
        event_id = req_id or f"ev_{uuid.uuid4().hex[:12]}"
        confirmed_at = now if resolved_auth == "confirmed" else None
        last_validated_at = now if (source_revision and resolved_auth == "verified_fact") else None

        with self._lock, self._connect() as conn:
            idem = self._check_idempotent_event(conn, pid, req_id)
            if idem is not None:
                gen = conn.execute("SELECT memory_epoch FROM memory_generation WHERE project_id = ?", (pid,)).fetchone()
                return {
                    "ok": True,
                    "memoryId": str(idem["memory_id"]),
                    "projectId": pid,
                    "rev": int(idem["to_rev"]),
                    "memoryEpoch": int(gen["memory_epoch"]) if gen else 0,
                    "idempotentReplay": True,
                    "httpStatus": 200,
                }

            existing = conn.execute(
                "SELECT project_id, forgotten FROM project_memories WHERE memory_id = ?",
                (mid,),
            ).fetchone()
            if existing is not None and str(existing["project_id"]) != pid:
                e = make_error(
                    "SCOPE_CHANGED",
                    "memory.remember",
                    f"Memory {mid} belongs to another project and cannot be modified from project {pid}.",
                    scope_ref=ScopeRef(projectId=pid, engineKind=engine_kind, sourceRevision=source_revision),
                )
                e["httpStatus"] = 403
                return e

            if existing is not None and int(existing["forgotten"]) == 1:
                e = make_error(
                    "STAGING_CONFLICT",
                    "memory.remember",
                    f"Memory {mid} has been forgotten and cannot be overwritten or resurrected.",
                    scope_ref=ScopeRef(projectId=pid, engineKind=engine_kind, sourceRevision=source_revision),
                    safe_details={"reason": "memory_forgotten", "memoryId": mid},
                    next_available_actions=["create_new_memory"],
                )
                e["httpStatus"] = 409
                return e

            if existing is not None:
                meta_row = conn.execute(
                    "SELECT rev, state, authority, confirmed_at FROM memory_meta WHERE project_id = ? AND memory_id = ?",
                    (pid, mid),
                ).fetchone()
                cur_rev_num = int(meta_row["rev"]) if meta_row is not None else 1
                if expected_revision is not None and int(expected_revision) != cur_rev_num:
                    e = make_error(
                        "STALE_REVISION",
                        "memory.remember",
                        f"Memory {mid} revision conflict: expected {expected_revision}, current is {cur_rev_num}.",
                        scope_ref=ScopeRef(projectId=pid, engineKind=engine_kind, sourceRevision=source_revision),
                        safe_details={
                            "reason": "revision_conflict",
                            "memoryId": mid,
                            "expectedRevision": int(expected_revision),
                            "currentRevision": cur_rev_num,
                        },
                        next_available_actions=["reload_memory"],
                    )
                    e["httpStatus"] = 409
                    return e

                # Atomic CAS update on non-forgotten row
                upd = conn.execute(
                    """
                    UPDATE project_memories
                    SET engine_kind = ?, category = ?, title = ?, content = ?,
                        source_revision = ?, tags_json = ?, evidence_json = ?,
                        updated_at = ?
                    WHERE memory_id = ? AND project_id = ? AND forgotten = 0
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
                if upd.rowcount != 1:
                    e = make_error(
                        "STAGING_CONFLICT",
                        "memory.remember",
                        f"Memory {mid} could not be updated (forgotten or modified concurrently).",
                        scope_ref=ScopeRef(projectId=pid),
                        safe_details={"reason": "cas_failed", "memoryId": mid},
                    )
                    e["httpStatus"] = 409
                    return e

                next_rev_num = cur_rev_num + 1
                if meta_row is not None:
                    mm_upd = conn.execute(
                        """
                        UPDATE memory_meta
                        SET rev = ?, state = ?, origin = ?, authority = ?, visibility = ?,
                            subject_ref = ?, source_turn_id = ?, confirmed_at = ?,
                            supersedes = ?, last_validated_at = ?
                        WHERE project_id = ? AND memory_id = ? AND rev = ?
                        """,
                        (
                            next_rev_num,
                            stored_state,
                            src,
                            resolved_auth,
                            vis,
                            str(subject_ref or ""),
                            str(source_turn_id or ""),
                            confirmed_at if confirmed_at is not None else meta_row["confirmed_at"],
                            str(supersedes or ""),
                            last_validated_at,
                            pid,
                            mid,
                            cur_rev_num,
                        ),
                    )
                    if mm_upd.rowcount != 1:
                        raise sqlite3.IntegrityError("Concurrent memory_meta revision conflict")
                else:
                    conn.execute(
                        """
                        INSERT INTO memory_meta (
                            project_id, memory_id, rev, state, origin, authority, visibility,
                            subject_ref, source_turn_id, confirmed_at, supersedes, last_validated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            pid, mid, next_rev_num, stored_state, src, resolved_auth, vis,
                            str(subject_ref or ""), str(source_turn_id or ""),
                            confirmed_at, str(supersedes or ""), last_validated_at,
                        ),
                    )
                from_rev_num = cur_rev_num
                event_kind = "update"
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
                from_rev_num = 0
                next_rev_num = 1
                conn.execute(
                    """
                    INSERT INTO memory_meta (
                        project_id, memory_id, rev, state, origin, authority, visibility,
                        subject_ref, source_turn_id, confirmed_at, supersedes, last_validated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pid, mid, next_rev_num, stored_state, src, resolved_auth, vis,
                        str(subject_ref or ""), str(source_turn_id or ""),
                        confirmed_at, str(supersedes or ""), last_validated_at,
                    ),
                )
                event_kind = "create"

            if supersedes and supersedes != mid:
                conn.execute(
                    "UPDATE memory_meta SET state = 'superseded' WHERE project_id = ? AND memory_id = ? AND state != 'forgotten'",
                    (pid, str(supersedes)),
                )

            if dependencies is not None:
                conn.execute("DELETE FROM memory_dependencies WHERE project_id = ? AND memory_id = ?", (pid, mid))
                if deps_list:
                    conn.executemany(
                        """
                        INSERT OR REPLACE INTO memory_dependencies
                        (project_id, memory_id, source_kind, source_ref, source_version, dependency_mode)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        [(pid, mid, d["sourceKind"], d["sourceRef"], d["sourceVersion"], d["dependencyMode"]) for d in deps_list],
                    )

            conn.execute(
                """
                INSERT INTO memory_events (project_id, event_id, memory_id, from_rev, to_rev, event_kind, op_ref, time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, event_id, mid, from_rev_num, next_rev_num, event_kind, req_id, now),
            )
            epoch = self._bump_generation(conn, pid, event_id)
            self._fts_upsert(conn, memory_id=mid, project_id=pid, title=ttl, content=body, tags_list=tags_list)

        return {
            "ok": True,
            "memoryId": mid,
            "projectId": pid,
            "engineKind": str(engine_kind or "roblox"),
            "category": cat,
            "title": ttl,
            "sourceRevision": str(source_revision or ""),
            "rev": next_rev_num,
            "authority": resolved_auth,
            "origin": src,
            "visibility": vis,
            "state": stored_state,
            "memoryEpoch": epoch,
            "updatedAt": now,
            "httpStatus": 200,
        }

    def _search_clause(
        self,
        conn: sqlite3.Connection,
        *,
        pid: str,
        search: str,
    ) -> tuple[str, list[Any], str]:
        """Build parameterized search clause handling 1-2 char CJK terms, symbols, and %/_ literally."""
        term = str(search or "").strip()
        if not term:
            return "", [], "all"
        escaped = _escape_like(term)
        like = f"%{escaped}%"
        literal_sql = (
            "(pm.memory_id = ? OR pm.title LIKE ? ESCAPE '\\' OR pm.content LIKE ? ESCAPE '\\' "
            "OR pm.tags_json LIKE ? ESCAPE '\\'"
        )
        params: list[Any] = [term, like, like, like]
        if self._has_side_tables:
            literal_sql += " OR COALESCE(mm.subject_ref, '') LIKE ? ESCAPE '\\'"
            params.append(like)
        literal_sql += ")"

        # Fuse FTS5 trigram only when available and query length >= 3; literal always remains included
        # so short Chinese terms (1-2 chars), exact symbols, and raw-inserted rows are never dropped.
        if self._fts_available and len(term) >= 3 and not any(ch in term for ch in ('"', '*', '^', '(', ')', ':')):
            try:
                fts_rows = conn.execute(
                    "SELECT memory_id FROM project_memories_fts WHERE project_id = ? AND project_memories_fts MATCH ? LIMIT 200",
                    (pid, f'"{term}"'),
                ).fetchall()
                if fts_rows:
                    ids = [str(r["memory_id"]) for r in fts_rows]
                    ph = ",".join("?" for _ in ids)
                    return f"(({literal_sql}) OR pm.memory_id IN ({ph}))", [*params, *ids], "fts5+literal"
            except sqlite3.Error:
                pass
        return literal_sql, params, "literal"

    def query(
        self,
        *,
        project_id: str,
        category: str = "",
        search: str = "",
        current_revision: str = "",
        state: str = "",
        limit: int = 20,
        cursor: str = "",
        include_forgotten: bool = False,
        include_superseded: bool = False,
        eligible_only: bool = False,
        dependency_versions: dict[str, str] | None = None,
        max_chars: int = DEFAULT_QUERY_MAX_CHARS,
        max_tokens: int = DEFAULT_QUERY_MAX_TOKENS,
    ) -> dict[str, Any]:
        err = self._validate_project_id(project_id, "memory.query")
        if err is not None:
            return err
        pid = str(project_id).strip()
        cat_f = str(category or "").strip().lower()
        search_f = str(search or "").strip()
        state_f = str(state or "").strip().lower()
        cur_rev = str(current_revision or "").strip()
        lim = max(1, min(100, int(limit or 20)))

        with self._lock, self._connect() as conn:
            gen_row = (
                conn.execute("SELECT memory_epoch FROM memory_generation WHERE project_id = ?", (pid,)).fetchone()
                if self._has_side_tables
                else None
            )
            epoch = int(gen_row["memory_epoch"]) if gen_row is not None else 0
            q_sig = _query_digest(cat_f, search_f, state_f, cur_rev, include_forgotten)

            cursor_ts: float | None = None
            cursor_id: str | None = None
            if cursor:
                cur_obj = _decode_cursor(cursor)
                if (
                    not cur_obj
                    or cur_obj.get("pid") != pid
                    or cur_obj.get("q") != q_sig
                    or int(cur_obj.get("epoch", -1)) != epoch
                ):
                    e = make_error(
                        "STALE_REVISION",
                        "memory.query",
                        "Pagination cursor is invalid or expired due to memory or scope change.",
                        scope_ref=ScopeRef(projectId=pid, sourceRevision=cur_rev),
                        safe_details={"reason": "cursor_expired"},
                        next_available_actions=["requery_without_cursor"],
                    )
                    e["httpStatus"] = 409
                    return e
                cursor_ts = float(cur_obj["ts"])
                cursor_id = str(cur_obj["id"])

            clauses = ["pm.project_id = ?"]
            params: list[Any] = [pid]
            if not include_forgotten and state_f != "forgotten":
                clauses.append("pm.forgotten = 0")
            elif state_f == "forgotten":
                clauses.append("pm.forgotten = 1")
            if self._has_side_tables and not include_superseded and state_f != "superseded":
                clauses.append("COALESCE(mm.state, 'active') NOT IN ('superseded', 'forgotten')" if state_f != "forgotten" else "1=1")
            if cat_f:
                clauses.append("pm.category = ?")
                params.append(cat_f)
            if eligible_only and cur_rev:
                clauses.append("(pm.category = 'preference' OR pm.source_revision = ?)")
                params.append(cur_rev)

            search_sql, search_params, search_mode = self._search_clause(conn, pid=pid, search=search_f)
            if search_sql:
                clauses.append(search_sql)
                params.extend(search_params)

            if cursor_ts is not None and cursor_id is not None:
                clauses.append("(pm.updated_at < ? OR (pm.updated_at = ? AND pm.memory_id < ?))")
                params.extend([cursor_ts, cursor_ts, cursor_id])

            base_sql = self._select_prefix() + " WHERE " + " AND ".join(clauses) + " ORDER BY pm.updated_at DESC, pm.memory_id DESC"
            # Fetch in bounded batches so post-filters (state / hard dependencies) never starve top-K
            batch_size = min(200, max(lim * 2, 40))
            scan_cap = 600
            scanned = 0
            offset = 0
            matched_items: list[dict[str, Any]] = []
            last_emitted_row: tuple[float, str] | None = None
            more_available = False

            while scanned < scan_cap and len(matched_items) < lim + 1:
                rows = conn.execute(
                    base_sql + " LIMIT ? OFFSET ?",
                    (*params, batch_size, offset),
                ).fetchall()
                if not rows:
                    break
                scanned += len(rows)
                offset += len(rows)
                mids = [str(r["memory_id"]) for r in rows]
                deps_map = self._fetch_dependencies_map(conn, pid, mids)
                for r in rows:
                    item = self._row_to_item(
                        r,
                        current_revision=cur_rev,
                        dependencies=deps_map.get(str(r["memory_id"]), []),
                        dependency_versions=dependency_versions,
                    )
                    if state_f and state_f != "active" and item["state"] != state_f:
                        continue
                    if state_f == "active" and item["state"] in ("superseded", "forgotten"):
                        continue
                    matched_items.append(item)
                    if len(matched_items) >= lim + 1:
                        more_available = True
                        break
                if len(rows) < batch_size:
                    break

        # Enforce character & token page budget without splitting an item mid-sentence.
        char_budget = max(400, int(max_chars or DEFAULT_QUERY_MAX_CHARS))
        token_budget = max(120, int(max_tokens or DEFAULT_QUERY_MAX_TOKENS))
        has_extra = len(matched_items) > lim or more_available
        candidates = matched_items[:lim]
        page_items: list[dict[str, Any]] = []
        budget_truncated = False
        overhead = 220
        used_chars = overhead
        used_tokens = estimate_tokens(" " * overhead)
        for it in candidates:
            serialized = json.dumps(it, ensure_ascii=False, separators=(",", ":"))
            it_chars = len(serialized)
            it_tokens = estimate_tokens(serialized)
            if page_items and (used_chars + it_chars > char_budget or used_tokens + it_tokens > token_budget):
                budget_truncated = True
                has_extra = True
                break
            page_items.append(it)
            used_chars += it_chars + 1
            used_tokens += it_tokens
            last_emitted_row = (float(it["updatedAt"]), str(it["memoryId"]))

        next_cursor = ""
        if has_extra and last_emitted_row is not None:
            next_cursor = _encode_cursor(
                {
                    "pid": pid,
                    "q": q_sig,
                    "epoch": epoch,
                    "ts": last_emitted_row[0],
                    "id": last_emitted_row[1],
                }
            )

        return {
            "ok": True,
            "projectId": pid,
            "memoryEpoch": epoch,
            "searchMode": search_mode,
            "count": len(page_items),
            "items": page_items,
            "nextCursor": next_cursor,
            "budgetTruncated": budget_truncated,
            "hasMore": bool(next_cursor),
            "httpStatus": 200,
        }

    def forget(
        self,
        *,
        project_id: str,
        memory_id: str,
        request_id: str = "",
    ) -> dict[str, Any]:
        if self.read_only:
            err = make_error("CAPABILITY_DENIED", "memory.forget", "Memory store is opened read-only.")
            err["httpStatus"] = 403
            return err
        err = self._validate_project_id(project_id, "memory.forget")
        if err is not None:
            return err
        pid = str(project_id).strip()
        mid = str(memory_id or "").strip()
        if not mid:
            e = make_error("UNVERIFIED", "memory.forget", "memory_id is required.", scope_ref=ScopeRef(projectId=pid))
            e["httpStatus"] = 400
            return e
        now = time.time()
        req_id = str(request_id or "").strip()
        event_id = req_id or f"ev_{uuid.uuid4().hex[:12]}"

        with self._lock, self._connect() as conn:
            idem = self._check_idempotent_event(conn, pid, req_id)
            if idem is not None:
                gen = conn.execute("SELECT memory_epoch FROM memory_generation WHERE project_id = ?", (pid,)).fetchone()
                return {
                    "ok": True,
                    "projectId": pid,
                    "memoryId": str(idem["memory_id"]),
                    "forgotten": True,
                    "rev": int(idem["to_rev"]),
                    "memoryEpoch": int(gen["memory_epoch"]) if gen else 0,
                    "idempotentReplay": True,
                    "httpStatus": 200,
                }

            row = conn.execute(
                "SELECT project_id, forgotten FROM project_memories WHERE memory_id = ?",
                (mid,),
            ).fetchone()
            if row is None:
                e = make_error(
                    "TARGET_UNAVAILABLE",
                    "memory.forget",
                    f"Memory {mid} was not found.",
                    scope_ref=ScopeRef(projectId=pid),
                )
                e["httpStatus"] = 404
                return e
            if str(row["project_id"]) != pid:
                e = make_error(
                    "SCOPE_CHANGED",
                    "memory.forget",
                    f"Memory {mid} belongs to another project and cannot be forgotten from {pid}.",
                    scope_ref=ScopeRef(projectId=pid),
                )
                e["httpStatus"] = 403
                return e

            meta_row = conn.execute(
                "SELECT rev FROM memory_meta WHERE project_id = ? AND memory_id = ?",
                (pid, mid),
            ).fetchone()
            cur_rev_num = int(meta_row["rev"]) if meta_row is not None else 1
            next_rev_num = cur_rev_num + (0 if int(row["forgotten"]) == 1 else 1)

            # Scrub recallable plaintext content, tags, and evidence upon logical forget.
            conn.execute(
                """
                UPDATE project_memories
                SET forgotten = 1, title = '[forgotten]', content = '', tags_json = '[]',
                    evidence_json = '[]', updated_at = ?
                WHERE memory_id = ? AND project_id = ?
                """,
                (now, mid, pid),
            )
            if meta_row is not None:
                conn.execute(
                    "UPDATE memory_meta SET rev = ?, state = 'forgotten' WHERE project_id = ? AND memory_id = ?",
                    (next_rev_num, pid, mid),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO memory_meta (
                        project_id, memory_id, rev, state, origin, authority, visibility,
                        subject_ref, source_turn_id, confirmed_at, supersedes, last_validated_at
                    ) VALUES (?, ?, ?, 'forgotten', 'user_ui', 'legacy', 'project', '', '', NULL, '', NULL)
                    """,
                    (pid, mid, next_rev_num),
                )
            conn.execute("DELETE FROM memory_dependencies WHERE project_id = ? AND memory_id = ?", (pid, mid))
            conn.execute(
                """
                INSERT INTO memory_events (project_id, event_id, memory_id, from_rev, to_rev, event_kind, op_ref, time)
                VALUES (?, ?, ?, ?, ?, 'forget', ?, ?)
                """,
                (pid, event_id, mid, cur_rev_num, next_rev_num, req_id, now),
            )
            epoch = self._bump_generation(conn, pid, event_id)
            self._fts_delete(conn, project_id=pid, memory_id=mid)

        return {
            "ok": True,
            "projectId": pid,
            "memoryId": mid,
            "forgotten": True,
            "rev": next_rev_num,
            "memoryEpoch": epoch,
            "httpStatus": 200,
        }

    def update_memory(
        self,
        *,
        project_id: str,
        memory_id: str,
        patch: dict[str, Any],
        expected_revision: int,
        request_id: str = "",
        authority_source: str = "user_ui",
        current_revision: str = "",
    ) -> dict[str, Any]:
        """CAS-protected user/host update on an existing non-forgotten memory entry."""
        if self.read_only:
            err = make_error("CAPABILITY_DENIED", "memory.update", "Memory store is opened read-only.")
            err["httpStatus"] = 403
            return err
        err = self._validate_project_id(project_id, "memory.update")
        if err is not None:
            return err
        pid = str(project_id).strip()
        mid = str(memory_id or "").strip()
        if not mid:
            e = make_error("UNVERIFIED", "memory.update", "memory_id is required.", scope_ref=ScopeRef(projectId=pid))
            e["httpStatus"] = 400
            return e
        if not isinstance(patch, dict):
            e = make_error("UNVERIFIED", "memory.update", "patch must be an object.", scope_ref=ScopeRef(projectId=pid))
            e["httpStatus"] = 400
            return e
        unknown_keys = sorted(set(patch) - VALID_PATCH_FIELDS)
        if unknown_keys:
            e = make_error(
                "UNVERIFIED",
                "memory.update",
                f"Disallowed patch fields: {', '.join(unknown_keys)}",
                scope_ref=ScopeRef(projectId=pid),
            )
            e["httpStatus"] = 400
            return e
        if type(expected_revision) is not int or expected_revision < 1:
            e = make_error(
                "UNVERIFIED",
                "memory.update",
                "expectedRevision must be a positive integer.",
                scope_ref=ScopeRef(projectId=pid),
            )
            e["httpStatus"] = 400
            return e

        req_id = str(request_id or "").strip()
        with self._lock, self._connect() as conn:
            idem = self._check_idempotent_event(conn, pid, req_id)
            if idem is not None:
                gen = conn.execute("SELECT memory_epoch FROM memory_generation WHERE project_id = ?", (pid,)).fetchone()
                return {
                    "ok": True,
                    "projectId": pid,
                    "memoryId": str(idem["memory_id"]),
                    "rev": int(idem["to_rev"]),
                    "memoryEpoch": int(gen["memory_epoch"]) if gen else 0,
                    "idempotentReplay": True,
                    "httpStatus": 200,
                }
            row = conn.execute(
                self._select_prefix() + " WHERE pm.memory_id = ?",
                (mid,),
            ).fetchone()
            if row is None:
                e = make_error(
                    "TARGET_UNAVAILABLE",
                    "memory.update",
                    f"Memory {mid} was not found.",
                    scope_ref=ScopeRef(projectId=pid),
                )
                e["httpStatus"] = 404
                return e
            if str(row["project_id"]) != pid:
                e = make_error(
                    "SCOPE_CHANGED",
                    "memory.update",
                    f"Memory {mid} belongs to another project.",
                    scope_ref=ScopeRef(projectId=pid),
                )
                e["httpStatus"] = 403
                return e
            deps_map = self._fetch_dependencies_map(conn, pid, [mid])
            cur = self._row_to_item(
                row,
                current_revision=current_revision,
                dependencies=deps_map.get(mid, []),
                dependency_versions=None,
            )

        if cur["forgotten"]:
            e = make_error(
                "STAGING_CONFLICT",
                "memory.update",
                f"Memory {mid} has been forgotten and cannot be modified.",
                scope_ref=ScopeRef(projectId=pid),
                safe_details={"reason": "memory_forgotten", "memoryId": mid},
            )
            e["httpStatus"] = 409
            return e

        return self.remember(
            project_id=pid,
            memory_id=mid,
            category=str(patch.get("category", cur["category"])),
            title=str(patch.get("title", cur["title"])),
            content=str(patch.get("content", cur["content"])),
            engine_kind=cur["engineKind"],
            source_revision=str(patch.get("sourceRevision", cur["sourceRevision"])),
            tags=patch["tags"] if isinstance(patch.get("tags"), list) else cur["tags"],
            evidence_refs=patch["evidenceRefs"] if isinstance(patch.get("evidenceRefs"), list) else cur["evidenceRefs"],
            expected_revision=expected_revision,
            request_id=req_id,
            authority=str(patch["authority"]) if "authority" in patch and patch["authority"] is not None else cur["authority"],
            authority_source=authority_source,
            visibility=str(patch.get("visibility", cur["visibility"])),
            subject_ref=str(patch.get("subjectRef", cur["subjectRef"])),
            dependencies=patch["dependencies"] if "dependencies" in patch else None,
            state=str(patch.get("state", cur["storedState"])),
        )


def summarize_project_continuity(
    store: ProjectMemoryStore,
    *,
    project_id: str,
    current_revision: str = "",
    limit: int = 8,
    max_chars: int = DEFAULT_FRAGMENT_MAX_CHARS,
    max_tokens: int = DEFAULT_FRAGMENT_MAX_TOKENS,
    dependency_versions: dict[str, str] | None = None,
    authority_filter: frozenset[str] | set[str] | None = None,
) -> dict[str, Any]:
    """Build a compact, budget-bounded continuity digest strictly scoped to project_id.

    CRITICAL FIX (C-05): Filter project_id, forgotten=0, non-superseded, and eligible revisions
    in SQL BEFORE sorting and LIMIT so older stale entries never crowd out fresh decisions.
    CRITICAL FIX (C-03): When current_revision is empty or hard dependencies are unverifiable,
    items are marked state='unknown' (freshCount=0), never 'fresh'.
    """
    err = ProjectMemoryStore._validate_project_id(project_id, "memory.continuity")
    if err is not None:
        return err
    pid = str(project_id).strip()
    cur_rev = str(current_revision or "").strip()
    lim = max(1, min(50, int(limit or 8)))

    fresh_items: list[dict[str, Any]] = []
    stale_items: list[dict[str, Any]] = []
    unknown_items: list[dict[str, Any]] = []
    epoch = 0

    with store._lock, store._connect() as conn:
        if store._has_side_tables:
            g = conn.execute("SELECT memory_epoch FROM memory_generation WHERE project_id = ?", (pid,)).fetchone()
            epoch = int(g["memory_epoch"]) if g is not None else 0

        base_filters = ["pm.project_id = ?", "pm.forgotten = 0"]
        base_params: list[Any] = [pid]
        if store._has_side_tables:
            base_filters.append("COALESCE(mm.state, 'active') NOT IN ('superseded', 'forgotten')")
            if authority_filter:
                auth_vals = sorted(str(a).strip().lower() for a in authority_filter if str(a).strip())
                if auth_vals:
                    ph = ",".join("?" for _ in auth_vals)
                    base_filters.append(f"COALESCE(mm.authority, 'legacy') IN ({ph})")
                    base_params.extend(auth_vals)
        elif authority_filter:
            # Legacy schema without memory_meta has only 'legacy' authority.
            if "legacy" not in {str(a).strip().lower() for a in authority_filter}:
                base_filters.append("1=0")

        sel = store._select_prefix()

        if cur_rev:
            # 1) Eligible-first SQL scan using idx_pm_project_eligible so stale entries never crowd out valid ones.
            elig_sql = (
                sel
                + " WHERE "
                + " AND ".join([*base_filters, "pm.source_revision = ?"])
                + " ORDER BY pm.updated_at DESC, pm.memory_id DESC LIMIT ?"
            )
            pref_sql = (
                sel
                + " WHERE "
                + " AND ".join([*base_filters, "pm.category = 'preference'"])
                + " ORDER BY pm.updated_at DESC, pm.memory_id DESC LIMIT ?"
            )
            rev_rows = conn.execute(elig_sql, (*base_params, cur_rev, lim * 3)).fetchall()
            pref_rows = conn.execute(pref_sql, (*base_params, lim * 2)).fetchall()
            seen_ids: set[str] = set()
            merged_rows: list[sqlite3.Row] = []
            for r in [*rev_rows, *pref_rows]:
                mid = str(r["memory_id"])
                if mid not in seen_ids:
                    seen_ids.add(mid)
                    merged_rows.append(r)
            merged_rows.sort(key=lambda r: (float(r["updated_at"]), str(r["memory_id"])), reverse=True)
            deps_map = store._fetch_dependencies_map(conn, pid, [str(r["memory_id"]) for r in merged_rows])
            for r in merged_rows:
                item = store._row_to_item(
                    r,
                    current_revision=cur_rev,
                    dependencies=deps_map.get(str(r["memory_id"]), []),
                    dependency_versions=dependency_versions,
                )
                if item["state"] == "fresh":
                    if len(fresh_items) < lim:
                        fresh_items.append(item)
                elif item["state"] == "stale":
                    stale_items.append(item)
                elif item["state"] == "unknown":
                    unknown_items.append(item)

            # 2) Bounded probe for stale non-preference items to surface accurate staleCount / staleHint.
            stale_sql = (
                sel
                + " WHERE "
                + " AND ".join(
                    [
                        *base_filters,
                        "pm.category != 'preference'",
                        "pm.source_revision != ''",
                        "pm.source_revision != ?",
                    ]
                )
                + " ORDER BY pm.updated_at DESC, pm.memory_id DESC LIMIT ?"
            )
            stale_rows = conn.execute(stale_sql, (*base_params, cur_rev, max(8, lim))).fetchall()
            stale_seen = {it["memoryId"] for it in stale_items}
            s_deps = store._fetch_dependencies_map(conn, pid, [str(r["memory_id"]) for r in stale_rows])
            for r in stale_rows:
                mid = str(r["memory_id"])
                if mid in stale_seen:
                    continue
                item = store._row_to_item(
                    r,
                    current_revision=cur_rev,
                    dependencies=s_deps.get(mid, []),
                    dependency_versions=dependency_versions,
                )
                if item["state"] == "stale":
                    stale_items.append(item)
                    stale_seen.add(mid)
            # 3) Bounded probe for unknown items (empty source_revision).
            unk_sql = (
                sel
                + " WHERE "
                + " AND ".join(
                    [
                        *base_filters,
                        "pm.category != 'preference'",
                        "pm.source_revision = ''",
                    ]
                )
                + " ORDER BY pm.updated_at DESC, pm.memory_id DESC LIMIT ?"
            )
            unk_rows = conn.execute(unk_sql, (*base_params, max(8, lim))).fetchall()
            unk_seen = {it["memoryId"] for it in unknown_items}
            for r in unk_rows:
                mid = str(r["memory_id"])
                if mid in unk_seen:
                    continue
                unknown_items.append(
                    store._row_to_item(
                        r,
                        current_revision=cur_rev,
                        dependencies=[],
                        dependency_versions=dependency_versions,
                    )
                )
                unk_seen.add(mid)
        else:
            # No current_revision supplied: non-preferences MUST be state='unknown' (never 'fresh').
            pref_sql = (
                sel
                + " WHERE "
                + " AND ".join([*base_filters, "pm.category = 'preference'"])
                + " ORDER BY pm.updated_at DESC, pm.memory_id DESC LIMIT ?"
            )
            other_sql = (
                sel
                + " WHERE "
                + " AND ".join([*base_filters, "pm.category != 'preference'"])
                + " ORDER BY pm.updated_at DESC, pm.memory_id DESC LIMIT ?"
            )
            pref_rows = conn.execute(pref_sql, (*base_params, lim)).fetchall()
            other_rows = conn.execute(other_sql, (*base_params, lim)).fetchall()
            all_ids = [str(r["memory_id"]) for r in [*pref_rows, *other_rows]]
            deps_map = store._fetch_dependencies_map(conn, pid, all_ids)
            for r in pref_rows:
                item = store._row_to_item(
                    r,
                    current_revision="",
                    dependencies=deps_map.get(str(r["memory_id"]), []),
                    dependency_versions=dependency_versions,
                )
                if item["state"] == "fresh":
                    fresh_items.append(item)
                elif item["state"] == "stale":
                    stale_items.append(item)
                else:
                    unknown_items.append(item)
            for r in other_rows:
                item = store._row_to_item(
                    r,
                    current_revision="",
                    dependencies=deps_map.get(str(r["memory_id"]), []),
                    dependency_versions=dependency_versions,
                )
                if item["state"] == "stale":
                    stale_items.append(item)
                else:
                    unknown_items.append(item)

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

    char_budget = max(320, int(max_chars or DEFAULT_FRAGMENT_MAX_CHARS))
    token_budget = max(100, int(max_tokens or DEFAULT_FRAGMENT_MAX_TOKENS))
    stale_hint = (
        "检测到工程磁盘源码已更新，部分历史记忆已过期；请先重新读取当前文件确认最新数值，切勿凭旧记忆覆盖或回滚。"
        if stale_items
        else ""
    )
    unknown_hint = (
        "部分记忆缺少当前修订或依赖校验信息，状态为 unknown，请重新核验相关文件。"
        if unknown_items and not stale_items
        else ""
    )

    result: dict[str, Any] = {
        "ok": True,
        "projectId": pid,
        "currentRevision": cur_rev,
        "memoryEpoch": epoch,
        "authoritative": False,
        "memoryCount": len(fresh_items) + len(stale_items) + len(unknown_items),
        "freshCount": len(fresh_items),
        "staleCount": len(stale_items),
        "unknownCount": len(unknown_items),
        "staleMemoryIds": [it["memoryId"] for it in stale_items[:8]],
        "unknownMemoryIds": [it["memoryId"] for it in unknown_items[:8]],
        "staleHint": stale_hint,
        "unknownHint": unknown_hint,
        "keyDecisions": decisions,
        "recentFixes": recent_fixes,
        "entries": [],
        "budgetTruncated": False,
    }

    # Pack complete entries while strictly honoring both char and token budgets on the full envelope.
    compact_entries: list[dict[str, Any]] = []
    truncated = False
    for it in fresh_items:
        source_path = ""
        for dep in it.get("dependencies") or []:
            if isinstance(dep, dict) and str(dep.get("sourceKind") or "").lower() in ("file", "path", "script"):
                source_path = str(dep.get("sourceRef") or "")
                if source_path:
                    break
        if not source_path:
            source_path = str(it.get("subjectRef") or "")
        entry = {
            "memoryId": it["memoryId"],
            "category": it["category"],
            "title": _compact_excerpt(it["title"], 96),
            "excerpt": _compact_excerpt(it.get("content", ""), 160),
            "sourceRevision": it.get("sourceRevision", ""),
            "authority": it.get("authority", "legacy"),
            "sourcePath": source_path,
            "state": "fresh",
            "stale": False,
        }
        compact_entries.append(entry)
        result["entries"] = compact_entries
        serialized = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        if len(serialized) > char_budget or estimate_tokens(serialized) > token_budget:
            compact_entries.pop()
            truncated = True
            break
    result["entries"] = compact_entries
    result["budgetTruncated"] = truncated
    # Ensure full serialized envelope never exceeds char_budget or token_budget even for tiny budgets.
    while _json_len(result) > char_budget or estimate_tokens(json.dumps(result, ensure_ascii=False, separators=(",", ":"))) > token_budget:
        if result["entries"]:
            result["entries"].pop()
            result["budgetTruncated"] = True
        elif result["staleMemoryIds"]:
            result["staleMemoryIds"].pop()
            result["budgetTruncated"] = True
        elif result["unknownMemoryIds"]:
            result["unknownMemoryIds"].pop()
            result["budgetTruncated"] = True
        elif result["keyDecisions"]:
            result["keyDecisions"].pop()
            result["budgetTruncated"] = True
        elif result["recentFixes"]:
            result["recentFixes"].pop()
            result["budgetTruncated"] = True
        elif result["staleHint"]:
            result["staleHint"] = ""
            result["budgetTruncated"] = True
        elif result["unknownHint"]:
            result["unknownHint"] = ""
            result["budgetTruncated"] = True
        else:
            break
    return result


def _resolve_store_readonly(
    *,
    store: ProjectMemoryStore | None = None,
    db_path: str | Path | None = None,
    project_root: str | Path | None = None,
) -> ProjectMemoryStore | None:
    if isinstance(store, ProjectMemoryStore):
        return store
    if db_path:
        return ProjectMemoryStore.open_readonly(db_path)
    if project_root:
        return ProjectMemoryStore.open_readonly(Path(project_root).resolve() / ".gamecraft" / "memory.sqlite3")
    return None


def _resolve_store_writable(
    *,
    store: ProjectMemoryStore | None = None,
    db_path: str | Path | None = None,
    project_root: str | Path | None = None,
) -> ProjectMemoryStore | None:
    if isinstance(store, ProjectMemoryStore):
        return store
    if db_path:
        return ProjectMemoryStore(db_path)
    if project_root:
        return ProjectMemoryStore(Path(project_root).resolve() / ".gamecraft" / "memory.sqlite3")
    return None


def project_fragment(
    scope: Any,
    task_ref: dict[str, Any] | str | None = None,
    selected_refs: list[str] | None = None,
    budget_chars: int = DEFAULT_FRAGMENT_MAX_CHARS,
    budget_tokens: int = DEFAULT_FRAGMENT_MAX_TOKENS,
    *,
    memory_enabled: bool = True,
    store: ProjectMemoryStore | None = None,
    db_path: str | Path | None = None,
    project_root: str | Path | None = None,
    dependency_versions: dict[str, str] | None = None,
    authority_filter: frozenset[str] | set[str] | None = None,
    include_nonfresh_refs: bool = True,
) -> dict[str, Any]:
    """Build a strictly budgeted project memory fragment for Track B prompt orchestration.

    Never creates a SQLite database when disabled or missing.
    Guarantees len(json.dumps(result)) <= budget_chars and estimate_tokens(...) <= budget_tokens.
    """
    if not memory_enabled:
        out = {
            "state": "off",
            "entries": [],
            "refs": [],
            "memoryEpoch": 0,
            "dependencyVersions": {},
            "omitted": 0,
            "encodedSize": 0,
            "estimatedTokens": 0,
            "truncated": False,
        }
        s = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        out["encodedSize"] = len(s)
        out["estimatedTokens"] = estimate_tokens(s)
        return out

    pid = str(_scope_get(scope, "projectId", "") or "").strip()
    if not pid:
        out = {
            "state": "unavailable",
            "entries": [],
            "refs": [],
            "memoryEpoch": 0,
            "dependencyVersions": {},
            "omitted": 0,
            "encodedSize": 0,
            "estimatedTokens": 0,
            "truncated": False,
        }
        s = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        out["encodedSize"] = len(s)
        out["estimatedTokens"] = estimate_tokens(s)
        return out

    eff_root = project_root or _scope_get(scope, "projectRoot", "") or _scope_get(scope, "root", "")
    ro_store = _resolve_store_readonly(store=store, db_path=db_path, project_root=eff_root)
    if ro_store is None:
        out = {
            "state": "empty",
            "entries": [],
            "refs": [],
            "memoryEpoch": 0,
            "dependencyVersions": {},
            "omitted": 0,
            "encodedSize": 0,
            "estimatedTokens": 0,
            "truncated": False,
        }
        s = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        out["encodedSize"] = len(s)
        out["estimatedTokens"] = estimate_tokens(s)
        return out

    cur_rev = str(_scope_get(scope, "sourceRevision", "") or "").strip()
    digest = summarize_project_continuity(
        ro_store,
        project_id=pid,
        current_revision=cur_rev,
        limit=12,
        max_chars=max(320, int(budget_chars)),
        max_tokens=max(100, int(budget_tokens)),
        dependency_versions=dependency_versions,
        authority_filter=authority_filter,
    )
    if not digest.get("ok"):
        out = {
            "state": "unavailable",
            "entries": [],
            "refs": [],
            "memoryEpoch": 0,
            "dependencyVersions": {},
            "omitted": 0,
            "encodedSize": 0,
            "estimatedTokens": 0,
            "truncated": False,
        }
        s = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        out["encodedSize"] = len(s)
        out["estimatedTokens"] = estimate_tokens(s)
        return out

    fresh_entries = list(digest.get("entries") or [])
    stale_ids = list(digest.get("staleMemoryIds") or [])
    unknown_ids = list(digest.get("unknownMemoryIds") or [])

    if selected_refs:
        wanted = {str(r).strip() for r in selected_refs if str(r).strip()}
        fresh_entries.sort(key=lambda e: (0 if e.get("memoryId") in wanted else 1))

    if fresh_entries:
        state = "ok"
    elif stale_ids:
        state = "stale_only"
    elif unknown_ids:
        state = "unknown_only"
    else:
        state = "empty"

    dep_vers = dict(dependency_versions or {})
    if cur_rev:
        dep_vers.setdefault("sourceRevision", cur_rev)

    out: dict[str, Any] = {
        "state": state,
        "entries": [],
        "refs": [],
        "memoryEpoch": int(digest.get("memoryEpoch") or 0),
        "dependencyVersions": dep_vers,
        "omitted": 0,
        "encodedSize": 0,
        "estimatedTokens": 0,
        "truncated": False,
    }
    char_cap = max(200, int(budget_chars or DEFAULT_FRAGMENT_MAX_CHARS))
    token_cap = max(60, int(budget_tokens or DEFAULT_FRAGMENT_MAX_TOKENS))

    # Reserve fixed refs for stale/unknown entries so the model knows what must be re-read.
    refs: list[dict[str, str]] = []
    if include_nonfresh_refs:
        for mid in stale_ids[:4]:
            refs.append({"memoryId": mid, "state": "stale"})
        for mid in unknown_ids[:4]:
            refs.append({"memoryId": mid, "state": "unknown"})

    packed_entries: list[dict[str, Any]] = []
    omitted = 0
    truncated = bool(digest.get("budgetTruncated"))

    for ref in refs:
        out["refs"].append(ref)
        trial = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        if len(trial) > char_cap or estimate_tokens(trial) > token_cap:
            out["refs"].pop()
            omitted += 1
            truncated = True
            break

    for entry in fresh_entries:
        compact = {
            "id": entry["memoryId"],
            "memoryId": entry["memoryId"],
            "revision": entry.get("sourceRevision", ""),
            "category": entry["category"],
            "title": entry["title"],
            "excerpt": entry["excerpt"],
            "authority": entry.get("authority", "legacy"),
            "sourcePath": entry.get("sourcePath", ""),
            "state": entry.get("state", "fresh"),
        }
        packed_entries.append(compact)
        out["entries"] = packed_entries
        out["omitted"] = omitted
        out["truncated"] = truncated
        trial = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        if len(trial) > char_cap or estimate_tokens(trial) > token_cap:
            packed_entries.pop()
            omitted += 1
            truncated = True

    out["entries"] = packed_entries
    out["omitted"] = omitted
    out["truncated"] = truncated
    # Final size accounting (fixed-point 2 passes so encodedSize reflects itself accurately).
    for _ in range(2):
        s = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        out["encodedSize"] = len(s)
        out["estimatedTokens"] = estimate_tokens(s)
    # Hard safety guard if the digit expansion pushed us over budget by 1-2 chars.
    while out["entries"] and (out["encodedSize"] > char_cap or out["estimatedTokens"] > token_cap):
        out["entries"].pop()
        out["omitted"] += 1
        out["truncated"] = True
        s = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
        out["encodedSize"] = len(s)
        out["estimatedTokens"] = estimate_tokens(s)
    return out


async def aproject_fragment(
    scope: Any,
    task_ref: dict[str, Any] | str | None = None,
    selected_refs: list[str] | None = None,
    budget_chars: int = DEFAULT_FRAGMENT_MAX_CHARS,
    budget_tokens: int = DEFAULT_FRAGMENT_MAX_TOKENS,
    **kwargs: Any,
) -> dict[str, Any]:
    """Async wrapper keeping SQLite work off the event loop."""
    return await asyncio.to_thread(
        project_fragment,
        scope,
        task_ref,
        selected_refs,
        budget_chars,
        budget_tokens,
        **kwargs,
    )


def list_project_memories(
    project_id: str,
    cursor: str = "",
    state: str = "",
    limit: int = 20,
    *,
    category: str = "",
    search: str = "",
    current_revision: str = "",
    include_forgotten: bool = False,
    dependency_versions: dict[str, str] | None = None,
    store: ProjectMemoryStore | None = None,
    db_path: str | Path | None = None,
    project_root: str | Path | None = None,
) -> dict[str, Any]:
    """Read-only user control service for GET /api/projects/{project_id}/memory.

    Never creates .gamecraft/memory.sqlite3 when absent.
    """
    err = ProjectMemoryStore._validate_project_id(project_id, "memory.list")
    if err is not None:
        return err
    ro_store = _resolve_store_readonly(store=store, db_path=db_path, project_root=project_root)
    if ro_store is None:
        return {
            "ok": True,
            "projectId": str(project_id).strip(),
            "dbExists": False,
            "memoryEpoch": 0,
            "count": 0,
            "items": [],
            "nextCursor": "",
            "hasMore": False,
            "httpStatus": 200,
        }
    res = ro_store.query(
        project_id=project_id,
        category=category,
        search=search,
        current_revision=current_revision,
        state=state,
        limit=limit,
        cursor=cursor,
        include_forgotten=include_forgotten,
        include_superseded=(state == "superseded" or state == ""),
        dependency_versions=dependency_versions,
        max_chars=16000,
        max_tokens=6000,
    )
    if res.get("ok"):
        res["dbExists"] = True
    return res


def update_project_memory(
    project_id: str,
    memory_id: str,
    patch: dict[str, Any],
    expected_revision: int,
    request_id: str = "",
    authority_source: str = "user_ui",
    *,
    current_revision: str = "",
    store: ProjectMemoryStore | None = None,
    db_path: str | Path | None = None,
    project_root: str | Path | None = None,
) -> dict[str, Any]:
    """User control service for PATCH /api/projects/{project_id}/memory/{memory_id}."""
    err = ProjectMemoryStore._validate_project_id(project_id, "memory.update")
    if err is not None:
        return err
    w_store = _resolve_store_readonly(store=store, db_path=db_path, project_root=project_root)
    if w_store is None:
        e = make_error(
            "TARGET_UNAVAILABLE",
            "memory.update",
            f"Memory {memory_id} was not found (no memory database for project {project_id}).",
            scope_ref=ScopeRef(projectId=str(project_id).strip()),
        )
        e["httpStatus"] = 404
        return e
    # Upgrade from read-only handle if opened from disk path
    if w_store.read_only:
        w_store = ProjectMemoryStore(w_store.db_path)
    return w_store.update_memory(
        project_id=project_id,
        memory_id=memory_id,
        patch=patch,
        expected_revision=expected_revision,
        request_id=request_id,
        authority_source=authority_source,
        current_revision=current_revision,
    )


def forget_project_memory(
    project_id: str,
    memory_id: str,
    request_id: str = "",
    *,
    store: ProjectMemoryStore | None = None,
    db_path: str | Path | None = None,
    project_root: str | Path | None = None,
) -> dict[str, Any]:
    """User control service for POST /api/projects/{project_id}/memory/{memory_id}/forget."""
    err = ProjectMemoryStore._validate_project_id(project_id, "memory.forget")
    if err is not None:
        return err
    w_store = _resolve_store_readonly(store=store, db_path=db_path, project_root=project_root)
    if w_store is None:
        e = make_error(
            "TARGET_UNAVAILABLE",
            "memory.forget",
            f"Memory {memory_id} was not found (no memory database for project {project_id}).",
            scope_ref=ScopeRef(projectId=str(project_id).strip()),
        )
        e["httpStatus"] = 404
        return e
    if w_store.read_only:
        w_store = ProjectMemoryStore(w_store.db_path)
    return w_store.forget(project_id=project_id, memory_id=memory_id, request_id=request_id)


def strip_forgotten_from_summary(
    summary_md: str | None,
    forgotten_rows: list[dict[str, Any]],
) -> tuple[str | None, int]:
    """Remove any summary lines referencing forgotten memory IDs or un-scrubbed titles.

    Preserves unrelated summary lines intact and collapses excess consecutive blank lines.
    """
    if summary_md is None or not summary_md:
        return summary_md, 0
    if not forgotten_rows:
        return summary_md, 0

    needles: list[str] = []
    for row in forgotten_rows:
        if not isinstance(row, dict):
            continue
        mid = str(row.get("memoryId") or row.get("memory_id") or "").strip()
        if len(mid) >= 4:
            needles.append(mid)
        title = str(row.get("title") or "").strip()
        if title and title != "[forgotten]" and len(title) >= 3:
            needles.append(title)
    if not needles:
        return summary_md, 0

    kept: list[str] = []
    excluded = 0
    prev_blank = False
    for line in summary_md.splitlines():
        if any(needle in line for needle in needles):
            excluded += 1
            continue
        is_blank = not line.strip()
        if is_blank and prev_blank and excluded > 0:
            continue
        kept.append(line)
        prev_blank = is_blank

    if excluded == 0:
        return summary_md, 0
    return "\n".join(kept).strip(), excluded


def _read_forgotten_rows_readonly(
    ro_store: ProjectMemoryStore,
    project_id: str,
    *,
    limit: int = 200,
) -> list[dict[str, Any]]:
    pid = str(project_id or "").strip()
    if not pid:
        return []
    with ro_store._lock, ro_store._connect() as conn:
        rows = conn.execute(
            "SELECT memory_id, title FROM project_memories WHERE project_id = ? AND forgotten = 1 ORDER BY updated_at DESC LIMIT ?",
            (pid, max(1, min(500, int(limit)))),
        ).fetchall()
    return [{"memoryId": str(r["memory_id"]), "title": str(r["title"] or "")} for r in rows]


def build_auto_memory_projection(
    ctx: dict[str, Any],
    *,
    session_summary: str | None = None,
    store: ProjectMemoryStore | None = None,
) -> dict[str, Any]:
    """Host-level memory projection for loop.py (Phase 2.1 P1-03).

    Contract:
    - off / disabled: zero DB reads, zero DB creation, fragment=None, summary untouched.
    - on_demand: zero auto fragment injection (fragment=None); read-only summary scrub if DB exists.
    - auto: read-only project_fragment() strictly limited to active project, state='fresh',
      forgotten=0, authority='confirmed', within <=2400 chars / <=800 est tokens / <=8% context;
      plus summary scrub so forgotten decisions never resurrect through stale session summaries.
    """
    enabled = bool(ctx.get("memoryEnabled"))
    raw_mode = str(ctx.get("memoryMode") or "").strip().lower()
    if raw_mode in ("off", "on_demand", "auto"):
        mode = raw_mode
    else:
        mode = "on_demand" if enabled else "off"

    if not enabled or mode == "off":
        return {
            "enabled": False,
            "mode": "off",
            "fragment": None,
            "sanitizedSummary": session_summary,
            "excludedForgottenCount": 0,
        }

    pid = str(ctx.get("projectId") or "").strip()
    if not pid:
        return {
            "enabled": True,
            "mode": mode,
            "fragment": None,
            "sanitizedSummary": session_summary,
            "excludedForgottenCount": 0,
        }

    ro_store = _resolve_store_readonly(
        store=store if isinstance(store, ProjectMemoryStore) else (ctx.get("memoryStore") if isinstance(ctx.get("memoryStore"), ProjectMemoryStore) else None),
        db_path=ctx.get("memoryDbPath"),
        project_root=ctx.get("projectRoot") or ctx.get("root"),
    )
    if ro_store is None:
        return {
            "enabled": True,
            "mode": mode,
            "fragment": None,
            "sanitizedSummary": session_summary,
            "excludedForgottenCount": 0,
        }

    forgotten_rows = _read_forgotten_rows_readonly(ro_store, pid)
    sanitized_summary, excluded_count = strip_forgotten_from_summary(session_summary, forgotten_rows)

    if mode == "on_demand":
        return {
            "enabled": True,
            "mode": "on_demand",
            "fragment": None,
            "sanitizedSummary": sanitized_summary,
            "excludedForgottenCount": excluded_count,
        }

    # mode == "auto": budget <= min(8% of context window, 800 est tokens) and <= 2400 chars.
    token_cap = DEFAULT_FRAGMENT_MAX_TOKENS
    for key in ("contextBudgetTokens", "maxPromptTokens", "contextWindowTokens"):
        raw_win = ctx.get(key)
        if isinstance(raw_win, (int, float)) and raw_win > 0:
            token_cap = min(DEFAULT_FRAGMENT_MAX_TOKENS, max(120, int(raw_win * 0.08)))
            break

    frag = project_fragment(
        {
            "projectId": pid,
            "engineKind": ctx.get("engineKind") or "roblox",
            "sourceRevision": str(ctx.get("sourceRevision") or ""),
            "projectRoot": str(ctx.get("projectRoot") or ctx.get("root") or ""),
        },
        task_ref=ctx.get("activeTask") if isinstance(ctx.get("activeTask"), dict) else None,
        selected_refs=ctx.get("selectedMemoryRefs") if isinstance(ctx.get("selectedMemoryRefs"), list) else None,
        budget_chars=DEFAULT_FRAGMENT_MAX_CHARS,
        budget_tokens=token_cap,
        memory_enabled=True,
        store=ro_store,
        dependency_versions=ctx.get("dependencyVersions") if isinstance(ctx.get("dependencyVersions"), dict) else None,
        authority_filter=frozenset({"confirmed"}),
        include_nonfresh_refs=False,
    )
    if not frag.get("entries"):
        frag = None

    return {
        "enabled": True,
        "mode": "auto",
        "fragment": frag,
        "sanitizedSummary": sanitized_summary,
        "excludedForgottenCount": excluded_count,
    }
