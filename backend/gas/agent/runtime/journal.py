"""Durable run admission and write-ahead tool journal on StudioDB."""

from contextlib import closing, contextmanager
import ctypes
from datetime import datetime, timezone
import errno
import json
import os
import subprocess
import sys
import time
from .contracts import encode, uid

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_WIN_ERROR_ACCESS_DENIED = 5
_WIN_ERROR_INVALID_PARAMETER = 87
_WIN_EPOCH_DELTA_100NS = 116444736000000000
_CURRENT_PROCESS_START_TIME: float | None = None


def _win_filetime_to_unix(low: int, high: int) -> float:
    raw = (int(high) << 32) | int(low)
    return (raw - _WIN_EPOCH_DELTA_100NS) / 10_000_000.0


def _read_posix_process_info(pid: int) -> tuple[str | None, float | None]:
    """Best-effort read-only POSIX process state & start epoch seconds."""
    if sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as fh:
                raw = fh.read()
            rparen = raw.rfind(")")
            if rparen > 0:
                fields = raw[rparen + 2 :].split()
                state = fields[0] if fields else None
                return state, None
        except OSError:
            return None, None
    try:
        proc = subprocess.run(
            ["ps", "-o", "state=,lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
        )
        line = (proc.stdout or "").strip()
        if not line:
            return None, None
        parts = line.split(None, 1)
        state = parts[0] if parts else None
        start_ts = None
        if len(parts) == 2 and parts[1].strip():
            try:
                dt = datetime.strptime(parts[1].strip(), "%a %b %d %H:%M:%S %Y")
                start_ts = dt.timestamp()
            except ValueError:
                start_ts = None
        return state, start_ts
    except (OSError, subprocess.SubprocessError):
        return None, None


def _current_process_start_time() -> float | None:
    global _CURRENT_PROCESS_START_TIME
    if _CURRENT_PROCESS_START_TIME is not None:
        return _CURRENT_PROCESS_START_TIME
    if sys.platform == "win32":
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.GetCurrentProcess()

            class _FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

            creation, exit_ft, kernel_ft, user_ft = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
            if kernel32.GetProcessTimes(
                handle,
                ctypes.byref(creation),
                ctypes.byref(exit_ft),
                ctypes.byref(kernel_ft),
                ctypes.byref(user_ft),
            ):
                _CURRENT_PROCESS_START_TIME = round(
                    _win_filetime_to_unix(creation.dwLowDateTime, creation.dwHighDateTime), 3
                )
                return _CURRENT_PROCESS_START_TIME
        except Exception:
            pass
    _CURRENT_PROCESS_START_TIME = round(time.time(), 3)
    return _CURRENT_PROCESS_START_TIME


def probe_process_liveness(pid: int | None, expected_start: float | None = None) -> str:
    """Cross-platform read-only process probe returning 'alive', 'exited', or 'unknown'.

    Never raises OSError (including Windows Python 3.13 WinError 87 on os.kill).
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return "exited"
    if pid == os.getpid():
        cur_start = _current_process_start_time()
        if (
            expected_start is not None
            and cur_start is not None
            and abs(float(cur_start) - float(expected_start)) > 5.0
        ):
            return "exited"
        return "alive"
    if sys.platform == "win32":
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                err = ctypes.get_last_error()
                if err == _WIN_ERROR_INVALID_PARAMETER:
                    return "exited"
                if err == _WIN_ERROR_ACCESS_DENIED:
                    return "unknown"
                return "unknown"
            try:
                exit_code = ctypes.c_uint32(0)
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return "unknown"
                if int(exit_code.value) != _STILL_ACTIVE:
                    return "exited"
                if expected_start is not None:
                    class _FILETIME(ctypes.Structure):
                        _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

                    creation, exit_ft, kernel_ft, user_ft = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
                    if kernel32.GetProcessTimes(
                        handle,
                        ctypes.byref(creation),
                        ctypes.byref(exit_ft),
                        ctypes.byref(kernel_ft),
                        ctypes.byref(user_ft),
                    ):
                        actual_start = _win_filetime_to_unix(
                            creation.dwLowDateTime, creation.dwHighDateTime
                        )
                        if abs(actual_start - float(expected_start)) > 5.0:
                            return "exited"
                return "alive"
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return "unknown"
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return "exited"
    except PermissionError:
        return "unknown"
    except OSError as exc:
        if getattr(exc, "winerror", None) == _WIN_ERROR_INVALID_PARAMETER or exc.errno in (
            errno.ESRCH,
            errno.EINVAL,
        ):
            return "exited"
        return "unknown"
    except Exception:
        return "unknown"
    if expected_start is not None:
        state, actual_start = _read_posix_process_info(pid)
        if state and state.upper().startswith("Z"):
            return "exited"
        if actual_start is not None and abs(actual_start - float(expected_start)) > 5.0:
            return "exited"
    return "alive"


class Journal:
    def __init__(self, db):
        self.db = db
        with self.connect() as conn:
            conn.executescript("""
              CREATE TABLE IF NOT EXISTS agent_runs(
                run TEXT PRIMARY KEY,session TEXT,project TEXT,request TEXT,hash TEXT,
                state TEXT,updated REAL,response TEXT,scope TEXT,
                UNIQUE(session,request));
              CREATE TABLE IF NOT EXISTS agent_events(
                seq INTEGER PRIMARY KEY AUTOINCREMENT,run TEXT REFERENCES agent_runs(run),
                at REAL,kind TEXT,data TEXT);
              CREATE INDEX IF NOT EXISTS agent_events_by_run ON agent_events(run,seq);
              CREATE TABLE IF NOT EXISTS agent_operations(
                id TEXT PRIMARY KEY,run TEXT REFERENCES agent_runs(run),tool TEXT,
                fingerprint TEXT,state TEXT,result TEXT,sequence INTEGER,
                UNIQUE(run,fingerprint));
              CREATE TABLE IF NOT EXISTS agent_pending_plans(
                id TEXT PRIMARY KEY,session TEXT NOT NULL,project TEXT NOT NULL,
                run_id TEXT NOT NULL,original_text TEXT NOT NULL,model_message TEXT NOT NULL,
                scope TEXT NOT NULL,constraints TEXT NOT NULL,version TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL,created_at REAL NOT NULL,expires_at REAL NOT NULL,
                consumed_by TEXT,updated_at REAL NOT NULL);
              CREATE INDEX IF NOT EXISTS agent_pending_plans_by_session
                ON agent_pending_plans(session,project,state);
              CREATE TABLE IF NOT EXISTS agent_tasks(
                id TEXT PRIMARY KEY,session TEXT NOT NULL,project TEXT NOT NULL,
                status TEXT NOT NULL,title TEXT NOT NULL DEFAULT '',
                goals_json TEXT NOT NULL DEFAULT '[]',
                completed_ops_json TEXT NOT NULL DEFAULT '[]',
                failed_ops_json TEXT NOT NULL DEFAULT '[]',
                open_question TEXT NOT NULL DEFAULT '',
                last_run_id TEXT NOT NULL DEFAULT '',
                version INTEGER NOT NULL DEFAULT 1,
                created_at REAL NOT NULL,updated_at REAL NOT NULL);
              CREATE INDEX IF NOT EXISTS agent_tasks_by_session
                ON agent_tasks(session,project,status);
              CREATE TABLE IF NOT EXISTS agent_approvals(
                id TEXT PRIMARY KEY,session TEXT NOT NULL,project TEXT NOT NULL,
                task_id TEXT NOT NULL DEFAULT '',tool TEXT NOT NULL,
                args_digest TEXT NOT NULL,target TEXT NOT NULL DEFAULT '',
                target_version TEXT NOT NULL DEFAULT '',state TEXT NOT NULL,
                expires_at REAL NOT NULL,created_at REAL NOT NULL,consumed_by TEXT);
              CREATE INDEX IF NOT EXISTS agent_approvals_by_session
                ON agent_approvals(session,project,state);
            """)
            # A killed writer may have committed remotely. Never replay on startup.
            for row in conn.execute("SELECT run,scope FROM agent_runs WHERE state='running'").fetchall():
                try:
                    scope_data = json.loads(row["scope"] or "{}")
                except (TypeError, ValueError):
                    scope_data = {}
                pid = scope_data.get("ownerPid") if isinstance(scope_data, dict) else None
                expected_start = (
                    scope_data.get("ownerStartTime") if isinstance(scope_data, dict) else None
                )
                liveness = probe_process_liveness(pid, expected_start=expected_start) if pid else "exited"
                if liveness == "alive":
                    continue
                next_run_state = "interrupted" if liveness == "exited" else "unknown"
                conn.execute(
                    "UPDATE agent_operations SET state='unknown' WHERE run=? AND state IN ('sent','undoing')",
                    (row["run"],),
                )
                conn.execute(
                    "UPDATE agent_runs SET state=?,updated=? WHERE run=? AND state='running'",
                    (next_run_state, time.time(), row["run"]),
                )

    @contextmanager
    def connect(self):
        with closing(self.db._connect()) as conn, conn:
            yield conn

    def accept(self, session, project, request, fingerprint, scope):
        rid = uid("run")
        scope["ownerPid"] = os.getpid()
        start_ts = _current_process_start_time()
        if start_ts is not None:
            scope["ownerStartTime"] = start_ts
        with self.connect() as c:
            if c.execute(
                "INSERT OR IGNORE INTO agent_runs VALUES(?,?,?,?,?,'running',?,NULL,?)",
                (rid, session, project, request, fingerprint, time.time(), encode(scope)),
            ).rowcount:
                return rid, None
            old = c.execute(
                "SELECT * FROM agent_runs WHERE session=? AND request=?", (session, request)
            ).fetchone()
            if old["project"] != project or old["hash"] != fingerprint:
                raise ValueError("重复请求的内容或项目已改变。")
            if not old["response"]:
                raise ValueError(f"已有任务 {old['run']}，状态 {old['state']}，未重复提交。")
            return old["run"], json.loads(old["response"])

    def event(self, rid, kind, data):
        with self.connect() as c:
            return c.execute(
                "INSERT INTO agent_events(run,at,kind,data) VALUES(?,?,?,?)",
                (rid, time.time(), kind, encode(data)),
            ).lastrowid

    def reserve(self, rid, name, fingerprint, sequence):
        key = uid("call")
        with self.connect() as c:
            if not c.execute(
                "INSERT OR IGNORE INTO agent_operations VALUES(?,?,?,?,'prepared',NULL,?)",
                (key, rid, name, fingerprint, sequence),
            ).rowcount:
                raise ValueError("相同写入已处理，禁止重复提交。")
        self.mark(key, "sent")
        return key

    def mark(self, key, state, result=None):
        with self.connect() as c:
            c.execute(
                "UPDATE agent_operations SET state=?,result=coalesce(?,result) WHERE id=?",
                (state, encode(result) if result is not None else None, key),
            )

    def record_progress(self, key, progress):
        """Durably merge incremental progress metadata into agent_operations.result without changing state."""
        if not key or not isinstance(progress, dict):
            return
        with self.connect() as c:
            row = c.execute("SELECT result FROM agent_operations WHERE id=?", (key,)).fetchone()
            if not row:
                return
            try:
                current = json.loads(row["result"]) if row["result"] else {}
            except (TypeError, ValueError):
                current = {}
            if not isinstance(current, dict):
                current = {}
            current.update(progress)
            c.execute("UPDATE agent_operations SET result=? WHERE id=?", (encode(current), key))

    def update_run_recovery(self, rid, *, deliverable, session, project, state="partial"):
        """Persist recovered draft reference onto agent_runs.response so restart/replay surfaces it."""
        if not rid or not isinstance(deliverable, dict):
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        with self.connect() as c:
            row = c.execute("SELECT state,response FROM agent_runs WHERE run=?", (rid,)).fetchone()
            if not row:
                return
            try:
                data = json.loads(row["response"]) if row["response"] else {}
            except (TypeError, ValueError):
                data = {}
            if not isinstance(data, dict):
                data = {}
            if not data:
                receipt = {
                    "operationId": deliverable.get("operationId") or rid,
                    "turnId": rid,
                    "projectId": project,
                    "sessionId": session,
                    "status": "partial",
                    "mutated": True,
                    "mutationStatus": "partial",
                    "goalCoverage": "unlisted",
                    "operationVerified": False,
                    "allGoalsVerified": False,
                    "verifiedCount": 1,
                    "verifiedTargets": [deliverable.get("name") or deliverable.get("draftId") or "model"],
                    "conversationStatus": "partial",
                    "undoable": False,
                    "undoKind": "none",
                    "undoToken": None,
                    "hostSummary": "草稿已保存，任务在绑定画布前中断，可直接打开已保存草稿。",
                    "reason": deliverable.get("bindError") or "任务中断，草稿已保存。",
                    "createdAt": now_iso,
                    "draftSaved": True,
                    "draftId": deliverable.get("draftId"),
                    "draftVersionId": deliverable.get("draftVersionId"),
                    "previewBound": False,
                    "canvasVisible": deliverable.get("canvasVisible"),
                    "placedInStudio": False,
                    "bindError": deliverable.get("bindError"),
                    "recoveryAvailable": True,
                    "deliverable": deliverable,
                }
                data = {
                    "runId": rid,
                    "status": "partial",
                    "conversationStatus": "partial",
                    "mutationStatus": "partial",
                    "ok": False,
                    "mutated": True,
                    "undoable": False,
                    "reply": "",
                    "assistantMessage": None,
                    "systemMessage": None,
                    "deliverable": deliverable,
                    "savedDraft": {
                        "projectId": deliverable.get("projectId") or project,
                        "taskId": deliverable.get("taskId") or "",
                        "operationId": deliverable.get("operationId") or rid,
                        "draftId": deliverable.get("draftId"),
                        "draftVersionId": deliverable.get("draftVersionId"),
                    },
                    "operationReceipt": receipt,
                    "receipts": [receipt],
                    "error": deliverable.get("bindError") or "任务中断，草稿已保存。",
                }
            else:
                data["deliverable"] = deliverable
                data["savedDraft"] = {
                    "projectId": deliverable.get("projectId") or project,
                    "taskId": deliverable.get("taskId") or "",
                    "operationId": deliverable.get("operationId") or rid,
                    "draftId": deliverable.get("draftId"),
                    "draftVersionId": deliverable.get("draftVersionId"),
                }
                if isinstance(data.get("operationReceipt"), dict):
                    data["operationReceipt"].update(
                        draftSaved=True,
                        draftId=deliverable.get("draftId"),
                        draftVersionId=deliverable.get("draftVersionId"),
                        previewBound=bool(deliverable.get("previewBound", False)),
                        recoveryAvailable=True,
                        deliverable=deliverable,
                    )
                for msg_key in ("assistantMessage", "systemMessage"):
                    msg = data.get(msg_key)
                    if isinstance(msg, dict) and isinstance(msg.get("meta"), dict):
                        msg["meta"]["deliverable"] = deliverable
            next_state = state if row["state"] in ("interrupted", "unknown", "running") else row["state"]
            c.execute(
                "UPDATE agent_runs SET state=?,updated=?,response=? WHERE run=?",
                (next_state, time.time(), encode(data), rid),
            )

    def finish(self, rid, state, result):
        with self.connect() as c:
            c.execute(
                "UPDATE agent_runs SET state=?,updated=?,response=? WHERE run=?",
                (state, time.time(), encode(result), rid),
            )

    def lookup(self, session, project, rid):
        with self.connect() as c:
            row = c.execute(
                "SELECT * FROM agent_runs WHERE run=? AND session=? AND project=?", (rid, session, project)
            ).fetchone()
            if not row:
                raise ValueError("任务与当前项目或会话不符。")
            return dict(row)

    def writes(self, rid):
        with self.connect() as c:
            return [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM agent_operations WHERE run=? ORDER BY sequence DESC", (rid,)
                )
            ]

    def events(self, rid, after=0):
        with self.connect() as c:
            return [
                dict(seq=r["seq"], at=r["at"], kind=r["kind"], data=json.loads(r["data"]))
                for r in c.execute(
                    "SELECT * FROM agent_events WHERE run=? AND seq>? ORDER BY seq LIMIT 500", (rid, after)
                )
            ]

    def last(self, session, project):
        with self.connect() as c:
            row = c.execute(
                "SELECT run,scope FROM agent_runs WHERE session=? AND project=? AND state!='running' ORDER BY updated DESC LIMIT 1",
                (session, project),
            ).fetchone()
            return dict(row) if row else None

    @staticmethod
    def _row_opt(row, key, default=None):
        try:
            keys = row.keys()
        except AttributeError:
            return row.get(key, default) if isinstance(row, dict) else default
        return row[key] if key in keys else default

    @staticmethod
    def _public_operation_row(row, *, include_run_state=False):
        try:
            res = json.loads(row["result"]) if row["result"] else {}
        except (TypeError, ValueError):
            res = {}
        if not isinstance(res, dict):
            res = {}
        state = str(row["state"] or "")
        run_state = str(row["run_state"] or "")
        has_token = bool(res.get("undoToken"))
        tool = str(row["tool"] or "")
        undoable = bool(
            has_token
            and state in ("verified", "partial")
            and tool != "operation.undo"
            and run_state != "undone"
        )
        item = {
            "operationId": str(row["id"] or ""),
            "turnId": str(row["run"] or ""),
            "tool": tool,
            "target": str(res.get("target") or ""),
            "effect": str(res.get("effect") or ""),
            "state": state,
            "undoable": undoable,
            "summary": str(res.get("summary") or "")[:240],
            "updatedAt": row["updated"],
        }
        changed_lines = str(res.get("changedLines") or "").strip()
        if changed_lines:
            item["changedLines"] = " ".join(changed_lines.split())[:160]
        turn_reply = Journal._row_opt(row, "turn_reply")
        if isinstance(turn_reply, str) and turn_reply.strip():
            # Never echo raw undo tokens even if malformed text appeared in a reply.
            cleaned = " ".join(turn_reply.split())
            if cleaned and (not has_token or str(res.get("undoToken")) not in cleaned):
                item["turnSummary"] = cleaned[:160]
        turn_op_count = Journal._row_opt(row, "turn_op_count")
        if isinstance(turn_op_count, int) and not isinstance(turn_op_count, bool) and turn_op_count >= 1:
            item["turnOperationCount"] = turn_op_count
        if include_run_state:
            item["runState"] = run_state
        return item

    def list_recent_operations(self, session, project, *, limit=20, undoable_only=False):
        cap = max(1, min(int(limit or 20), 50))
        with self.connect() as c:
            rows = c.execute(
                "SELECT op.id, op.run, op.tool, op.state, op.result, op.sequence, "
                "r.state AS run_state, r.updated AS updated, "
                "CASE WHEN r.response IS NOT NULL AND json_valid(r.response) "
                "THEN json_extract(r.response, '$.reply') END AS turn_reply, "
                "(SELECT COUNT(*) FROM agent_operations op2 "
                " WHERE op2.run = op.run AND op2.tool != 'operation.undo') AS turn_op_count "
                "FROM agent_operations op "
                "JOIN agent_runs r ON r.run = op.run "
                "WHERE r.session=? AND r.project=? "
                "ORDER BY r.updated DESC, op.sequence DESC, op.rowid DESC "
                "LIMIT ?",
                (session, project, cap * 4 if undoable_only else cap),
            ).fetchall()
            # Fetch all sibling tokens of each visible turn, irrespective of page size.
            turns = sorted({row["run"] for row in rows})
            tokens_by_run: dict[str, set[str]] = {}
            if turns:
                placeholders = ",".join("?" for _ in turns)
                for sibling in c.execute(
                    "SELECT run, CASE WHEN json_valid(result) THEN json_extract(result, '$.undoToken') END AS tok "
                    f"FROM agent_operations WHERE run IN ({placeholders})", turns,
                ):
                    tok = sibling["tok"]
                    if isinstance(tok, str) and tok:
                        tokens_by_run.setdefault(sibling["run"], set()).add(tok)
        items = []
        for row in rows:
            pub = self._public_operation_row(row)
            run_tokens = tokens_by_run.get(pub["turnId"], ())
            for key in ("turnSummary", "summary", "changedLines"):
                if any(t in pub.get(key, "") for t in run_tokens):
                    if key == "summary":
                        pub[key] = ""
                    else:
                        pub.pop(key, None)
            if undoable_only and not pub["undoable"]:
                continue
            items.append(pub)
            if len(items) >= cap:
                break
        return items

    def find_operation_for_undo(self, session, project, *, operation_id=None, turn_id=None):
        op_id = str(operation_id or "").strip() if operation_id is not None else ""
        t_id = str(turn_id or "").strip() if turn_id is not None else ""
        with self.connect() as c:
            if op_id:
                row = c.execute(
                    "SELECT op.id, op.run, op.tool, op.state, op.result, op.sequence, "
                    "r.state AS run_state, r.updated AS updated "
                    "FROM agent_operations op "
                    "JOIN agent_runs r ON r.run = op.run "
                    "WHERE op.id=? AND r.session=? AND r.project=? "
                    "LIMIT 1",
                    (op_id, session, project),
                ).fetchone()
                if not row:
                    # Only resolve exact public aliases within this project and session.
                    # Include already undone operations so a replay cannot be retargeted.
                    matches = c.execute(
                        "SELECT op.id, op.run, op.tool, op.state, op.result, op.sequence, "
                        "r.state AS run_state, r.updated AS updated "
                        "FROM agent_operations op JOIN agent_runs r ON r.run=op.run "
                        "WHERE r.session=? AND r.project=? AND (?='' OR op.run=?) "
                        "AND op.tool!='operation.undo' AND op.state IN ('verified','partial','undone') "
                        "AND CASE WHEN json_valid(op.result) THEN ("
                        "json_extract(op.result, '$.undoToken') IS NOT NULL AND "
                        "((json_type(op.result, '$.callId')='text' AND trim(json_extract(op.result, '$.callId'))=?) OR "
                        "(json_type(op.result, '$.operationId')='text' AND trim(json_extract(op.result, '$.operationId'))=?))) "
                        "ELSE 0 END LIMIT 2",
                        (session, project, t_id, t_id, op_id, op_id),
                    ).fetchall()
                    if len(matches) > 1:
                        return {"ambiguous": True}
                    row = matches[0] if matches else None
                if not row:
                    return None
                pub = self._public_operation_row(row, include_run_state=True)
                return {
                    "operationId": pub["operationId"],
                    "turnId": pub["turnId"],
                    "runState": pub["runState"],
                    "tool": pub["tool"],
                    "target": pub["target"],
                    "state": pub["state"],
                    "undoable": pub["undoable"],
                    "summary": pub["summary"],
                }
            if t_id:
                run_row = c.execute(
                    "SELECT run, state FROM agent_runs WHERE run=? AND session=? AND project=? LIMIT 1",
                    (t_id, session, project),
                ).fetchone()
                if not run_row:
                    return None
                op_rows = c.execute(
                    "SELECT op.id, op.run, op.tool, op.state, op.result, op.sequence, "
                    "r.state AS run_state, r.updated AS updated "
                    "FROM agent_operations op "
                    "JOIN agent_runs r ON r.run = op.run "
                    "WHERE r.run=? AND r.session=? AND r.project=? "
                    "ORDER BY op.sequence DESC, op.rowid DESC",
                    (t_id, session, project),
                ).fetchall()
                undoable_ids = [
                    self._public_operation_row(r)["operationId"]
                    for r in op_rows
                    if self._public_operation_row(r)["undoable"]
                ]
                return {
                    "turnId": str(run_row["run"]),
                    "runState": str(run_row["state"] or ""),
                    "undoableCount": len(undoable_ids),
                    "operationIds": undoable_ids,
                }
        return None

    @staticmethod
    def _mark_host_verification_undone(hv, *, partial: bool = False, remaining_ids: list[str] | None = None, undone_ids: list[str] | None = None):
        if not isinstance(hv, dict):
            return
        if "initialStatus" not in hv:
            hv["initialStatus"] = hv.get("status")
        if "initialUndoable" not in hv:
            hv["initialUndoable"] = bool(hv.get("undoable", False))
        if partial:
            rem = list(remaining_ids or [])
            hv["undoable"] = bool(rem)
            hv["currentUndoable"] = bool(rem)
            hv["partialUndo"] = bool(rem)
            hv["undone"] = not bool(rem)
            hv["remainingOperationIds"] = rem
            if undone_ids is not None:
                hv["undoneOperationIds"] = sorted(set(hv.get("undoneOperationIds") or []) | set(undone_ids))
            if not rem:
                hv["status"] = "undone"
        else:
            hv["status"] = "undone"
            hv["undoable"] = False
            hv["currentUndoable"] = False
            hv["undone"] = True
            hv["partialUndo"] = False
            hv["remainingOperationIds"] = []

    @staticmethod
    def _mark_receipt_undone(receipt, host_summary):
        receipt.update(
            status="undone",
            conversationStatus="undone",
            mutated=False,
            mutationStatus="undone",
            undoToken=None,
            undoKind="none",
            undoable=False,
            goalCoverage="undone",
            allGoalsVerified=False,
            hostSummary=host_summary,
        )
        if isinstance(receipt.get("hostVerification"), dict):
            Journal._mark_host_verification_undone(receipt["hostVerification"], partial=False)
        if isinstance(receipt.get("recoveries"), list):
            for rec in receipt["recoveries"]:
                if isinstance(rec, dict) and rec.get("kind") == "undo":
                    rec["undoable"] = False
                    rec["undone"] = True
                    rec["status"] = "undone"

    @staticmethod
    def _mark_workflow_undone(wf, host_summary):
        wf.update(
            status="undone",
            conversationStatus="undone",
            mutated=False,
            mutationStatus="undone",
            changesRecorded=False,
            mutationConfirmed=False,
            undoable=False,
            goalCoverage="undone",
            allGoalsVerified=False,
        )
        gate = wf.get("gate")
        if isinstance(gate, dict):
            gate.update(passed=False, required="undone", allGoalsVerified=False)
        else:
            wf["gate"] = {"passed": False, "required": "undone", "allGoalsVerified": False}
        if isinstance(wf.get("hostVerification"), dict):
            Journal._mark_host_verification_undone(wf["hostVerification"], partial=False)
        if isinstance(wf.get("operationReceipt"), dict):
            Journal._mark_receipt_undone(wf["operationReceipt"], host_summary)

    @staticmethod
    def _sync_persisted_messages_meta(conn, data: dict) -> None:
        for msg_key in ("assistantMessage", "systemMessage"):
            msg = data.get(msg_key)
            if not isinstance(msg, dict):
                continue
            mid = str(msg.get("id") or "").strip()
            meta = msg.get("meta")
            if not mid or not isinstance(meta, dict):
                continue
            try:
                conn.execute("UPDATE messages SET meta_json=? WHERE id=?", (encode(meta), mid))
            except Exception:
                pass

    def record_undo(self, rid):
        with self.connect() as c:
            row = c.execute("SELECT response FROM agent_runs WHERE run=?", (rid,)).fetchone()
            if not row or not row["response"]:
                return
            data = json.loads(row["response"])
            host_summary = "已核对撤回本轮改动。"
            data.update(
                status="undone",
                conversationStatus="undone",
                mutated=False,
                mutationStatus="undone",
                undoable=False,
                goalCoverage="undone",
                allGoalsVerified=False,
            )
            data.pop("deliverable", None)
            # Never overwrite assistantMessage["content"]; preserve original model text (or "").
            for msg_key in ("assistantMessage", "systemMessage"):
                msg = data.get(msg_key)
                if not isinstance(msg, dict):
                    continue
                meta = msg.get("meta")
                if not isinstance(meta, dict):
                    continue
                meta.pop("deliverable", None)
                meta.update(
                    undoable=False,
                    mutationStatus="undone",
                    goalCoverage="undone",
                    allGoalsVerified=False,
                )
                if isinstance(meta.get("workflow"), dict):
                    self._mark_workflow_undone(meta["workflow"], host_summary)
                if isinstance(meta.get("operationReceipt"), dict):
                    self._mark_receipt_undone(meta["operationReceipt"], host_summary)
            if isinstance(data.get("workflow"), dict):
                self._mark_workflow_undone(data["workflow"], host_summary)
            if isinstance(data.get("hostVerification"), dict):
                self._mark_host_verification_undone(data["hostVerification"], partial=False)
            if isinstance(data.get("operationReceipt"), dict):
                self._mark_receipt_undone(data["operationReceipt"], host_summary)
                data["receipts"] = [data["operationReceipt"]]
            elif isinstance(data.get("receipts"), list):
                for item in data["receipts"]:
                    if isinstance(item, dict):
                        self._mark_receipt_undone(item, host_summary)
            c.execute("UPDATE agent_runs SET state='undone',response=? WHERE run=?", (encode(data), rid))
            self._sync_persisted_messages_meta(c, data)

    def record_partial_undo(self, rid, *, undone_ids: set[str], remaining_ids: list[str]):
        with self.connect() as c:
            row = c.execute("SELECT response FROM agent_runs WHERE run=?", (rid,)).fetchone()
            if not row or not row["response"]:
                return
            data = json.loads(row["response"])

            def _patch_ops_list(ops_list):
                if not isinstance(ops_list, list):
                    return
                for item in ops_list:
                    if not isinstance(item, dict):
                        continue
                    oid = str(item.get("id") or item.get("callId") or item.get("operationId") or "")
                    if oid and oid in undone_ids:
                        item["state"] = "undone"
                        item["status"] = "undone"
                        item["undoable"] = False
                        item["undone"] = True

            def _patch_recoveries(rec_list):
                if not isinstance(rec_list, list):
                    return
                for item in rec_list:
                    if not isinstance(item, dict):
                        continue
                    oid = str(item.get("operationId") or item.get("id") or item.get("callId") or "")
                    if oid and oid in undone_ids:
                        item["undoable"] = False
                        item["undone"] = True
                        item["status"] = "undone"

            def _patch_receipt_obj(rec):
                if not isinstance(rec, dict):
                    return
                _patch_ops_list(rec.get("operations"))
                _patch_ops_list(rec.get("undoableOperations"))
                _patch_recoveries(rec.get("recoveries"))
                if isinstance(rec.get("undoableOperations"), list):
                    rec["undoableOperations"] = [
                        op for op in rec["undoableOperations"]
                        if isinstance(op, dict)
                        and str(op.get("id") or op.get("callId") or op.get("operationId") or "") not in undone_ids
                    ]
                rec["partialUndo"] = bool(remaining_ids)
                rec["remainingOperationIds"] = list(remaining_ids)
                rec["undoneOperationIds"] = sorted(
                    set(rec.get("undoneOperationIds") or []) | set(undone_ids)
                )
                rec["undoable"] = bool(remaining_ids)
                if isinstance(rec.get("hostVerification"), dict):
                    Journal._mark_host_verification_undone(
                        rec["hostVerification"],
                        partial=True,
                        remaining_ids=remaining_ids,
                        undone_ids=list(undone_ids),
                    )

            _patch_ops_list(data.get("operations"))
            _patch_ops_list(data.get("undoableOperations"))
            _patch_recoveries(data.get("recoveries"))
            if isinstance(data.get("undoableOperations"), list):
                data["undoableOperations"] = [
                    op for op in data["undoableOperations"]
                    if isinstance(op, dict)
                    and str(op.get("id") or op.get("callId") or op.get("operationId") or "") not in undone_ids
                ]
            data["partialUndo"] = bool(remaining_ids)
            data["remainingOperationIds"] = list(remaining_ids)
            data["undoneOperationIds"] = sorted(
                set(data.get("undoneOperationIds") or []) | set(undone_ids)
            )
            data["undoable"] = bool(remaining_ids)
            if isinstance(data.get("workflow"), dict):
                data["workflow"]["undoable"] = bool(remaining_ids)
                if isinstance(data["workflow"].get("hostVerification"), dict):
                    Journal._mark_host_verification_undone(
                        data["workflow"]["hostVerification"],
                        partial=True,
                        remaining_ids=remaining_ids,
                        undone_ids=list(undone_ids),
                    )
                if isinstance(data["workflow"].get("operationReceipt"), dict):
                    _patch_receipt_obj(data["workflow"]["operationReceipt"])
            if isinstance(data.get("hostVerification"), dict):
                Journal._mark_host_verification_undone(
                    data["hostVerification"],
                    partial=True,
                    remaining_ids=remaining_ids,
                    undone_ids=list(undone_ids),
                )
            if isinstance(data.get("operationReceipt"), dict):
                _patch_receipt_obj(data["operationReceipt"])
            if isinstance(data.get("receipts"), list):
                for item in data["receipts"]:
                    _patch_receipt_obj(item)
            for msg_key in ("assistantMessage", "systemMessage"):
                msg = data.get(msg_key)
                if not isinstance(msg, dict):
                    continue
                meta = msg.get("meta")
                if not isinstance(meta, dict):
                    continue
                meta["partialUndo"] = bool(remaining_ids)
                meta["remainingOperationIds"] = list(remaining_ids)
                meta["undoneOperationIds"] = sorted(
                    set(meta.get("undoneOperationIds") or []) | set(undone_ids)
                )
                meta["undoable"] = bool(remaining_ids)
                if isinstance(meta.get("workflow"), dict):
                    meta["workflow"]["undoable"] = bool(remaining_ids)
                    if isinstance(meta["workflow"].get("hostVerification"), dict):
                        Journal._mark_host_verification_undone(
                            meta["workflow"]["hostVerification"],
                            partial=True,
                            remaining_ids=remaining_ids,
                            undone_ids=list(undone_ids),
                        )
                    if isinstance(meta["workflow"].get("operationReceipt"), dict):
                        _patch_receipt_obj(meta["workflow"]["operationReceipt"])
                if isinstance(meta.get("operationReceipt"), dict):
                    _patch_receipt_obj(meta["operationReceipt"])
                if isinstance(meta.get("receipts"), list):
                    for item in meta["receipts"]:
                        _patch_receipt_obj(item)
            c.execute("UPDATE agent_runs SET response=? WHERE run=?", (encode(data), rid))
            self._sync_persisted_messages_meta(c, data)

    @staticmethod
    def _hydrate_pending_plan(row):
        return {
            "id": row["id"],
            "session": row["session"],
            "project": row["project"],
            "runId": row["run_id"],
            "originalText": row["original_text"],
            "modelMessage": row["model_message"],
            "scope": json.loads(row["scope"]),
            "constraints": json.loads(row["constraints"]),
            "version": row["version"],
            "state": row["state"],
            "createdAt": row["created_at"],
            "expiresAt": row["expires_at"],
            "consumedBy": row["consumed_by"],
            "updatedAt": row["updated_at"],
        }

    def save_pending_plan(
        self,
        session,
        project,
        run_id,
        original_text,
        model_message,
        scope,
        constraints=None,
        *,
        version="",
        ttl_sec=1800.0,
    ):
        plan_id = uid("plan")
        now = time.time()
        expires_at = now + float(ttl_sec)
        scope_val = {} if scope is None else scope
        constraints_val = [] if constraints is None else constraints
        with self.connect() as c:
            c.execute(
                "UPDATE agent_pending_plans SET state='superseded',updated_at=? WHERE session=? AND state='pending'",
                (now, session),
            )
            c.execute(
                "INSERT INTO agent_pending_plans("
                "id,session,project,run_id,original_text,model_message,scope,constraints,"
                "version,state,created_at,expires_at,consumed_by,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?,NULL,?)",
                (
                    plan_id,
                    session,
                    project,
                    run_id,
                    str(original_text or ""),
                    str(model_message or ""),
                    encode(scope_val),
                    encode(constraints_val),
                    str(version or ""),
                    now,
                    expires_at,
                    now,
                ),
            )
        return {
            "id": plan_id,
            "session": session,
            "project": project,
            "runId": run_id,
            "originalText": str(original_text or ""),
            "modelMessage": str(model_message or ""),
            "scope": scope_val,
            "constraints": constraints_val,
            "version": str(version or ""),
            "state": "pending",
            "createdAt": now,
            "expiresAt": expires_at,
            "consumedBy": None,
            "updatedAt": now,
        }

    def get_active_pending_plan(self, session, project):
        now = time.time()
        with self.connect() as c:
            row = c.execute(
                "SELECT * FROM agent_pending_plans "
                "WHERE session=? AND project=? AND state='pending' AND expires_at>? "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (session, project, now),
            ).fetchone()
        return self._hydrate_pending_plan(row) if row else None

    def consume_pending_plan(self, plan_id, run_id):
        now = time.time()
        with self.connect() as c:
            cur = c.execute(
                "UPDATE agent_pending_plans SET state='consumed',consumed_by=?,updated_at=? "
                "WHERE id=? AND state='pending' AND expires_at>?",
                (run_id, now, plan_id, now),
            )
        return cur.rowcount == 1

    def cancel_pending_plan(self, session, project=None, reason="cancelled"):
        now = time.time()
        state = str(reason or "cancelled").strip() or "cancelled"
        with self.connect() as c:
            if project is not None:
                cur = c.execute(
                    "UPDATE agent_pending_plans SET state=?,updated_at=? "
                    "WHERE session=? AND project=? AND state='pending'",
                    (state, now, session, project),
                )
            else:
                cur = c.execute(
                    "UPDATE agent_pending_plans SET state=?,updated_at=? "
                    "WHERE session=? AND state='pending'",
                    (state, now, session),
                )
        return cur.rowcount

    @staticmethod
    def _hydrate_task(row):
        return {
            "id": row["id"],
            "session": row["session"],
            "project": row["project"],
            "status": row["status"],
            "title": row["title"],
            "goals": json.loads(row["goals_json"] or "[]"),
            "completedOps": json.loads(row["completed_ops_json"] or "[]"),
            "failedOps": json.loads(row["failed_ops_json"] or "[]"),
            "openQuestion": row["open_question"],
            "lastRunId": row["last_run_id"],
            "version": row["version"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    @staticmethod
    def _hydrate_approval(row):
        return {
            "id": row["id"],
            "session": row["session"],
            "project": row["project"],
            "taskId": row["task_id"],
            "tool": row["tool"],
            "argsDigest": row["args_digest"],
            "target": row["target"],
            "targetVersion": row["target_version"],
            "state": row["state"],
            "expiresAt": row["expires_at"],
            "createdAt": row["created_at"],
            "consumedBy": row["consumed_by"],
        }

    def get_active_task(self, session, project):
        with self.connect() as c:
            row = c.execute(
                "SELECT * FROM agent_tasks "
                "WHERE session=? AND project=? AND status IN ('active','waiting_user','partial') "
                "ORDER BY updated_at DESC, rowid DESC LIMIT 1",
                (session, project),
            ).fetchone()
        return self._hydrate_task(row) if row else None

    def get_task(self, task_id, session=None, project=None):
        if not task_id:
            return None
        clauses = ["id=?"]
        params = [task_id]
        if session is not None:
            clauses.append("session=?")
            params.append(session)
        if project is not None:
            clauses.append("project=?")
            params.append(project)
        with self.connect() as c:
            row = c.execute(
                "SELECT * FROM agent_tasks WHERE " + " AND ".join(clauses),
                tuple(params),
            ).fetchone()
        return self._hydrate_task(row) if row else None

    def create_or_update_task(
        self,
        session,
        project,
        *,
        task_id=None,
        title="",
        status="active",
        goals=None,
        open_question="",
        run_id="",
    ):
        now = time.time()
        with self.connect() as c:
            if task_id:
                existing = c.execute(
                    "SELECT * FROM agent_tasks WHERE id=? AND session=? AND project=?",
                    (task_id, session, project),
                ).fetchone()
                if existing:
                    merged_goals = (
                        self._merge_goals(json.loads(existing["goals_json"] or "[]"), goals)
                        if goals is not None
                        else json.loads(existing["goals_json"] or "[]")
                    )
                    new_title = str(title or existing["title"] or "")
                    new_question = existing["open_question"] if open_question is None else str(open_question)
                    new_run = str(run_id or existing["last_run_id"] or "")
                    new_version = int(existing["version"] or 1) + 1
                    c.execute(
                        "UPDATE agent_tasks SET status=?,title=?,goals_json=?,open_question=?,"
                        "last_run_id=?,version=?,updated_at=? WHERE id=?",
                        (
                            str(status or existing["status"]),
                            new_title,
                            encode(merged_goals),
                            new_question,
                            new_run,
                            new_version,
                            now,
                            task_id,
                        ),
                    )
                    row = c.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
                    return self._hydrate_task(row)
            tid = uid("task")
            goals_val = list(goals) if goals is not None else []
            c.execute(
                "INSERT INTO agent_tasks("
                "id,session,project,status,title,goals_json,completed_ops_json,failed_ops_json,"
                "open_question,last_run_id,version,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,'[]','[]',?,?,1,?,?)",
                (
                    tid,
                    session,
                    project,
                    str(status or "active"),
                    str(title or ""),
                    encode(goals_val),
                    "" if open_question is None else str(open_question),
                    str(run_id or ""),
                    now,
                    now,
                ),
            )
            row = c.execute("SELECT * FROM agent_tasks WHERE id=?", (tid,)).fetchone()
            return self._hydrate_task(row)

    @staticmethod
    def _merge_goals(existing, incoming):
        if not incoming:
            return list(existing)
        merged = list(existing)
        seen_ids = {str(g.get("id")) for g in merged if isinstance(g, dict) and g.get("id")}
        seen_keys = {
            (str(g.get("target") or "").strip(), str(g.get("effect") or "").strip().lower())
            for g in merged
            if isinstance(g, dict)
        }
        for item in incoming:
            if not isinstance(item, dict):
                continue
            gid = str(item.get("id") or "")
            key = (str(item.get("target") or "").strip(), str(item.get("effect") or "").strip().lower())
            if (gid and gid in seen_ids) or (key[0] and key in seen_keys):
                continue
            merged.append(dict(item))
            if gid:
                seen_ids.add(gid)
            if key[0]:
                seen_keys.add(key)
        return merged

    @staticmethod
    def _op_target(op):
        return str((op or {}).get("target") or "").strip()

    @classmethod
    def _matches_recovery(cls, failure, verified, project, run_id):
        recovered = verified.get("recoveredCallIds")
        if "recoveredCallIds" not in verified:
            # Legacy project-file callers record bare outcomes without run or call IDs.
            bare = ("callId", "runId", "status", "writeIntentDigest", "mutated")
            return bool(
                str(verified.get("tool") or "").startswith("project.")
                and not any(key in entry for entry in (failure, verified) for key in bare)
                and failure.get("tool") == verified.get("tool")
                and failure.get("effect") == verified.get("effect")
                and cls._op_target(verified)
                and cls._op_target(failure) == cls._op_target(verified)
            )
        same_turn_match = bool(
            verified.get("callId") and failure.get("callId")
            and isinstance(recovered, list) and failure["callId"] in recovered
            and run_id and failure.get("runId") == verified.get("runId") == run_id
            and failure.get("projectId") == verified.get("projectId") == project
            and failure.get("studioId") == verified.get("studioId")
            and failure.get("tool") == verified.get("tool")
            and verified.get("writeIntentDigest")
            and failure.get("writeIntentDigest") == verified["writeIntentDigest"]
            and failure.get("mutated") is False
            and failure.get("status") in ("rejected", "conflict", "stale_target")
        )
        if same_turn_match:
            return True
        recovered_refs = verified.get("recoveredRefs")
        if isinstance(recovered_refs, list) and recovered_refs:
            f_run = str(failure.get("runId") or "").strip()
            f_call = str(failure.get("callId") or "").strip()
            v_run = str(verified.get("runId") or "").strip()
            f_sid = str(failure.get("studioId") or "").strip()
            v_sid = str(verified.get("studioId") or "").strip()
            ref_matched = any(
                isinstance(ref, dict)
                and str(ref.get("runId") or "").strip() == f_run
                and str(ref.get("callId") or "").strip() == f_call
                for ref in recovered_refs
            )
            return bool(
                ref_matched
                and f_run and f_call and v_run and f_run != v_run and v_run == run_id
                and project and failure.get("projectId") == verified.get("projectId") == project
                and f_sid and v_sid and f_sid == v_sid
                and failure.get("tool") == verified.get("tool")
                and verified.get("writeIntentDigest")
                and failure.get("writeIntentDigest") == verified["writeIntentDigest"]
                and failure.get("mutated") is False
                and failure.get("status") in ("rejected", "conflict", "stale_target")
            )
        return False

    def record_task_progress(
        self,
        task_id,
        *,
        goals=None,
        verified_op=None,
        failed_op=None,
        open_question=None,
        status=None,
        run_id=None,
    ):
        if not task_id:
            return None
        now = time.time()
        with self.connect() as c:
            row = c.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            if not row:
                return None
            cur_goals = json.loads(row["goals_json"] or "[]")
            completed = json.loads(row["completed_ops_json"] or "[]")
            failed = json.loads(row["failed_ops_json"] or "[]")
            if goals is not None:
                cur_goals = self._merge_goals(cur_goals, goals)
            if verified_op is not None and isinstance(verified_op, dict):
                op_entry = dict(verified_op)
                call_id = op_entry.get("callId")
                if not any(
                    (call_id and e.get("callId") == call_id)
                    or (
                        not call_id
                        and self._op_target(e) == self._op_target(op_entry)
                        and e.get("tool") == op_entry.get("tool")
                        and e.get("runId") == op_entry.get("runId")
                    )
                    for e in completed
                ):
                    completed.append(op_entry)
                # Only the runtime can assert a verified match across target aliases.
                failed = [
                    failure for failure in failed
                    if not self._matches_recovery(failure, op_entry, row["project"], run_id)
                ]
            if failed_op is not None and isinstance(failed_op, dict):
                f_entry = dict(failed_op)
                call_id = f_entry.get("callId")
                if not any(
                    (call_id and e.get("callId") == call_id)
                    or (
                        not call_id
                        and self._op_target(e) == self._op_target(f_entry)
                        and e.get("tool") == f_entry.get("tool")
                        and e.get("reason") == f_entry.get("reason")
                    )
                    for e in failed
                ):
                    failed.append(f_entry)
            new_question = row["open_question"] if open_question is None else str(open_question)
            new_status = row["status"] if status is None else str(status)
            new_run = row["last_run_id"] if run_id is None else str(run_id)
            new_version = int(row["version"] or 1) + 1
            c.execute(
                "UPDATE agent_tasks SET status=?,goals_json=?,completed_ops_json=?,failed_ops_json=?,"
                "open_question=?,last_run_id=?,version=?,updated_at=? WHERE id=?",
                (
                    new_status,
                    encode(cur_goals),
                    encode(completed),
                    encode(failed),
                    new_question,
                    new_run,
                    new_version,
                    now,
                    task_id,
                ),
            )
            updated = c.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            return self._hydrate_task(updated)

    def mark_task_undone(self, session, project, run_id, *, call_ids=None):
        now = time.time()
        changed = 0
        target_calls = set(call_ids) if call_ids is not None else None
        with self.connect() as c:
            rows = c.execute(
                "SELECT * FROM agent_tasks WHERE session=? AND project=?",
                (session, project),
            ).fetchall()
            for row in rows:
                completed = json.loads(row["completed_ops_json"] or "[]")
                if target_calls is not None:
                    remaining = [
                        op
                        for op in completed
                        if not (op.get("runId") == run_id and op.get("callId") in target_calls)
                    ]
                else:
                    remaining = [op for op in completed if op.get("runId") != run_id]
                if len(remaining) == len(completed):
                    continue
                failed = json.loads(row["failed_ops_json"] or "[]")
                new_status = row["status"]
                if not remaining and not failed and not row["open_question"]:
                    new_status = "undone"
                elif new_status == "completed":
                    new_status = "partial" if remaining else "active"
                c.execute(
                    "UPDATE agent_tasks SET completed_ops_json=?,status=?,version=version+1,updated_at=? "
                    "WHERE id=?",
                    (encode(remaining), new_status, now, row["id"]),
                )
                changed += 1
        return changed

    def close_task(self, task_id, status="completed"):
        now = time.time()
        with self.connect() as c:
            cur = c.execute(
                "UPDATE agent_tasks SET status=?,version=version+1,updated_at=? WHERE id=?",
                (str(status or "completed"), now, task_id),
            )
        return cur.rowcount == 1

    def pause_task(self, task_id, *, session=None, project=None):
        if not task_id:
            return None
        now = time.time()
        clauses = ["id=?"]
        params = [task_id]
        if session is not None:
            clauses.append("session=?")
            params.append(session)
        if project is not None:
            clauses.append("project=?")
            params.append(project)
        with self.connect() as c:
            row = c.execute("SELECT * FROM agent_tasks WHERE " + " AND ".join(clauses), tuple(params)).fetchone()
            if not row:
                return None
            c.execute(
                "UPDATE agent_tasks SET status='paused',version=version+1,updated_at=? WHERE id=?",
                (now, task_id),
            )
            updated = c.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            return self._hydrate_task(updated)

    def cancel_task(self, task_id, *, session=None, project=None):
        if not task_id:
            return None
        now = time.time()
        clauses = ["id=?"]
        params = [task_id]
        if session is not None:
            clauses.append("session=?")
            params.append(session)
        if project is not None:
            clauses.append("project=?")
            params.append(project)
        with self.connect() as c:
            row = c.execute("SELECT * FROM agent_tasks WHERE " + " AND ".join(clauses), tuple(params)).fetchone()
            if not row:
                return None
            c.execute(
                "UPDATE agent_tasks SET status='cancelled',open_question='',version=version+1,updated_at=? WHERE id=?",
                (now, task_id),
            )
            updated = c.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            return self._hydrate_task(updated)

    def get_latest_project_task(self, project, *, statuses=("active", "waiting_user", "paused", "partial")):
        if not project:
            return None
        allowed = tuple(str(s) for s in statuses if s)
        if not allowed:
            return None
        placeholders = ",".join("?" for _ in allowed)
        with self.connect() as c:
            row = c.execute(
                f"SELECT * FROM agent_tasks WHERE project=? AND status IN ({placeholders}) "
                "ORDER BY updated_at DESC, rowid DESC LIMIT 1",
                (project, *allowed),
            ).fetchone()
        return self._hydrate_task(row) if row else None

    def list_project_tasks(self, project, limit=10):
        if not project:
            return []
        cap = max(1, min(int(limit or 10), 100))
        with self.connect() as c:
            rows = c.execute(
                "SELECT * FROM agent_tasks WHERE project=? ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                (project, cap),
            ).fetchall()
        return [self._hydrate_task(r) for r in rows]

    def resume_task(self, task_id, session, project, *, allow_cross_session=False):
        if not task_id:
            return None
        now = time.time()
        with self.connect() as c:
            row = c.execute(
                "SELECT * FROM agent_tasks WHERE id=? AND session=? AND project=?",
                (task_id, session, project),
            ).fetchone()
            if not row and allow_cross_session:
                row = c.execute(
                    "SELECT * FROM agent_tasks WHERE id=? AND project=?",
                    (task_id, project),
                ).fetchone()
            if not row:
                return None
            c.execute(
                "UPDATE agent_tasks SET status='paused',version=version+1,updated_at=? "
                "WHERE session=? AND project=? AND id!=? AND status IN ('active','waiting_user')",
                (now, session, project, task_id),
            )
            c.execute(
                "UPDATE agent_tasks SET session=?,status='active',version=version+1,updated_at=? WHERE id=?",
                (session, now, task_id),
            )
            updated = c.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            return self._hydrate_task(updated)

    def revise_task_goals(self, task_id, goals, *, replace=True, session=None, project=None):
        if not task_id:
            return None
        now = time.time()
        clauses = ["id=?"]
        params = [task_id]
        if session is not None:
            clauses.append("session=?")
            params.append(session)
        if project is not None:
            clauses.append("project=?")
            params.append(project)
        with self.connect() as c:
            row = c.execute("SELECT * FROM agent_tasks WHERE " + " AND ".join(clauses), tuple(params)).fetchone()
            if not row:
                return None
            incoming = list(goals) if goals is not None else []
            if replace:
                new_goals = incoming
                allowed_targets = {
                    str(g.get("target") or "").strip()
                    for g in new_goals
                    if isinstance(g, dict) and str(g.get("target") or "").strip()
                }
                completed = [
                    op
                    for op in json.loads(row["completed_ops_json"] or "[]")
                    if self._op_target(op) in allowed_targets
                ]
                failed = [
                    op
                    for op in json.loads(row["failed_ops_json"] or "[]")
                    if self._op_target(op) in allowed_targets
                ]
            else:
                new_goals = self._merge_goals(json.loads(row["goals_json"] or "[]"), incoming)
                completed = json.loads(row["completed_ops_json"] or "[]")
                failed = json.loads(row["failed_ops_json"] or "[]")
            c.execute(
                "UPDATE agent_tasks SET goals_json=?,completed_ops_json=?,failed_ops_json=?,"
                "version=version+1,updated_at=? WHERE id=?",
                (encode(new_goals), encode(completed), encode(failed), now, task_id),
            )
            updated = c.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            return self._hydrate_task(updated)

    def list_tasks(self, session, project, limit=10):
        cap = max(1, min(int(limit or 10), 100))
        with self.connect() as c:
            rows = c.execute(
                "SELECT * FROM agent_tasks WHERE session=? AND project=? "
                "ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                (session, project, cap),
            ).fetchall()
        return [self._hydrate_task(r) for r in rows]

    def create_approval(
        self,
        session,
        project,
        tool,
        args_digest,
        *,
        task_id="",
        target="",
        target_version="",
        ttl_sec=600.0,
    ):
        aid = uid("appr")
        now = time.time()
        expires_at = now + float(ttl_sec)
        with self.connect() as c:
            c.execute(
                "INSERT INTO agent_approvals("
                "id,session,project,task_id,tool,args_digest,target,target_version,"
                "state,expires_at,created_at,consumed_by) "
                "VALUES(?,?,?,?,?,?,?,?,'pending',?,?,NULL)",
                (
                    aid,
                    session,
                    project,
                    str(task_id or ""),
                    str(tool or ""),
                    str(args_digest or ""),
                    str(target or ""),
                    str(target_version or ""),
                    expires_at,
                    now,
                ),
            )
            row = c.execute("SELECT * FROM agent_approvals WHERE id=?", (aid,)).fetchone()
            return self._hydrate_approval(row)

    def get_approval(self, approval_id):
        if not approval_id:
            return None
        with self.connect() as c:
            row = c.execute("SELECT * FROM agent_approvals WHERE id=?", (approval_id,)).fetchone()
        return self._hydrate_approval(row) if row else None

    def verify_and_consume_approval(
        self,
        approval_id,
        *,
        session,
        project,
        tool,
        args_digest,
        target_version="",
        run_id="",
    ):
        now = time.time()
        with self.connect() as c:
            row = c.execute("SELECT * FROM agent_approvals WHERE id=?", (approval_id,)).fetchone()
            if not row:
                return {"ok": False, "code": "not_found", "reason": "审批记录不存在。"}
            if row["session"] != session or row["project"] != project:
                return {"ok": False, "code": "scope_mismatch", "reason": "审批记录与当前工程或会话不匹配。"}
            if row["tool"] != tool:
                return {"ok": False, "code": "tool_mismatch", "reason": "审批记录与当前工具不匹配。"}
            if row["args_digest"] != args_digest:
                return {"ok": False, "code": "args_changed", "reason": "操作参数已改变，审批已失效。"}
            if row["state"] not in ("pending", "approved"):
                return {"ok": False, "code": "invalid_state", "reason": "审批记录已失效或已使用。"}
            if row["expires_at"] <= now:
                return {"ok": False, "code": "expired", "reason": "审批记录已过期，请重新确认。"}
            if row["target_version"] and row["target_version"] != str(target_version or ""):
                return {"ok": False, "code": "version_stale", "reason": "目标版本已变化，审批已失效。"}
            cur = c.execute(
                "UPDATE agent_approvals SET state='consumed',consumed_by=? "
                "WHERE id=? AND state IN ('pending','approved') AND expires_at>?",
                (str(run_id or ""), approval_id, now),
            )
            if cur.rowcount != 1:
                return {"ok": False, "code": "already_consumed", "reason": "审批记录已被消费。"}
            updated = c.execute("SELECT * FROM agent_approvals WHERE id=?", (approval_id,)).fetchone()
            return {"ok": True, "approval": self._hydrate_approval(updated)}
