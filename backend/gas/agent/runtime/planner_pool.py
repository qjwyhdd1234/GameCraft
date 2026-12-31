"""In-process leases for isolated AGY planners. Never resume an external CLI."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import os
import threading
import time

from .contracts import digest

MAX_WARM_PLANNERS = 2
WARM_IDLE_TTL_SEC = 300


def enabled():
    return os.getenv("GAMECRAFT_WARM_CLI_POOL", "1") != "0"


@dataclass(frozen=True)
class WarmPlannerKey:
    project_id: str
    session_id: str
    project_binding: str
    provider: str
    model: str
    effort: str
    mode: str
    read_only: bool
    preview_only: bool
    credentials: tuple
    system_hash: str
    tools_hash: str
    compaction_epoch: str
    undo_epoch: str
    boundary: str
    owner: str


def key_for(scope, options, binding, credentials, system, obj):
    return WarmPlannerKey(
        *scope, options["project_binding"], binding.provider, binding.model, binding.effort,
        options["mode"], options["read_only"], options["preview_only"], credentials,
        hashlib.sha256(system.encode()).hexdigest(), digest(obj["tools"]),
        options["compaction_epoch"], options["undo_epoch"],
        digest([options["boundary"], {k: obj.get(k) for k in (
            "mode", "readOnly", "previewOnly", "role", "origin", "project", "engineKind",
            "toolDomains", "preferences", "memory", "memoryFragment", "approvalContext",
        )}]), options["owner"],
    )


@dataclass
class Idle:
    key: WarmPlannerKey
    transport: object
    expires: float
    timer: asyncio.TimerHandle
    history: str


# Loops can run on different threads. Detach leases under the lock, then do
# process cleanup and any asynchronous work outside it.
_lock = threading.Lock()
_idle = OrderedDict()
_active = {}


def _pop(slot):
    entry = _idle.pop(slot)
    if not slot[0].is_closed():
        entry.timer.cancel()
    return entry.transport


def _reap_closed_loops():
    with _lock:
        stale = [_pop(slot) for slot in list(_idle) if slot[0].is_closed()]
        stale.extend(_active.pop(slot) for slot in list(_active) if slot[0].is_closed())
    for transport in stale:
        transport.close_stale()
    return stale


async def _close_all(items):
    if len(items) == 1:
        await items[0].close()
    elif items:
        await asyncio.gather(*(t.close() for t in items))


def _schedule(slot, transport, delay):
    return slot[0].call_later(min(2, delay), lambda: asyncio.create_task(_check_idle(slot, transport)))


def _still_valid(transport):
    from .turn_transport import _credentials_for
    try:
        valid = transport.pool_options.get("valid")
        return (enabled() and transport.process.returncode is None
                and transport.pool_key.credentials == _credentials_for(transport.pool_key.provider)
                and (not valid or valid()))
    except Exception:
        return False


async def _check_idle(slot, transport):
    # No global app polling. Check only parked leases and never act on one
    # that has since been checked out by another turn.
    if slot[0] is not asyncio.get_running_loop():
        return
    with _lock:
        entry = _idle.get(slot)
        if not entry or entry.transport is not transport:
            return
    keep = time.monotonic() < entry.expires and await asyncio.to_thread(_still_valid, transport)
    with _lock:
        if _idle.get(slot) is not entry:
            return
        remaining = entry.expires - time.monotonic()
        if keep and remaining > 0:
            entry.timer = _schedule(slot, transport, remaining)
            return
        retired = _pop(slot)
    await retired.close()


async def acquire(current, key):
    loop = asyncio.get_running_loop()
    slot = (loop, *current.scope)
    _reap_closed_loops()
    old = None
    discard = []
    with _lock:
        now, pooling = time.monotonic(), enabled()
        # Only field names are diagnostic. Never record keys, digests or credentials.
        miss = "disabled" if not pooling else "no_idle"
        for other, item in list(_idle.items()):
            if other[0] is not loop:
                continue
            if (not pooling or item.expires <= now
                    or item.key.credentials != key.credentials
                    or (key.owner and key.owner == item.key.owner)
                    or item.key.project_id == key.project_id or item.key.session_id == key.session_id):
                candidate = _pop(other)
                if (pooling and item.key == key and item.expires > now
                        and item.history == current.pool_options["history"]
                        and candidate.process is not None and candidate.process.returncode is None):
                    old = item
                else:
                    if other == slot and pooling:
                        miss = ("expired" if item.expires <= now else
                                next((field for field in WarmPlannerKey.__dataclass_fields__
                                      if getattr(item.key, field) != getattr(key, field)),
                                     "history" if item.history != current.pool_options["history"] else "process_exit"))
                    discard.append(candidate)
        if slot in _active:
            # Concurrent turns have divergent histories. Neither may publish a snapshot.
            miss = "concurrent"
            _active[slot].pool_key = None
            _active[slot]._pool_revoked = True
            current._pool_revoked = True
            if old:
                discard.append(old.transport)
                old = None
        elif pooling:
            _active[slot] = current
            current.pool_key = key
            current._pool_revoked = False
    try:
        await _close_all(discard)
        if (old and await asyncio.to_thread(_still_valid, old.transport)
                and current.pool_key == key and time.monotonic() < old.expires):
            current.take_over(old.transport)
        else:
            current.stats["warmPoolMissReason"] = "revalidation" if old else miss
    finally:
        if old and old.transport.process is not None:
            await old.transport.close()


async def release(current, success):
    loop = asyncio.get_running_loop()
    slot = (loop, *current.scope)
    if current in _reap_closed_loops():
        return
    discard = []
    with _lock:
        if _active.get(slot) is current:
            del _active[slot]
        elif (any(other is current for other in _active.values())
              or any(item.transport is current for item in _idle.values())):
            return  # Foreign or already parked lease.
        key = current.pool_key
        if (success and enabled() and key and current.terminal
                and current.process is not None and current.process.returncode is None):
            # Retain neither the last result bodies nor the last user instruction.
            current.forget_turn()
            timer = _schedule(slot, current, WARM_IDLE_TTL_SEC)
            _idle[slot] = Idle(key, current, time.monotonic() + WARM_IDLE_TTL_SEC,
                               timer, current.pool_options["history"])
            local = [s for s in _idle if s[0] is loop]
            for expired in local[:max(0, len(local) - MAX_WARM_PLANNERS)]:
                discard.append(_pop(expired))
        else:
            discard.append(current)
    await _close_all(discard)


def refresh_active_key(current, key):
    """Restore an active turn's pool key after a legitimate mid-turn respawn."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    slot = (loop, *current.scope)
    with _lock:
        if enabled() and not getattr(current, "_pool_revoked", False) and _active.get(slot) is current:
            current.pool_key = key
            return True
    return False


def _discard_matching(session_id=None, project_id=None, *, shutdown=False):
    loop = asyncio.get_running_loop()
    _reap_closed_loops()

    def matches(slot):
        return (slot[0] is loop and (session_id is None or slot[2] == session_id)
                and (project_id is None or slot[1] == project_id))

    with _lock:
        discard = [_pop(slot) for slot in list(_idle) if matches(slot)]
        for slot, active in list(_active.items()):
            if matches(slot):
                active.pool_key = None
                active._pool_revoked = True
                discard.append(active)
                if shutdown:
                    del _active[slot]
    return discard


async def invalidate(*, session_id=None, project_id=None):
    await _close_all(_discard_matching(session_id, project_id))


async def shutdown():
    await _close_all(_discard_matching(shutdown=True))
