"""SQLite persistence for chat sessions, messages, spatial snapshots, and spatial picks."""

from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import uuid
from typing import Any, Iterator

from .config import DB_PATH, _path_lock


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


class StudioDB:
    """Lightweight SQLite store for GameCraft."""

    def __init__(self, path: Path | None = None):
        self.path = path or DB_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = _path_lock(self.path)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.path), timeout=15.0)
        try:
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA busy_timeout=15000")
            con.execute("PRAGMA synchronous=NORMAL")
        except BaseException:
            con.close()
            raise
        return con

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock, closing(self._connect()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            yield con

    def _init_schema(self) -> None:
        with self._write_lock, closing(self._connect()) as con, con:
            con.execute("PRAGMA journal_mode=WAL")
            # executescript commits an existing transaction, so begin inside it.
            con.executescript(
                """
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    provider TEXT NOT NULL DEFAULT 'cli_agy',
                    cli_conversation_id TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tool_events_json TEXT NOT NULL DEFAULT '[]',
                    snapshot_id TEXT DEFAULT '',
                    pick_ids_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, created_at);
                CREATE TABLE IF NOT EXISTS snapshots (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    session_id TEXT DEFAULT '',
                    source TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    image_path TEXT NOT NULL,
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    regions_json TEXT NOT NULL DEFAULT '[]',
                    parent_snapshot_id TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_snapshots_project ON snapshots(project_id, created_at);
                CREATE TABLE IF NOT EXISTS spatial_picks (
                    id TEXT PRIMARY KEY,
                    snapshot_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    u REAL NOT NULL,
                    v REAL NOT NULL,
                    box_json TEXT DEFAULT '',
                    annotated_path TEXT DEFAULT '',
                    crop_path TEXT DEFAULT '',
                    anchor_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS checkpoints (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    session_id TEXT DEFAULT '',
                    label TEXT NOT NULL,
                    stage_index INTEGER DEFAULT 0,
                    git_head TEXT DEFAULT '',
                    git_stash_ref TEXT DEFAULT '',
                    backup_dir TEXT DEFAULT '',
                    studio_saved INTEGER DEFAULT 0,
                    snapshot_id TEXT DEFAULT '',
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_checkpoints_project ON checkpoints(project_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_checkpoints_session ON checkpoints(session_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_picks_snapshot ON spatial_picks(snapshot_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_sessions_project ON sessions(project_id, updated_at);
                CREATE INDEX IF NOT EXISTS idx_messages_snapshot ON messages(snapshot_id);
                CREATE TABLE IF NOT EXISTS session_memory (
                    session_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    summary_md TEXT NOT NULL DEFAULT '',
                    facts_json TEXT NOT NULL DEFAULT '{}',
                    compacted_count INTEGER DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS run_journal (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    speed TEXT NOT NULL DEFAULT 'fast',
                    stage_title TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'done',
                    summary TEXT NOT NULL DEFAULT '',
                    gate_json TEXT NOT NULL DEFAULT '{}',
                    critic_json TEXT NOT NULL DEFAULT '{}',
                    checkpoint_id TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_journal_session ON run_journal(session_id, created_at);
                """
            )
            # Non-breaking migration: add meta_json to messages for persisted turn telemetry/thinking
            cols = {row[1] for row in con.execute("PRAGMA table_info(messages)").fetchall()}
            if "meta_json" not in cols:
                con.execute("ALTER TABLE messages ADD COLUMN meta_json TEXT NOT NULL DEFAULT '{}'")
            # Non-breaking migration: 1:1 Gemini Web conversation URL binding per session
            scols = {row[1] for row in con.execute("PRAGMA table_info(sessions)").fetchall()}
            if "gemini_web_url" not in scols:
                con.execute("ALTER TABLE sessions ADD COLUMN gemini_web_url TEXT NOT NULL DEFAULT ''")
            # Non-breaking R4 migration: provider-agnostic persistent model session metadata
            _model_session_cols = (
                ("provider_id", "TEXT DEFAULT ''"),
                ("model_id", "TEXT DEFAULT ''"),
                ("protocol", "TEXT DEFAULT ''"),
                ("effort", "TEXT DEFAULT ''"),
                ("binding_fingerprint", "TEXT DEFAULT ''"),
                ("capability_revision", "TEXT DEFAULT ''"),
                ("native_session_id", "TEXT DEFAULT ''"),
                ("last_resumed_at", "TEXT DEFAULT ''"),
                ("session_status", "TEXT DEFAULT 'active'"),
                ("invalidated_reason", "TEXT DEFAULT ''"),
            )
            for col_name, col_def in _model_session_cols:
                if col_name not in scols:
                    con.execute(f"ALTER TABLE sessions ADD COLUMN {col_name} {col_def}")

    # -- Sessions --
    def create_session(self, project_id: str, title: str = "新对话", provider: str = "cli_agy") -> dict[str, Any]:
        sid = str(uuid.uuid4())
        now = _now_iso()
        with self._write() as con:
            con.execute(
                "INSERT INTO sessions (id, project_id, title, provider, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                (sid, project_id, title, provider, now, now),
            )
            return dict(con.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone())

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as con:
            row = con.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return dict(row) if row else None

    def list_sessions(self, project_id: str | None = None, limit: int = 40) -> list[dict[str, Any]]:
        with closing(self._connect()) as con:
            if project_id:
                rows = con.execute(
                    "SELECT * FROM sessions WHERE project_id = ? ORDER BY updated_at DESC LIMIT ?",
                    (project_id, limit),
                ).fetchall()
            else:
                rows = con.execute("SELECT * FROM sessions ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def update_session(
        self,
        session_id: str,
        *,
        title: str | None = None,
        provider: str | None = None,
        cli_conversation_id: str | None = None,
        gemini_web_url: str | None = None,
    ) -> dict[str, Any] | None:
        fields: list[str] = ["updated_at = ?"]
        values: list[Any] = [_now_iso()]
        if title is not None:
            fields.append("title = ?")
            values.append(title[:120])
        if provider is not None:
            fields.append("provider = ?")
            values.append(provider)
        if cli_conversation_id is not None:
            fields.append("cli_conversation_id = ?")
            values.append(cli_conversation_id)
        if gemini_web_url is not None:
            fields.append("gemini_web_url = ?")
            values.append(gemini_web_url.strip()[:512])
        values.append(session_id)
        with self._write() as con:
            con.execute(f"UPDATE sessions SET {', '.join(fields)} WHERE id = ?", values)
            row = con.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            return dict(row) if row else None

    def delete_session(self, session_id: str) -> None:
        with self._write() as con:
            con.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
            con.execute("DELETE FROM session_memory WHERE session_id = ?", (session_id,))
            con.execute("DELETE FROM run_journal WHERE session_id = ?", (session_id,))
            con.execute("DELETE FROM checkpoints WHERE session_id = ?", (session_id,))
            con.execute("UPDATE snapshots SET session_id = '' WHERE session_id = ?", (session_id,))
            con.execute("DELETE FROM sessions WHERE id = ?", (session_id,))

    def get_model_session_meta(self, session_id: str) -> dict[str, Any] | None:
        """Read persistent model session binding metadata for one GameCraft session."""
        with closing(self._connect()) as con:
            return self._model_session_meta(con, session_id)

    def _model_session_meta(self, con: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
        row = con.execute(
            """
            SELECT id AS session_id, project_id, provider_id, model_id, protocol, effort,
                   binding_fingerprint, capability_revision, native_session_id,
                   cli_conversation_id, last_resumed_at, session_status,
                   invalidated_reason, updated_at
            FROM sessions WHERE id = ?
            """,
            (session_id,),
        ).fetchone()
        return dict(row) if row else None

    def update_model_session_meta(self, session_id: str, **fields: Any) -> dict[str, Any] | None:
        """Update persistent model session metadata columns without touching legacy fields unless requested."""
        allowed = {
            "provider_id": "provider_id",
            "providerId": "provider_id",
            "model_id": "model_id",
            "modelId": "model_id",
            "protocol": "protocol",
            "effort": "effort",
            "binding_fingerprint": "binding_fingerprint",
            "bindingFingerprint": "binding_fingerprint",
            "capability_revision": "capability_revision",
            "capabilityRevision": "capability_revision",
            "native_session_id": "native_session_id",
            "nativeSessionId": "native_session_id",
            "cli_conversation_id": "cli_conversation_id",
            "cliConversationId": "cli_conversation_id",
            "last_resumed_at": "last_resumed_at",
            "lastResumedAt": "last_resumed_at",
            "session_status": "session_status",
            "sessionStatus": "session_status",
            "invalidated_reason": "invalidated_reason",
            "invalidatedReason": "invalidated_reason",
        }
        updates: dict[str, str] = {}
        for k, v in fields.items():
            col = allowed.get(k)
            if col is None:
                continue
            updates[col] = "" if v is None else str(v)
        if not updates:
            return self.get_model_session_meta(session_id)
        set_clauses = [f"{col} = ?" for col in updates]
        values: list[Any] = list(updates.values())
        set_clauses.append("updated_at = ?")
        values.append(_now_iso())
        values.append(session_id)
        with self._write() as con:
            con.execute(f"UPDATE sessions SET {', '.join(set_clauses)} WHERE id = ?", values)
            return self._model_session_meta(con, session_id)

    def invalidate_model_session(
        self,
        session_id: str,
        reason: str,
        *,
        status: str = "invalidated",
    ) -> dict[str, Any] | None:
        """Mark persistent model session unusable and clear resumable native_session_id/fingerprint."""
        clean_status = str(status or "invalidated").strip() or "invalidated"
        clean_reason = str(reason or "").strip()[:240]
        return self.update_model_session_meta(
            session_id,
            native_session_id="",
            binding_fingerprint="",
            session_status=clean_status,
            invalidated_reason=clean_reason,
        )

    # -- Messages --
    def add_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        tool_events: list[dict[str, Any]] | None = None,
        snapshot_id: str = "",
        pick_ids: list[str] | None = None,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        mid = str(uuid.uuid4())
        now = _now_iso()
        with self._write() as con:
            con.execute(
                """INSERT INTO messages
                   (id, session_id, role, content, tool_events_json, snapshot_id, pick_ids_json, meta_json, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    mid,
                    session_id,
                    role,
                    content,
                    json.dumps(tool_events or [], ensure_ascii=False),
                    snapshot_id or "",
                    json.dumps(pick_ids or [], ensure_ascii=False),
                    json.dumps(meta or {}, ensure_ascii=False),
                    now,
                ),
            )
            con.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))
            row = con.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
            return self._hydrate_message(row)

    def _safe_json(self, raw: Any, default: Any) -> Any:
        if not raw:
            return default
        try:
            value = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            return default
        # Containers of the wrong type (e.g. null instead of {}) also break callers.
        expected = list if default is None else type(default)  # box is an optional list
        return value if isinstance(value, expected) else default

    def _hydrate_message(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d.pop("_rid", None)
        d["tool_events"] = self._safe_json(d.pop("tool_events_json", "[]"), [])
        d["pick_ids"] = self._safe_json(d.pop("pick_ids_json", "[]"), [])
        d["meta"] = self._safe_json(d.pop("meta_json", "{}"), {})
        return d

    def get_message(self, message_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as con:
            row = con.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        return self._hydrate_message(row) if row else None

    def count_messages(self, session_id: str) -> int:
        with closing(self._connect()) as con:
            row = con.execute("SELECT COUNT(*) FROM messages WHERE session_id = ?", (session_id,)).fetchone()
        return int(row[0]) if row else 0

    def list_messages(self, session_id: str, limit: int = 100) -> list[dict[str, Any]]:
        with closing(self._connect()) as con:
            rows = con.execute(
                """SELECT * FROM (
                       SELECT *, rowid AS _rid FROM messages
                       WHERE session_id = ?
                       ORDER BY created_at DESC, rowid DESC
                       LIMIT ?
                   ) ORDER BY created_at ASC, _rid ASC""",
                (session_id, limit),
            ).fetchall()
        return [self._hydrate_message(r) for r in rows]

    # -- Snapshots --
    def create_snapshot(
        self,
        *,
        project_id: str,
        source: str,
        image_path: str,
        meta: dict[str, Any],
        regions: list[dict[str, Any]] | None = None,
        session_id: str = "",
        title: str = "",
        parent_snapshot_id: str = "",
        snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        sid = snapshot_id or f"snap_{uuid.uuid4().hex[:12]}"
        now = _now_iso()
        with self._write() as con:
            con.execute(
                """INSERT INTO snapshots
                   (id, project_id, session_id, source, title, image_path, meta_json, regions_json, parent_snapshot_id, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    sid,
                    project_id,
                    session_id or "",
                    source,
                    title or source,
                    image_path,
                    json.dumps(meta, ensure_ascii=False),
                    json.dumps(regions or [], ensure_ascii=False),
                    parent_snapshot_id or "",
                    now,
                ),
            )
            row = con.execute("SELECT * FROM snapshots WHERE id = ?", (sid,)).fetchone()
            return self._hydrate_snapshot(row)

    def _hydrate_snapshot(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["meta"] = self._safe_json(d.pop("meta_json"), {})
        d["regions"] = self._safe_json(d.pop("regions_json"), [])
        return d

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as con:
            row = con.execute("SELECT * FROM snapshots WHERE id = ?", (snapshot_id,)).fetchone()
        return self._hydrate_snapshot(row) if row else None

    def update_snapshot_regions(self, snapshot_id: str, regions: list[dict[str, Any]]) -> dict[str, Any] | None:
        with self._write() as con:
            con.execute(
                "UPDATE snapshots SET regions_json = ? WHERE id = ?",
                (json.dumps(regions, ensure_ascii=False), snapshot_id),
            )
            row = con.execute("SELECT * FROM snapshots WHERE id = ?", (snapshot_id,)).fetchone()
            return self._hydrate_snapshot(row) if row else None

    def list_snapshots(self, project_id: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        with closing(self._connect()) as con:
            if project_id:
                rows = con.execute(
                    "SELECT * FROM snapshots WHERE project_id = ? ORDER BY created_at DESC LIMIT ?",
                    (project_id, limit),
                ).fetchall()
            else:
                rows = con.execute("SELECT * FROM snapshots ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [self._hydrate_snapshot(r) for r in rows]

    def delete_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        with self._write() as con:
            srow = con.execute("SELECT * FROM snapshots WHERE id = ?", (snapshot_id,)).fetchone()
            if not srow:
                return None
            snap = self._hydrate_snapshot(srow)
            prows = con.execute(
                "SELECT * FROM spatial_picks WHERE snapshot_id = ? ORDER BY created_at DESC",
                (snapshot_id,),
            ).fetchall()
            picks = [self._hydrate_pick(r) for r in prows]
            con.execute("DELETE FROM spatial_picks WHERE snapshot_id = ?", (snapshot_id,))
            con.execute("UPDATE snapshots SET parent_snapshot_id = '' WHERE parent_snapshot_id = ?", (snapshot_id,))
            con.execute("UPDATE messages SET snapshot_id = '' WHERE snapshot_id = ?", (snapshot_id,))
            con.execute("UPDATE checkpoints SET snapshot_id = '' WHERE snapshot_id = ?", (snapshot_id,))
            con.execute("DELETE FROM snapshots WHERE id = ?", (snapshot_id,))
        return {"snapshot": snap, "picks": picks}

    # -- Spatial Picks --
    def create_pick(
        self,
        *,
        snapshot_id: str,
        project_id: str,
        kind: str,
        u: float,
        v: float,
        box: list[float] | None,
        annotated_path: str,
        crop_path: str,
        anchor: dict[str, Any],
    ) -> dict[str, Any]:
        pid = f"pick_{uuid.uuid4().hex[:10]}"
        now = _now_iso()
        with self._write() as con:
            con.execute(
                """INSERT INTO spatial_picks
                   (id, snapshot_id, project_id, kind, u, v, box_json, annotated_path, crop_path, anchor_json, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    pid,
                    snapshot_id,
                    project_id,
                    kind,
                    float(u),
                    float(v),
                    json.dumps(box) if box else "",
                    annotated_path,
                    crop_path,
                    json.dumps(anchor, ensure_ascii=False),
                    now,
                ),
            )
            row = con.execute("SELECT * FROM spatial_picks WHERE id = ?", (pid,)).fetchone()
            return self._hydrate_pick(row)

    def _hydrate_pick(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["box"] = self._safe_json(d.pop("box_json"), None)
        d["anchor"] = self._safe_json(d.pop("anchor_json"), {})
        return d

    def get_pick(self, pick_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as con:
            row = con.execute("SELECT * FROM spatial_picks WHERE id = ?", (pick_id,)).fetchone()
        return self._hydrate_pick(row) if row else None

    def update_pick(
        self,
        pick_id: str,
        *,
        box: list[float] | None,
        annotated_path: str,
        crop_path: str,
        anchor: dict[str, Any],
    ) -> dict[str, Any] | None:
        with self._write() as con:
            con.execute(
                """UPDATE spatial_picks
                   SET box_json = ?, annotated_path = ?, crop_path = ?, anchor_json = ?
                   WHERE id = ?""",
                (
                    json.dumps(box) if box else "",
                    annotated_path,
                    crop_path,
                    json.dumps(anchor, ensure_ascii=False),
                    pick_id,
                ),
            )
            row = con.execute("SELECT * FROM spatial_picks WHERE id = ?", (pick_id,)).fetchone()
            return self._hydrate_pick(row) if row else None

    def list_picks(self, snapshot_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as con:
            rows = con.execute(
                "SELECT * FROM spatial_picks WHERE snapshot_id = ? ORDER BY created_at DESC",
                (snapshot_id,),
            ).fetchall()
        return [self._hydrate_pick(r) for r in rows]

    # -- Checkpoints (Auto Save-Points) --
    def create_checkpoint(
        self,
        *,
        project_id: str,
        session_id: str = "",
        label: str,
        stage_index: int = 0,
        git_head: str = "",
        git_stash_ref: str = "",
        backup_dir: str = "",
        studio_saved: bool = False,
        snapshot_id: str = "",
        meta: dict[str, Any] | None = None,
        checkpoint_id: str | None = None,
    ) -> dict[str, Any]:
        cid = checkpoint_id or f"cp_{uuid.uuid4().hex[:10]}"
        now = _now_iso()
        with self._write() as con:
            con.execute(
                """INSERT INTO checkpoints
                   (id, project_id, session_id, label, stage_index, git_head, git_stash_ref,
                    backup_dir, studio_saved, snapshot_id, meta_json, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    cid,
                    project_id,
                    session_id or "",
                    label[:160],
                    int(stage_index),
                    git_head or "",
                    git_stash_ref or "",
                    backup_dir or "",
                    1 if studio_saved else 0,
                    snapshot_id or "",
                    json.dumps(meta or {}, ensure_ascii=False),
                    now,
                ),
            )
            row = con.execute("SELECT * FROM checkpoints WHERE id = ?", (cid,)).fetchone()
            return self._hydrate_checkpoint(row)

    def _hydrate_checkpoint(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["studio_saved"] = bool(d.get("studio_saved"))
        d["meta"] = self._safe_json(d.pop("meta_json"), {})
        return d

    def get_checkpoint(self, checkpoint_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as con:
            row = con.execute("SELECT * FROM checkpoints WHERE id = ?", (checkpoint_id,)).fetchone()
        return self._hydrate_checkpoint(row) if row else None

    def list_checkpoints(self, project_id: str | None = None, session_id: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
        with closing(self._connect()) as con:
            if session_id:
                rows = con.execute(
                    "SELECT * FROM checkpoints WHERE session_id = ? ORDER BY created_at DESC LIMIT ?",
                    (session_id, limit),
                ).fetchall()
            elif project_id:
                rows = con.execute(
                    "SELECT * FROM checkpoints WHERE project_id = ? ORDER BY created_at DESC LIMIT ?",
                    (project_id, limit),
                ).fetchall()
            else:
                rows = con.execute("SELECT * FROM checkpoints ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [self._hydrate_checkpoint(r) for r in rows]

    # -- Session Compacted Memory --
    def get_session_memory(self, session_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as con:
            row = con.execute("SELECT * FROM session_memory WHERE session_id = ?", (session_id,)).fetchone()
        return self._hydrate_session_memory(row) if row else None

    def _hydrate_session_memory(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["facts"] = self._safe_json(d.pop("facts_json"), {})
        return d

    def upsert_session_memory(
        self,
        *,
        session_id: str,
        project_id: str,
        summary_md: str,
        facts: dict[str, Any],
        compacted_count: int,
    ) -> dict[str, Any]:
        now = _now_iso()
        with self._write() as con:
            con.execute(
                """INSERT INTO session_memory (session_id, project_id, summary_md, facts_json, compacted_count, updated_at)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(session_id) DO UPDATE SET
                     summary_md = excluded.summary_md,
                     facts_json = excluded.facts_json,
                     compacted_count = excluded.compacted_count,
                     updated_at = excluded.updated_at""",
                (
                    session_id,
                    project_id,
                    summary_md,
                    json.dumps(facts, ensure_ascii=False),
                    int(compacted_count),
                    now,
                ),
            )
            row = con.execute("SELECT * FROM session_memory WHERE session_id = ?", (session_id,)).fetchone()
            return self._hydrate_session_memory(row)

    # -- Run Journal --
    def add_journal_entry(
        self,
        *,
        session_id: str,
        project_id: str,
        speed: str = "fast",
        stage_title: str = "",
        status: str = "done",
        summary: str = "",
        gate: dict[str, Any] | None = None,
        critic: dict[str, Any] | None = None,
        checkpoint_id: str = "",
    ) -> dict[str, Any]:
        jid = f"jr_{uuid.uuid4().hex[:10]}"
        now = _now_iso()
        with self._write() as con:
            con.execute(
                """INSERT INTO run_journal
                   (id, session_id, project_id, speed, stage_title, status, summary, gate_json, critic_json, checkpoint_id, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    jid,
                    session_id,
                    project_id,
                    speed,
                    stage_title[:120],
                    status,
                    summary[:1200],
                    json.dumps(gate or {}, ensure_ascii=False),
                    json.dumps(critic or {}, ensure_ascii=False),
                    checkpoint_id or "",
                    now,
                ),
            )
            row = con.execute("SELECT * FROM run_journal WHERE id = ?", (jid,)).fetchone()
            return self._hydrate_journal(row)

    def _hydrate_journal(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["gate"] = self._safe_json(d.pop("gate_json"), {})
        d["critic"] = self._safe_json(d.pop("critic_json"), {})
        return d

    def list_journal(self, *, session_id: str | None = None, project_id: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        with closing(self._connect()) as con:
            if session_id:
                rows = con.execute(
                    "SELECT * FROM run_journal WHERE session_id = ? ORDER BY created_at DESC LIMIT ?",
                    (session_id, limit),
                ).fetchall()
            elif project_id:
                rows = con.execute(
                    "SELECT * FROM run_journal WHERE project_id = ? ORDER BY created_at DESC LIMIT ?",
                    (project_id, limit),
                ).fetchall()
            else:
                rows = con.execute("SELECT * FROM run_journal ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [self._hydrate_journal(r) for r in rows]
