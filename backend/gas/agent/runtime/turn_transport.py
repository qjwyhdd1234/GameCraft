"""One isolated planner per active run. Never resume an external CLI conversation."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from .contracts import Decision
from .turn_directory import TurnDirectory


def _stat(path):
    try:
        st = Path(path).stat()
        return st.st_ino, st.st_size, st.st_mtime_ns
    except OSError:
        return None


def _credentials():
    # No secret material in the session key. Recheck after a local sign-in/out.
    home = Path.home()
    auth = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    agy = home / ".gemini" / "antigravity-cli"
    return tuple(_stat(p) for p in (auth / "auth.json", auth / "config.toml",
                                    agy / "antigravity-oauth-token", agy / "settings.json"))


def planner_decision(text, available):
    from .tools import READS
    try:
        d = Decision.parse(text)
        names = [c["tool"] for c in d.calls] if d.calls else [d.tool]
        if d.kind == "observe":
            return "readonly" if all(n in READS and n in available for n in names) else "unavailable_read"
        return d.kind if d.kind in ("finish", "clarify", "propose", "call") else "other_decision"
    except (ValueError, TypeError, KeyError, RecursionError):
        return "invalid_decision"


def readonly(text, available):
    return planner_decision(text, available) == "readonly"


class TurnTransport:
    def __init__(self, project_id, session_id):
        self.scope = (project_id, session_id)
        self.process = self.folder = self.login = None
        self.previous = self.identity = None
        self.profile = self.cid = ""
        self.usage = {}
        self.accumulated = 0
        self.stats = dict(sentChars=0, reusedChars=0, processReuses=0, httpClientReuses=0, loginReuses=0)

    async def check_login(self, exe, check):
        stamp = exe, _stat(exe), _credentials()
        if self.login != stamp:
            await asyncio.to_thread(check, exe)
            self.login = stamp
        else:
            self.stats["loginReuses"] += 1

    async def prepare(self, system, prompt, binding):
        """Use a delta only on this live process, never on a retry or a new run."""
        identity = (system, binding, _credentials())
        try:
            obj = json.loads(prompt)
        except (ValueError, TypeError, RecursionError):
            obj = None
        if not isinstance(obj, dict) or not isinstance(obj.get("tools"), dict):
            await self.close()
            return system, prompt, False
        if self.process is not None:
            old = self.previous
            # Count only fixed reason codes. No payloads, paths or login data.
            if self.process.returncode is not None or not old:
                reset = "process_exit"
            elif self.identity != identity:
                reset = "binding_or_credentials"
            elif self.accumulated >= 2 * (len(system) + len(prompt)):
                reset = "context_limit"
            else:
                reset = next((k for k in (
                    "tools", "toolDomains", "project", "engineKind", "user", "role", "readOnly", "mode", "steering",
                    "userCorrections", "pendingUserCorrection", "previewOnly", "origin",
                    "focused", "editor", "localHighlight", "selections", "highlightVersion",
                    "studio", "studioMode",
                ) if (k in old) != (k in obj) or old.get(k) != obj.get(k)), None)
            if not reset:
                # Replace the entire dynamic state, including missing fields. Never
                # carry results, ledger, budget or corrections across frames.
                shared = {k for k in ("tools", "toolDomains", "project", "loadedDomains", "loadedTools", "loadedToolSchemas",
                                      "priorAssetVersions", "priorVerifiedWrites", "progressSummary",
                                      "user", "history", "preferences", "memoryFragment",
                                      "memory", "capabilityAdvice", "capabilitySelection",
                                      "capabilitySelectionPrompt", "resumeContext")
                          if k in obj and obj[k] == old.get(k) and k in old}
                task = obj.get("task")
                if (isinstance(task, dict) and task.get("id") and type(task.get("version")) is int
                        and json.dumps(task, ensure_ascii=False) == json.dumps(old.get("task"), ensure_ascii=False)):
                    # Never infer equality solely from a version. Same-turn projections can change.
                    shared.add("task")
                delta = {k: v for k, v in obj.items() if k not in shared}
                lead = ("继续同一任务，仍只输出一个 JSON。沿用上次的 " + ",".join(sorted(shared))
                        + "。其余字段全部由下方当前快照替换，以最新工具结果为准。")
                encoded = json.dumps(delta, separators=(",", ":"), ensure_ascii=False)
                self.stats['reusedChars'] += max(0, len(system) + len(prompt) - len(lead) - len(encoded))
                self.previous = obj
                self.accumulated += len(lead) + len(encoded)
                return lead, encoded, True
            resets = self.stats.setdefault("plannerResets", {})
            resets[reset] = resets.get(reset, 0) + 1
            await self.close()
        self.previous = obj
        self.identity = identity
        self.accumulated = len(system) + len(prompt)
        return system, prompt, True

    def request_usage(self, total, steps):
        """AGY result carries session totals. Cross-check against this input's step events."""
        prev, self.usage = self.usage, dict(total)
        if not prev and not self.cid:
            return total
        # Only count counters independently present in every step. A missing
        # cache field is not a zero, even when the terminal reports a zero.
        rows = list(steps)
        if not rows:
            return {}
        latest = {
            k: sum(row[k] for row in rows)
            for k, v in total.items()
            if k.endswith("_tokens") and type(v) is int and v >= 0
            and all(type(row.get(k)) is int and row[k] >= 0 for row in rows)
        }
        if not {"input_tokens", "output_tokens"} <= latest.keys():
            return {}
        if all(value == total[k] for k, value in latest.items()):
            return latest
        if prev and all(type(prev.get(k)) is int and prev[k] + value == total[k]
                        for k, value in latest.items()):
            return latest
        return {}

    def workspace(self):
        if self.folder is None:
            self.folder = TurnDirectory(prefix="gc-model-")
        return Path(self.folder.name)

    async def close(self):
        proc, folder = self.process, self.folder
        self.process = self.folder = self.previous = self.identity = None
        self.profile = self.cid = ""
        self.usage = {}
        try:
            if proc is not None and proc.returncode is None:
                proc.stdin.close()
                try:
                    await asyncio.wait_for(proc.wait(), 1.5)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    if proc.returncode is None:
                        try:
                            proc.kill()
                        except ProcessLookupError:
                            pass
                    await proc.wait()
                    if asyncio.current_task().cancelling():
                        raise
        finally:
            if folder is not None:
                folder.cleanup()
