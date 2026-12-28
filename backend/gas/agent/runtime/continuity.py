"""Progress-based execution and scoped, read-only restart projection."""
from __future__ import annotations

import json
from collections import deque
from pathlib import Path
from . import read_freshness
from .contracts import digest


class ProgressWatch:
    """Pause repeated cycles of unchanged observations, never new pages or changes."""
    def __init__(self):
        self.recent = deque(maxlen=24)
        self.paused = False

    def reset(self):
        self.recent.clear()
        self.paused = False

    def record(self, signatures):
        if not signatures:
            self.reset()
            return
        self.recent.append(digest(sorted(digest(sig) for sig in signatures)))
        rows = list(self.recent)
        # A,A,A,A or AB,AB,AB etc. Honor single rechecks and re-reading after edits.
        self.paused = any(
            len(rows) >= size * repeats and rows[-size * repeats:] == rows[-size:] * repeats
            for size in range(1, 9) for repeats in (4 if size == 1 else 3,)
        )


def _record(raw):
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def resume_context(journal, session, project, project_binding, worker, root):
    """Use the durable journal, not a provider session or a replayable command."""
    with journal.connect() as db:
        previous = db.execute(
            "SELECT run,state,scope FROM agent_runs WHERE session=? AND project=? "
            "AND state!='running' ORDER BY updated DESC,rowid DESC LIMIT 1", (session,project)
        ).fetchone()
        if not previous or previous["state"] not in {
            "partial", "blocked", "cancelled", "unknown", "interrupted", "failed", "error"
        }:
            return None
        scope = _record(previous["scope"])
        if scope.get("projectBinding") != project_binding or scope.get("worker") != worker:
            return None
        rid = previous["run"]
        rows = db.execute(
            "SELECT id,tool,state,result FROM agent_operations WHERE run=? "
            "ORDER BY sequence DESC LIMIT 12", (rid,)
        ).fetchall()
        uncertain = db.execute(
            "SELECT 1 FROM agent_operations WHERE run=? AND state IN "
            "('prepared','sent','undoing','unknown','partial') LIMIT 1", (rid,)
        ).fetchone()
        reads = db.execute(
            "SELECT data FROM agent_events WHERE run=? AND kind='tool' ORDER BY seq DESC LIMIT 12",
            (rid,)
        ).fetchall()
    operations = []
    for row in reversed(rows):
        data = _record(row["result"])
        info = {"operationId":row["id"], "tool":row["tool"], "state":row["state"]}
        if isinstance(data.get("target"), str):
            info["target"] = data["target"][:200]
        # Compare metadata only. Do not project file bytes, private rollback data
        # or the old version as authority for any future write.
        if (root and row["tool"] in {"project.create", "project.patch", "project.replace_file"}
                and data.get("verified") and isinstance(data.get("path"), str) and data.get("version")):
            current = read_freshness.file_dependency_version(Path(root), data["path"])
            info["fileState"] = "unchanged" if current == data["version"] else "changed_or_missing"
        operations.append(info)
    files = []
    for row in reads:
        item = _record(row["data"])
        if item.get("ok") and item.get("tool") in ("project.read","project.read_range","project.search"):
            path = str(item.get("target") or "")[:200]
            if path and path not in files:
                files.append(path)
    return {"runId":rid, "status":previous["state"], "recentOperations":operations,
            "recentReadPaths":files, "requiresReconciliation":bool(uncertain),
            "historicalOnly":True}


def revalidate_reads(root, results):
    """Retain public reads only while the disk proof still matches; no raw writes or cached secrets."""
    root = Path(root)
    checked = {}
    def stale(path, version):
        if not isinstance(path,str) or not path or not version:
            return True
        if path not in checked:
            checked[path] = read_freshness.file_dependency_version(root, path)
        return checked[path] != version
    def validate(item):
        if not isinstance(item,dict) or not item.get("ok") or "content" not in item:
            return item
        if not stale(item.get("path"),item.get("version") or item.get("revision")):
            return item
        return {**{k:item[k] for k in ("tool","path","ok") if k in item},
                "supersededByMutation":True,"stale":True,"compacted":True}
    out = []
    for item in results:
        name = item.get("tool") if isinstance(item,dict) else None
        if name in ("project.read","project.read_range"):
            item = validate(item)
        elif name=="project.read_many" and isinstance(item.get("items"),list):
            item = dict(item,items=[validate(sub) for sub in item["items"]])
        elif name=="project.search" and any(stale(p,v) for p,v in (item.get("fileVersions") or {}).items()):
            item = {"tool":name,"stale":True,"supersededByMutation":True}
        out.append(item)
    return out
