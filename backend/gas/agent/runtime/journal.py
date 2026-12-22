"""Durable run admission and write-ahead tool journal on StudioDB."""

from contextlib import closing, contextmanager
import json
import time
import os
from .contracts import encode, uid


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
            """)
            # A killed writer may have committed remotely. Never replay on startup.
            for row in conn.execute("SELECT run,scope FROM agent_runs WHERE state='running'").fetchall():
                pid = json.loads(row["scope"]).get("ownerPid")
                if pid:
                    try:
                        os.kill(pid, 0)
                        continue
                    except PermissionError:
                        continue
                    except ProcessLookupError:
                        pass
                conn.execute(
                    "UPDATE agent_operations SET state='unknown' WHERE run=? AND state IN ('sent','undoing')",
                    (row["run"],),
                )
                conn.execute(
                    "UPDATE agent_runs SET state='interrupted' WHERE run=? AND state='running'", (row["run"],)
                )

    @contextmanager
    def connect(self):
        with closing(self.db._connect()) as conn, conn:
            yield conn

    def accept(self, session, project, request, fingerprint, scope):
        rid = uid("run")
        scope["ownerPid"] = os.getpid()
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

    def record_undo(self, rid):
        with self.connect() as c:
            row = c.execute("SELECT response FROM agent_runs WHERE run=?", (rid,)).fetchone()
            if not row or not row["response"]:
                return
            data = json.loads(row["response"])
            data.update(status="undone", reply="本轮改动已撤回。", mutated=False)
            data.pop("deliverable", None)
            msg = data.get("assistantMessage") or {}
            msg["content"] = data["reply"]
            meta = msg.get("meta") or {}
            meta.pop("deliverable", None)
            for w in (data.get("workflow") or {}, meta.get("workflow") or {}):
                w.update(status="undone", mutated=False, changesRecorded=False, mutationConfirmed=False)
            for r in [data, meta, data.get("workflow") or {}, meta.get("workflow") or {}]:
                if r.get("operationReceipt"):
                    r["operationReceipt"].update(status="undone", undoToken=None, mutated=False)
            data["receipts"] = [data["operationReceipt"]]
            c.execute("UPDATE agent_runs SET state='undone',response=? WHERE run=?", (encode(data), rid))
