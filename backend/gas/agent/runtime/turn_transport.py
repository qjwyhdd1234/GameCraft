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


def planner_decision_class(text, available, *, read_only=False):
    from .tools import READS
    try:
        d = Decision.parse(text)
        if d.kind == "observe":
            names = [c["tool"] for c in d.calls] if d.calls else [d.tool]
            return "readonly" if all(n in READS and n in available for n in names) else "unavailable_read"
        if d.kind == "call":
            if read_only:
                return "write_in_readonly"
            if d.tool not in available:
                return "unavailable_call"
            return "final_call" if d.final else "host_call"
        return d.kind if d.kind in ("finish", "clarify", "propose") else "other_decision"
    except (ValueError, TypeError, KeyError, RecursionError, AttributeError):
        return "invalid_decision"


def readonly(text, available):
    return planner_decision_class(text, available) == "readonly"


_TERMINAL = {"finish", "clarify", "propose", "final_call"}


def can_keep_planner_alive(text, available, *, read_only, allow_terminal_park=False):
    """Classify text only. Execution always belongs to the guarded host."""
    reason = planner_decision_class(text, available, read_only=read_only)
    keep = reason in ("readonly", "host_call") or (allow_terminal_park and reason in _TERMINAL)
    return keep, reason


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


_LOADED = ("loadedTools", "loadedToolSchemas", "loadedDomains")
_FIXED = ("tools", "toolDomains", "project", "engineKind", "role", "readOnly", "mode", "previewOnly",
          "origin", "preferences", "memory", "memoryFragment", "approvalContext")
_BOUNDARIES = ("user", "steering", "userCorrections", "pendingUserCorrection", "focused", "editor",
               "localHighlight", "selections", "highlightVersion", "studio", "studioMode")


def _incompatible(before, after):
    """Only strict extensions may inherit a declaration."""
    if isinstance(before, dict) and isinstance(after, dict):
        return any(k not in after or _json(v) != _json(after[k]) for k, v in before.items())
    if isinstance(before, list) and isinstance(after, list):
        return any(k not in after for k in before)
    return before != after


class TurnTransport:
    def __init__(self, project_id, session_id):
        self.scope = (project_id, session_id)
        self.process = self.folder = self.login = None
        self.previous = self.identity = self.pool_options = self.pool_key = None
        self.started = self.cross_turn = self.terminal = False
        self.last_decision = self.profile = self.cid = ""
        self.usage = {}
        self.sent_results = []
        self.last_wire = None
        self.accumulated = self.reuses = 0
        self.stats = dict(sentChars=0, reusedChars=0, processReuses=0, httpClientReuses=0, loginReuses=0,
                          warmPoolHit=False, crossTurnReused=False, reuseByDecision={})

    def record_outbound(self, wire: bytes):
        from .turn_context import prefix_ratio
        self.stats["outboundPrefixMatchRatio"] = prefix_ratio(self.last_wire, wire)
        self.last_wire = wire

    def forget_turn(self):
        self.last_wire = None
        self.sent_results.clear()
        self.previous = {k: v for k, v in self.previous.items() if k in _FIXED + _LOADED}

    def take_over(self, parked):
        for key in ("process", "folder", "login", "previous", "identity", "profile", "cid",
                    "usage", "accumulated", "reuses"):
            setattr(self, key, getattr(parked, key))
        parked.process = parked.folder = None
        self.cross_turn = True
        self.last_decision = "cross_turn"

    def _delta(self, obj, serialized):
        old = self.previous
        shared = []
        delta = {}
        cross = self.cross_turn
        lead = ("同一工程与会话的新一轮用户指令。旧轮临时结果、授权、选择和任务状态全部清空。"
                "仅沿用已核验历史和下列明确沿用的字段，旧轮版本须重新核实。" if cross else "继续同一任务。沿用未变字段。")
        lead += "只输出一个 JSON。以下同名字段整体替换，clearedFields 清空。"
        refresh_catalog = any(k in old and _incompatible(old[k], obj.get(k)) for k in _LOADED)
        for key, value in obj.items():
            if key in ("results", "budget"):
                continue
            if cross and key == "history":
                # The pool verified the settled history digest before checkout.
                continue
            if key in _LOADED and refresh_catalog:
                delta[key] = value
            elif key in old and _json(value) == _json(old[key]) and (key != "task" or value):
                shared.append(key)
            elif key in _LOADED and key in old:
                added = ({k: v for k, v in value.items() if k not in old[key]} if isinstance(value, dict)
                         else [x for x in value if x not in old[key]])
                delta["added" + key[0].upper() + key[1:]] = added
            else:
                delta[key] = value
        if shared:
            lead += "沿用 " + ",".join(shared) + "。"
        if any(k.startswith("addedLoaded") for k in delta):
            lead += "addedLoaded* 仅追加到对应 loaded*。"
        cleared = sorted(old.keys() - obj.keys())
        if cleared:
            delta["clearedFields"] = cleared
        cur = obj.get("results")
        if cross:
            delta["results"] = cur or []
        elif isinstance(cur, list):
            n = len(self.sent_results)
            changes = [dict(index=i, entry=cur[i]) for i, (a, b) in
                       enumerate(zip(self.sent_results, serialized)) if a != b]
            if len(cur) < n or (changes and (len(changes) > 4 or len(_json(changes)) >= .4 * len(_json(cur)))):
                delta["results"] = cur
            else:
                lead += f"前 {n} 条工具结果沿用上文，resultsDelta 为新增结果。"
                if changes:
                    lead += "先按 resultsUpdates 的零基 index 替换旧条目，过期内容不可用。"
                    delta["resultsUpdates"] = changes
                delta["resultsDelta"] = cur[n:]
        elif "results" in obj:
            delta["results"] = cur
        if "budget" in obj:
            delta["budget"] = obj["budget"]
        return lead, json.dumps(delta, ensure_ascii=False, separators=(",", ":"))

    async def prepare(self, system, prompt, binding, *, window_tokens=200_000):
        from . import planner_pool
        self.stats.setdefault("plannerStarts", 0)
        credentials = _credentials()
        identity = (system, binding, credentials)
        try:
            obj = json.loads(prompt)
        except (ValueError, TypeError, RecursionError):
            obj = None
        if not isinstance(obj, dict) or not isinstance(obj.get("tools"), dict):
            await self.close()
            return system, prompt, False
        if self.pool_options and not self.started:
            self.started = True
            key = planner_pool.key_for(self.scope, self.pool_options, binding, credentials, system, obj)
            await planner_pool.acquire(self, key)
        serialized = [_json(x) for x in obj["results"]] if isinstance(obj.get("results"), list) else []
        if self.process is not None:
            old = self.previous
            limit = min(600_000, int((window_tokens or 200_000) * 4 * .45))
            if self.process.returncode is not None or not old:
                reset = "process_exit"
            elif self.identity != identity:
                reset = "binding_or_credentials"
            elif self.accumulated >= limit or self.reuses >= 24:
                reset = "context_limit"
            elif self.terminal:
                reset = "terminal_retry"
            else:
                fields = _FIXED if self.cross_turn else _FIXED + _BOUNDARIES
                reset = next((k for k in fields if (k in old) != (k in obj)
                              or _json(old.get(k)) != _json(obj.get(k))), None)
                if self.cross_turn and any(k in old and _incompatible(old[k], obj.get(k)) for k in _LOADED):
                    reset = "catalog_changed"
            if not reset:
                lead, encoded = self._delta(obj, serialized)
                self.stats["reusedChars"] += max(0, len(system) + len(prompt) - len(lead) - len(encoded))
                self.stats["warmPoolHit"] |= self.cross_turn
                self.previous, self.sent_results = obj, serialized
                self.accumulated += len(lead) + len(encoded) + 1
                self.reuses += 1
                self.cross_turn = False
                return lead, encoded, True
            resets = self.stats.setdefault("plannerResets", {})
            resets[reset] = resets.get(reset, 0) + 1
            await self.close()
        self.previous, self.sent_results = obj, serialized
        self.identity = identity
        self.accumulated = len(system) + len(prompt) + 1
        return system, prompt, True

    async def check_login(self, exe, check):
        stamp = exe, _stat(exe), _credentials()
        if self.login != stamp:
            await asyncio.to_thread(check, exe)
            self.login = stamp
        else:
            self.stats["loginReuses"] += 1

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
        self.pool_key = None
        self.cross_turn = self.terminal = False
        self.last_decision = self.profile = self.cid = ""
        self.last_wire = None
        self.sent_results.clear()
        self.reuses = self.accumulated = 0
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
