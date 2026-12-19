"""Unified backend operation registry for real manual cancellation across all APIs.

Any FastAPI request carrying `X-Dreamcraft-Op-Id: <id>` is tracked automatically.
When the user clicks Stop in the UI:
1. Frontend aborts the `fetch()` via `AbortController` AND fires `POST /api/ops/{id}/cancel`.
2. `OperationRegistry.cancel(id)` sets the cooperative `cancel_event`, terminates any
   registered child `subprocess.Popen`, and cancels the exact `asyncio.Task` so `finally:`
   cleanups (e.g. stopping Roblox Studio Playtest or removing isolation stages) run safely.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import contextvars
from dataclasses import dataclass, field
import os
import subprocess
import threading
import time
from typing import Any, AsyncIterator


class OperationCancelledError(BaseException):
    """Raised inside worker threads when the owning operation has been manually cancelled.

    Inherits from BaseException (like asyncio.CancelledError) so broad `except Exception:`
    handlers in routes or helpers never accidentally swallow a manual user stop.
    """


@dataclass
class _OpEntry:
    op_id: str
    label: str
    loop: asyncio.AbstractEventLoop
    task: asyncio.Task[Any] | None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    procs: set[subprocess.Popen[Any]] = field(default_factory=set)
    procs_lock: threading.Lock = field(default_factory=threading.Lock)
    started_at: float = field(default_factory=time.time)


_CURRENT_OP: contextvars.ContextVar[_OpEntry | None] = contextvars.ContextVar(
    "dreamcraft_current_op", default=None
)


def is_current_op_cancelled() -> bool:
    entry = _CURRENT_OP.get()
    return bool(entry and entry.cancel_event.is_set())


def raise_if_cancelled() -> None:
    if is_current_op_cancelled():
        raise OperationCancelledError("操作已手动停止")


def register_subprocess(proc: subprocess.Popen[Any]) -> None:
    entry = _CURRENT_OP.get()
    if entry is None:
        return
    with entry.procs_lock:
        entry.procs.add(proc)
    if entry.cancel_event.is_set():
        _kill_proc_quiet(proc)


def unregister_subprocess(proc: subprocess.Popen[Any]) -> None:
    entry = _CURRENT_OP.get()
    if entry is not None:
        with entry.procs_lock:
            entry.procs.discard(proc)


def terminate_process_tree(proc: Any, *, timeout: float = 3.0) -> bool:
    """Terminate a process and all its descendants (Windows taskkill /T /F; POSIX terminate->kill)."""
    if proc is None:
        return False
    try:
        poll_fn = getattr(proc, "poll", None)
        if callable(poll_fn) and poll_fn() is not None:
            return False
        if not callable(poll_fn) and getattr(proc, "returncode", None) is not None:
            return False
        pid = getattr(proc, "pid", None)
        if os.name == "nt" and pid:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=max(1.0, float(timeout)),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if callable(poll_fn) and poll_fn() is None:
                try:
                    proc.wait(timeout=0.5)
                except Exception:
                    pass
            return True
        proc.terminate()
        if callable(poll_fn):
            try:
                proc.wait(timeout=max(0.2, min(2.0, float(timeout))))
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
        return True
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        return False


def _kill_proc_quiet(proc: subprocess.Popen[Any]) -> None:
    def _do_kill() -> None:
        terminate_process_tree(proc, timeout=3.0)

    # Offload tree kill onto daemon thread so cancelling never stalls the asyncio event loop
    threading.Thread(target=_do_kill, name="GAS-KillProc", daemon=True).start()


class OperationRegistry:
    """Thread-safe registry of live cancellable backend operations."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ops: dict[str, _OpEntry] = {}

    @asynccontextmanager
    async def track(self, op_id: str, label: str = "") -> AsyncIterator[_OpEntry]:
        clean_id = (op_id or "").strip()[:120]
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        entry = _OpEntry(op_id=clean_id, label=label[:160], loop=loop, task=task)
        if clean_id:
            with self._lock:
                self._ops[clean_id] = entry
        token = _CURRENT_OP.set(entry)
        try:
            yield entry
        finally:
            _CURRENT_OP.reset(token)
            with entry.procs_lock:
                live_procs = list(entry.procs)
                entry.procs.clear()
            for p in live_procs:
                if p.poll() is None:
                    _kill_proc_quiet(p)
            if clean_id:
                with self._lock:
                    if self._ops.get(clean_id) is entry:
                        self._ops.pop(clean_id, None)

    def _cancel_entry(self, entry: _OpEntry) -> None:
        entry.cancel_event.set()
        with entry.procs_lock:
            live_procs = list(entry.procs)
        for p in live_procs:
            _kill_proc_quiet(p)
        t = entry.task
        if t is not None and not t.done():
            try:
                entry.loop.call_soon_threadsafe(t.cancel)
            except RuntimeError:
                pass

    def cancel(self, op_id: str) -> dict[str, Any]:
        clean_id = (op_id or "").strip()
        with self._lock:
            entry = self._ops.get(clean_id)
        if entry is None:
            return {"ok": True, "opId": clean_id, "cancelled": False, "found": False}
        self._cancel_entry(entry)
        return {"ok": True, "opId": clean_id, "cancelled": True, "found": True, "label": entry.label}

    def cancel_all(self) -> dict[str, Any]:
        with self._lock:
            entries = list(self._ops.values())
        ids: list[str] = []
        for entry in entries:
            self._cancel_entry(entry)
            ids.append(entry.op_id)
        return {"ok": True, "cancelledCount": len(ids), "cancelledIds": ids}

    def list_active(self) -> list[dict[str, Any]]:
        now = time.time()
        with self._lock:
            entries = list(self._ops.values())
        return [
            {
                "opId": e.op_id,
                "label": e.label,
                "elapsedSec": round(max(0.0, now - e.started_at), 2),
                "cancelling": e.cancel_event.is_set(),
            }
            for e in entries
        ]


_OP_REGISTRY = OperationRegistry()


def get_op_registry() -> OperationRegistry:
    return _OP_REGISTRY
