"""In-process leases for isolated AGY planners. Never resume an external CLI."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import os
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


# Process objects belong to their event loop. All lease mutations happen before
# the first await, so another turn cannot check out the same stream.
_idle = OrderedDict()
_active = {}


def _pop(slot):
    entry = _idle.pop(slot)
    entry.timer.cancel()
    return entry.transport


async def _close_all(items):
    if items:
        await asyncio.gather(*(t.close() for t in items))


def _schedule(slot, transport, delay):
    return slot[0].call_later(min(2, delay), lambda: asyncio.create_task(_check_idle(slot, transport)))


def _still_valid(transport):
    from .turn_transport import _credentials
    try:
        valid = transport.pool_options.get("valid")
        return (enabled() and transport.process.returncode is None
                and transport.pool_key.credentials == _credentials() and (not valid or valid()))
    except Exception:
        return False


async def _check_idle(slot, transport):
    # No global app polling. Check only parked leases and never act on one
    # that has since been checked out by another turn.
    entry = _idle.get(slot)
    if not entry or entry.transport is not transport:
        return
    keep = time.monotonic() < entry.expires and await asyncio.to_thread(_still_valid, transport)
    if _idle.get(slot) is entry:
        remaining = entry.expires - time.monotonic()
        if keep and remaining > 0:
            entry.timer = _schedule(slot, transport, remaining)
        else:
            await _pop(slot).close()


async def acquire(current, key):
    loop = asyncio.get_running_loop()
    slot = (loop, *current.scope)
    old = None
    discard = []
    for other, item in list(_idle.items()):
        if other[0] is not loop:
            continue
        if (not enabled() or item.expires <= time.monotonic()
                or item.key.credentials != key.credentials
                or (key.owner and key.owner == item.key.owner)
                or item.key.project_id == key.project_id or item.key.session_id == key.session_id):
            candidate = _pop(other)
            if (enabled() and item.key == key and item.expires > time.monotonic()
                    and item.history == current.pool_options["history"]
                    and candidate.process is not None and candidate.process.returncode is None):
                old = item
            else:
                discard.append(candidate)
    if slot in _active:
        # Concurrent turns have divergent histories. Neither may publish a snapshot.
        _active[slot].pool_key = None
        if old:
            discard.append(old.transport)
            old = None
    elif enabled():
        _active[slot] = current
        current.pool_key = key
    try:
        await _close_all(discard)
        if (old and await asyncio.to_thread(_still_valid, old.transport)
                and current.pool_key == key and time.monotonic() < old.expires):
            current.take_over(old.transport)
    finally:
        if old and old.transport.process is not None:
            await old.transport.close()


async def release(current, success):
    loop = asyncio.get_running_loop()
    slot = (loop, *current.scope)
    if _active.get(slot) is current:
        del _active[slot]
    key = current.pool_key
    if not (success and enabled() and key and current.terminal
            and current.process is not None and current.process.returncode is None):
        await current.close()
        return
    # A parked process needs neither the last result bodies nor the last user instruction.
    current.forget_turn()
    timer = _schedule(slot, current, WARM_IDLE_TTL_SEC)
    _idle[slot] = Idle(key, current, time.monotonic() + WARM_IDLE_TTL_SEC,
                       timer, current.pool_options["history"])
    while len(_idle) > MAX_WARM_PLANNERS:
        await _pop(next(iter(_idle))).close()


async def invalidate(*, session_id=None, project_id=None):
    loop = asyncio.get_running_loop()

    def matches(slot):
        return (slot[0] is loop and (session_id is None or slot[2] == session_id)
                and (project_id is None or slot[1] == project_id))

    discard = [_pop(slot) for slot in list(_idle) if matches(slot)]
    for slot, active in list(_active.items()):
        if matches(slot):
            active.pool_key = None
            discard.append(active)
    await _close_all(discard)


async def shutdown():
    await invalidate()
    loop = asyncio.get_running_loop()
    for slot in list(_active):
        if slot[0] is loop:
            del _active[slot]
