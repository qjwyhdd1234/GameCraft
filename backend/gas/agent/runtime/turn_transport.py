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


def readonly(text, available):
    from .tools import READS
    try:
        d = Decision.parse(text)
        names = [c["tool"] for c in d.calls] if d.calls else [d.tool]
        return d.kind == "observe" and all(n in READS and n in available for n in names)
    except (ValueError, TypeError, KeyError, RecursionError):
        return False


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
            if (self.process.returncode is None and self.identity == identity and old
                    and self.accumulated < 2 * (len(system) + len(prompt))
                    and all((k in old) == (k in obj) and old.get(k) == obj.get(k) for k in (
                        "tools", "engineKind", "user", "role", "readOnly", "mode", "steering",
                        "userCorrections", "selections", "highlightVersion", "studio", "studioMode"))):
                # Replace the entire dynamic state, including missing fields. Never
                # carry results, ledger, budget or corrections across frames.
                shared = {k for k in ("tools", "user", "history", "preferences", "memoryFragment")
                          if k in obj and obj[k] == old.get(k) and k in old}
                delta = {k: v for k, v in obj.items() if k not in shared}
                lead = ("继续同一任务，仍只输出一个 JSON。沿用上次的 " + ",".join(sorted(shared))
                        + "。其余字段全部由下方当前快照替换，以最新工具结果为准。")
                encoded = json.dumps(delta, separators=(",", ":"), ensure_ascii=False)
                self.stats['reusedChars'] += max(0, len(system) + len(prompt) - len(lead) - len(encoded))
                self.previous = obj
                self.accumulated += len(lead) + len(encoded)
                return lead, encoded, True
            await self.close()
        self.previous = obj
        self.identity = identity
        self.accumulated = len(system) + len(prompt)
        return system, prompt, True

    def request_usage(self, total, steps):
        """AGY result carries session totals. Cross-check against this input's step events."""
        prev, self.usage = self.usage, dict(total)
        if not prev:
            return total
        # Missing event boundaries cannot safely be attributed to this request.
        if not steps:
            return {}
        numeric = {k for k, v in total.items() if type(v) is int}
        latest = {k: sum(row.get(k, 0) for row in steps if type(row.get(k, 0)) is int) for k in numeric}
        if not {"input_tokens", "output_tokens"} <= numeric:
            return {}
        if all(latest[k] == total[k] for k in numeric):
            return total
        if all(type(prev.get(k, 0)) is int and prev.get(k, 0) + latest[k] == total[k] for k in numeric):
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
