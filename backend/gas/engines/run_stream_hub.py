"""Session-scoped run event hub with bounded replay buffer, reconnect snapshots, and slow-consumer isolation."""

from __future__ import annotations

import asyncio
import copy
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Callable

DEFAULT_MAX_EVENTS = 600
DEFAULT_HEAD_EVENTS = 20
DEFAULT_MAX_SESSIONS = 64
DEFAULT_TERMINAL_TTL_SEC = 120.0
DEFAULT_SUBSCRIBER_QUEUE_SIZE = 256

TERMINAL_EVENT_TYPES: frozenset[str] = frozenset(
    {"done", "error", "cancelled", "partial", "unknown"}
)


def _clone_event(event: dict[str, Any]) -> dict[str, Any]:
    """Return an isolated copy of an event payload so external mutation cannot corrupt buffers."""
    try:
        return copy.deepcopy(event)
    except Exception:
        return dict(event)


def _enqueue_terminal(queue: asyncio.Queue[dict[str, Any]], item: dict[str, Any]) -> None:
    """Guarantee non-blocking delivery of a terminal event, evicting the oldest non-terminal item if full."""
    if not queue.full():
        queue.put_nowait(item)
        return
    drained: list[dict[str, Any]] = []
    while True:
        try:
            drained.append(queue.get_nowait())
        except asyncio.QueueEmpty:
            break
    if drained:
        drop_idx = next(
            (i for i, existing in enumerate(drained) if str(existing.get("type") or "") not in TERMINAL_EVENT_TYPES),
            0,
        )
        drained.pop(drop_idx)
    for existing in drained:
        queue.put_nowait(existing)
    queue.put_nowait(item)


@dataclass
class _SessionStream:
    session_id: str
    tail_maxlen: int
    request_id: str = ""
    project_id: str = ""
    running: bool = False
    finished: bool = False
    terminal: bool = False
    last_seq: int = 0
    head_events: list[dict[str, Any]] = field(default_factory=list)
    tail_events: deque[dict[str, Any]] = field(init=False)
    task: asyncio.Task[Any] | None = None
    subscribers: set[asyncio.Queue[dict[str, Any]]] = field(default_factory=set)
    finished_at: float | None = None
    updated_at: float = 0.0

    def __post_init__(self) -> None:
        self.tail_events = deque(maxlen=self.tail_maxlen)

    def clear_buffer(self) -> None:
        self.head_events.clear()
        self.tail_events.clear()

    def iter_events(self, *, after_seq: int = 0) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for ev in self.head_events:
            if int(ev.get("streamSeq") or 0) > after_seq:
                out.append(_clone_event(ev))
        for ev in self.tail_events:
            if int(ev.get("streamSeq") or 0) > after_seq:
                out.append(_clone_event(ev))
        return out


class RunStreamHub:
    """In-memory per-session event hub supporting WebSocket reconnect replay and task cancellation."""

    def __init__(
        self,
        *,
        max_events: int = DEFAULT_MAX_EVENTS,
        head_events: int = DEFAULT_HEAD_EVENTS,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        terminal_ttl_sec: float = DEFAULT_TERMINAL_TTL_SEC,
        subscriber_queue_size: int = DEFAULT_SUBSCRIBER_QUEUE_SIZE,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._max_events = max(1, int(max_events))
        self._head_events = max(0, min(int(head_events), self._max_events - 1))
        self._tail_events = self._max_events - self._head_events
        self._max_sessions = max(1, int(max_sessions))
        self._terminal_ttl_sec = max(0.0, float(terminal_ttl_sec))
        self._subscriber_queue_size = max(1, int(subscriber_queue_size))
        self._clock = clock or time.monotonic
        self._sessions: OrderedDict[str, _SessionStream] = OrderedDict()

    def _now(self) -> float:
        return float(self._clock())

    def _prune_sessions(self, *, now: float | None = None) -> None:
        cur_now = self._now() if now is None else now
        expired: list[str] = []
        for sid, state in self._sessions.items():
            if (
                state.finished
                and not state.running
                and not state.subscribers
                and state.finished_at is not None
                and (cur_now - state.finished_at) >= self._terminal_ttl_sec
            ):
                expired.append(sid)
        for sid in expired:
            self._sessions.pop(sid, None)

        if len(self._sessions) <= self._max_sessions:
            return

        # LRU eviction: drop oldest inactive sessions first.
        evict_candidates = [
            sid
            for sid, state in self._sessions.items()
            if not state.running and not state.subscribers
        ]
        for sid in evict_candidates:
            if len(self._sessions) <= self._max_sessions:
                break
            self._sessions.pop(sid, None)

        if len(self._sessions) <= self._max_sessions:
            return

        # Fallback only if inactive slots are exhausted: evict oldest finished session.
        fallback_candidates = [
            sid for sid, state in self._sessions.items() if not state.running
        ]
        for sid in fallback_candidates:
            if len(self._sessions) <= self._max_sessions:
                break
            self._sessions.pop(sid, None)

    def _get_or_create(self, session_id: str, *, now: float | None = None) -> _SessionStream:
        cur_now = self._now() if now is None else now
        state = self._sessions.get(session_id)
        if state is None:
            state = _SessionStream(
                session_id=session_id,
                tail_maxlen=self._tail_events,
                updated_at=cur_now,
            )
            self._sessions[session_id] = state
            self._sessions.move_to_end(session_id)
            self._prune_sessions(now=cur_now)
        else:
            state.updated_at = cur_now
            self._sessions.move_to_end(session_id)
        return state

    def _append_event(self, state: _SessionStream, event: dict[str, Any]) -> None:
        if self._head_events > 0 and len(state.head_events) < self._head_events:
            state.head_events.append(event)
        else:
            state.tail_events.append(event)

    def _build_snapshot(
        self,
        session_id: str,
        state: _SessionStream | None,
        *,
        after_seq: int = 0,
    ) -> dict[str, Any]:
        cutoff = max(0, int(after_seq or 0))
        if state is None:
            return {
                "ok": True,
                "sessionId": session_id,
                "running": False,
                "requestId": "",
                "projectId": "",
                "lastSeq": 0,
                "terminal": False,
                "events": [],
            }
        return {
            "ok": True,
            "sessionId": session_id,
            "running": bool(state.running),
            "requestId": state.request_id,
            "projectId": state.project_id,
            "lastSeq": int(state.last_seq),
            "terminal": bool(state.terminal),
            "events": state.iter_events(after_seq=cutoff),
        }

    def start_run(
        self,
        session_id: str,
        request_id: str,
        *,
        project_id: str = "",
        task: asyncio.Task[Any] | None = None,
    ) -> dict[str, Any]:
        """Initialize a new active run for `session_id`, preserving monotonically increasing `streamSeq`."""
        sid = str(session_id or "")
        rid = str(request_id or "")
        pid = str(project_id or "")
        now = self._now()
        self._prune_sessions(now=now)
        state = self._get_or_create(sid, now=now)
        state.request_id = rid
        state.project_id = pid
        state.running = True
        state.finished = False
        state.terminal = False
        state.finished_at = None
        state.task = task
        state.clear_buffer()
        state.updated_at = now
        self._sessions.move_to_end(sid)
        self._prune_sessions(now=now)
        return self._build_snapshot(sid, state, after_seq=0)

    def attach_task(
        self,
        session_id: str,
        request_id: str,
        task: asyncio.Task[Any],
    ) -> None:
        """Bind an asyncio task to the active run for `session_id`, ignoring stale request IDs."""
        sid = str(session_id or "")
        rid = str(request_id or "")
        now = self._now()
        state = self._get_or_create(sid, now=now)
        if state.request_id and rid and state.request_id != rid:
            return
        if not state.request_id and rid:
            state.request_id = rid
        state.task = task
        if not state.finished and not task.done():
            state.running = True
        state.updated_at = now

    def publish(
        self,
        session_id: str,
        event: dict[str, Any],
        *,
        request_id: str = "",
    ) -> dict[str, Any]:
        """Assign monotonic `streamSeq`, buffer with bounded head+tail retention, and fan out to subscribers."""
        sid = str(session_id or "")
        rid = str(request_id or "")
        ev_type = str(event.get("type") or "")

        # Never buffer, block, or delay bidirectional model_frame ACK traffic.
        if ev_type == "model_frame":
            return _clone_event(event)

        now = self._now()
        state = self._get_or_create(sid, now=now)
        if state.request_id and rid and state.request_id != rid:
            return _clone_event(event)
        if not state.request_id and rid:
            state.request_id = rid

        state.last_seq += 1
        seq = state.last_seq
        payload = _clone_event(event)
        payload["streamSeq"] = seq

        self._append_event(state, payload)
        state.updated_at = now

        is_terminal = ev_type in TERMINAL_EVENT_TYPES
        if is_terminal:
            state.terminal = True
            state.finished = True
            state.running = False
            state.finished_at = now

        # Fan out isolated copies to all active subscribers of this session only.
        for queue in tuple(state.subscribers):
            item = _clone_event(payload)
            if is_terminal:
                _enqueue_terminal(queue, item)
            else:
                try:
                    queue.put_nowait(item)
                except asyncio.QueueFull:
                    # Slow consumer drops non-terminal intermediate event without blocking main task.
                    pass

        self._prune_sessions(now=now)
        return _clone_event(payload)

    def subscribe(
        self,
        session_id: str,
        *,
        after_seq: int = 0,
    ) -> tuple[dict[str, Any], asyncio.Queue[dict[str, Any]], Callable[[], None]]:
        """Atomically capture missed events after `after_seq` and register a live subscriber queue."""
        sid = str(session_id or "")
        now = self._now()
        self._prune_sessions(now=now)
        state = self._get_or_create(sid, now=now)
        snapshot = self._build_snapshot(sid, state, after_seq=after_seq)
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._subscriber_queue_size)
        state.subscribers.add(queue)
        closed = False

        def _unsubscribe() -> None:
            nonlocal closed
            if closed:
                return
            closed = True
            cur = self._sessions.get(sid)
            if cur is not None:
                cur.subscribers.discard(queue)
                if (
                    not cur.subscribers
                    and not cur.running
                    and not cur.finished
                    and cur.last_seq == 0
                    and not cur.request_id
                ):
                    self._sessions.pop(sid, None)
            else:
                state.subscribers.discard(queue)

        return snapshot, queue, _unsubscribe

    def get_snapshot(
        self,
        session_id: str,
        *,
        after_seq: int = 0,
    ) -> dict[str, Any]:
        """Return the current session snapshot and replayable events strictly after `after_seq`."""
        sid = str(session_id or "")
        now = self._now()
        self._prune_sessions(now=now)
        state = self._sessions.get(sid)
        if state is not None:
            state.updated_at = now
            self._sessions.move_to_end(sid)
        return self._build_snapshot(sid, state, after_seq=after_seq)

    def cancel_run(self, session_id: str, request_id: str = "") -> bool:
        """Cancel the active background task for `session_id` if present and still running."""
        sid = str(session_id or "")
        state = self._sessions.get(sid)
        if state is None or state.task is None or state.task.done():
            return False
        if request_id and state.request_id != request_id:
            return False
        state.task.cancel()
        return True

    def finish_run(self, session_id: str, request_id: str = "") -> None:
        """Mark the run finished while retaining its terminal snapshot for at least `terminal_ttl_sec`."""
        sid = str(session_id or "")
        rid = str(request_id or "")
        now = self._now()
        state = self._sessions.get(sid)
        if state is None:
            return
        if state.request_id and rid and state.request_id != rid:
            return
        state.running = False
        state.finished = True
        if state.finished_at is None:
            state.finished_at = now
        state.updated_at = now
        self._sessions.move_to_end(sid)
        self._prune_sessions(now=now)


__all__ = [
    "DEFAULT_HEAD_EVENTS",
    "DEFAULT_MAX_EVENTS",
    "DEFAULT_MAX_SESSIONS",
    "DEFAULT_SUBSCRIBER_QUEUE_SIZE",
    "DEFAULT_TERMINAL_TTL_SEC",
    "RunStreamHub",
    "TERMINAL_EVENT_TYPES",
]
