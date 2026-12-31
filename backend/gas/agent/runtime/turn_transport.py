"""One isolated planner per active run. Never resume an external CLI conversation."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
from typing import TYPE_CHECKING

from .contracts import Decision
from .turn_directory import TurnDirectory

if TYPE_CHECKING:
    from ...engines.workspace_exec.runner import WindowsProcessJob


_PIPE_EOF_TIMEOUT_SEC = 1.0


def _close_job(job: WindowsProcessJob | None) -> bool:
    # A launcher may have exited while its descendants still own the pipes.
    if job is not None:
        with suppress(OSError, RuntimeError):
            return job.close()
    return False


async def _discard_output(stream: asyncio.StreamReader) -> None:
    while await stream.read(65536):
        pass


def terminate_process_tree(proc):
    """Stop a CLI spawned in its own POSIX session, or its Windows process tree."""
    if proc is None or proc.returncode is not None:
        return
    pid = getattr(proc, "pid", None)
    if isinstance(pid, int) and pid > 0:
        if pid == os.getpid():
            return
        try:
            if os.name == "nt":
                system_root = Path(os.environ.get("SystemRoot", ""))
                if system_root.is_absolute():
                    result = subprocess.run(
                        [str(system_root / "System32" / "taskkill.exe"), "/F", "/T", "/PID", str(pid)],
                        shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        timeout=2, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    if result.returncode == 0:
                        return
            else:
                os.killpg(pid, signal.SIGKILL)
                return
        except (OSError, subprocess.SubprocessError):
            pass
    # taskkill can fail with a nonzero status even when the parent is still live.
    if proc.returncode is None:
        with suppress(OSError, RuntimeError):
            proc.kill()


def _stat(path):
    try:
        st = Path(path).stat()
        return st.st_ino, st.st_size, st.st_mtime_ns
    except OSError:
        return None


def _agy_token_identity(path: Path):
    """Return a non-secret, access-token-refresh-stable account fingerprint for AGY OAuth."""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return _stat(path)
    if not isinstance(data, dict):
        return _stat(path)
    # Access token refreshes rewrite `token` and `writer_id` (changing mtime/size)
    # without changing the signed-in account. Hash only non-secret identity fields
    # plus token presence; fail closed to _stat() if no identity fields exist.
    identity = {
        k: data.get(k)
        for k in ("auth_method", "id_token_email", "email", "account", "sub")
        if data.get(k) is not None
    }
    if not any(identity.get(k) for k in ("id_token_email", "email", "account", "sub")):
        return _stat(path)
    token_obj = data.get("token")
    identity["has_token"] = bool(token_obj) if isinstance(token_obj, (str, dict)) else False
    if isinstance(token_obj, dict) and token_obj.get("token_type"):
        identity["token_type"] = str(token_obj["token_type"])
    return ("agy_account", hashlib.sha256(_json(identity).encode("utf-8")).hexdigest())


def _credentials():
    # No secret material in the session key. Recheck after a local sign-in/out.
    home = Path.home()
    auth = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    agy = home / ".gemini" / "antigravity-cli"
    return (
        _stat(auth / "auth.json"),
        _stat(auth / "config.toml"),
        _agy_token_identity(agy / "antigravity-oauth-token"),
        _stat(agy / "settings.json"),
    )


_DEFAULT_CREDENTIALS = _credentials


def _credentials_for(provider: str = ""):
    """Provider-scoped credential stamp; respects monkeypatches on `_credentials`."""
    if _credentials is not _DEFAULT_CREDENTIALS:
        return _credentials()
    home = Path.home()
    if provider == "cli_agy":
        agy = home / ".gemini" / "antigravity-cli"
        return (
            "cli_agy",
            _agy_token_identity(agy / "antigravity-oauth-token"),
            _stat(agy / "settings.json"),
        )
    if provider == "cli_codex":
        auth = Path(os.environ.get("CODEX_HOME") or home / ".codex")
        return (
            "cli_codex",
            _stat(auth / "auth.json"),
            _stat(auth / "config.toml"),
        )
    return _credentials()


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
        self.process_job: WindowsProcessJob | None = None
        self.stderr_task = None
        self.stderr_chunks = []
        self.previous = self.identity = self.pool_options = self.pool_key = None
        self.started = self.cross_turn = self.terminal = False
        self._pool_revoked = False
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
        for key in ("process", "process_job", "folder", "stderr_task", "stderr_chunks", "login", "previous",
                    "identity", "profile", "cid", "usage", "accumulated", "reuses"):
            setattr(self, key, getattr(parked, key))
        parked.process = parked.process_job = parked.folder = parked.stderr_task = None
        parked.stderr_chunks = []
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
            # Host compaction can replace many large historical rows by tiny
            # receipts. Send those replacements only, never echo the live tail.
            large_rewrite = changes and len(changes) > 4 and not all(
                isinstance(c["entry"], dict) and c["entry"].get("compacted") for c in changes)
            if len(cur) < n or large_rewrite or (changes and len(_json(changes)) >= .4 * len(_json(cur))):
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
        provider_name = getattr(binding, "provider", None) or (binding if isinstance(binding, str) else "")
        credentials = _credentials_for(provider_name)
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
            prev_pool_key = self.pool_key
            await self.close()
            if (prev_pool_key is not None and self.pool_options and not self._pool_revoked
                    and reset in ("context_limit", "process_exit", "catalog_changed")):
                fresh_key = planner_pool.key_for(self.scope, self.pool_options, binding, credentials, system, obj)
                planner_pool.refresh_active_key(self, fresh_key)
        self.previous, self.sent_results = obj, serialized
        self.identity = identity
        self.accumulated = len(system) + len(prompt) + 1
        return system, prompt, True

    async def check_login(self, exe, check):
        stamp = exe, _stat(exe), _credentials_for("cli_codex")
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

    def _detach(self):
        resources = self.process, self.process_job, self.folder, self.stderr_task
        self.process = self.process_job = self.folder = self.previous = self.identity = None
        self.stderr_task = None
        self.stderr_chunks = []
        self.pool_key = None
        self.cross_turn = self.terminal = False
        self.last_decision = self.profile = self.cid = ""
        self.last_wire = None
        self.sent_results.clear()
        self.reuses = self.accumulated = 0
        self.usage = {}
        return resources

    def close_stale(self):
        """The owning loop is closed. Do not touch its pipes, tasks or waiters."""
        proc, job, folder, _ = self._detach()
        try:
            if not _close_job(job):
                terminate_process_tree(proc)
        finally:
            if folder is not None:
                folder.cleanup()

    async def close(self):
        # An unpooled planner can also outlive its caller's event loop.
        if self.stderr_task is not None:
            owner = self.stderr_task.get_loop()
            if owner is not asyncio.get_running_loop():
                if owner.is_closed():
                    self.close_stale()
                return
        proc, job, folder, reader = self._detach()
        readers = [reader] if reader is not None else []
        try:
            if not _close_job(job) and proc is not None and proc.returncode is None:
                # Keep the parent alive until taskkill can enumerate descendants.
                await asyncio.to_thread(terminate_process_tree, proc)
            if proc is not None:
                if proc.stdin is not None:
                    with suppress(OSError):
                        proc.stdin.close()
                with suppress(asyncio.TimeoutError, ProcessLookupError):
                    await asyncio.wait_for(proc.wait(), 1.5)
                # Python 3.13 can complete wait() before either pipe disconnects.
                # Resume a paused stdout pipe, but keep the existing stderr consumer.
                stdout = getattr(proc, "stdout", None)
                if stdout is not None:
                    readers.append(asyncio.create_task(_discard_output(stdout)))
                if reader is None and getattr(proc, "stderr", None) is not None:
                    readers.append(asyncio.create_task(_discard_output(proc.stderr)))
            if readers:
                await asyncio.wait(readers, timeout=_PIPE_EOF_TIMEOUT_SEC)
        finally:
            try:
                for task in readers:
                    if not task.done():
                        task.cancel()
                if readers:
                    await asyncio.gather(*readers, return_exceptions=True)
            finally:
                # As in workspace_exec, release any inherited handles still open at timeout.
                transport = getattr(proc, "_transport", None)
                if transport is not None:
                    with suppress(OSError, RuntimeError, ValueError):
                        transport.close()
                if folder is not None:
                    folder.cleanup()
