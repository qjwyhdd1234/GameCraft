"""Persistent provider-agnostic model session reuse manager (Batch R4).

Strict isolation rules:
- Cache key covers `(project_id, gamecraft_session_id, provider_id, model_id,
  protocol, effort, engine_kind, account_scope)`.
- Also verifies `binding_fingerprint` (which includes `capability_revision` and
  `tool_mode`) and `scope_epoch` on every reuse.
- Any change to project, session, model, provider, account scope, protocol,
  effort, engine kind, capability revision, or scope epoch invalidates the old
  handle and forces a fresh session.
- Legacy DB rows missing `binding_fingerprint` are NEVER resumed.
- Auth failures mark `session_status='auth_invalidated'` separately from normal
  session invalidation so auth errors do not corrupt recovery metadata.
"""

from __future__ import annotations

from datetime import datetime, timezone
import threading
import time
from typing import Any

from .provider_adapter import ModelSessionHandle, ProviderAdapter
from .provider_contracts import ModelBinding


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


CacheKey = tuple[str, str, str, str, str, str, str, str]


class ModelSessionManager:
    """Thread-safe in-memory + DB-backed handle cache for multi-turn provider sessions."""

    def __init__(
        self,
        db: Any = None,
        *,
        ttl_sec: float = 1800.0,
        max_handles: int = 128,
    ) -> None:
        self._db = db
        self._ttl_sec = float(ttl_sec)
        self._max_handles = max(1, int(max_handles))
        self._lock = threading.RLock()
        # key -> (handle, binding_fingerprint, scope_epoch)
        self._handles: dict[CacheKey, tuple[ModelSessionHandle, str, str]] = {}
        self._by_session: dict[str, set[CacheKey]] = {}
        # Tracks last observed scope_epoch per session_id for restart-free epoch checks
        self._last_epoch: dict[str, str] = {}
        self._hits = 0
        self._misses = 0
        self._invalidations = 0

    @staticmethod
    def _make_key(
        binding: ModelBinding,
        *,
        project_id: str,
        session_id: str,
        engine_kind: str,
    ) -> CacheKey:
        return (
            str(project_id or ""),
            str(session_id or ""),
            str(binding.provider_id or ""),
            str(binding.model_id or ""),
            str(binding.protocol or ""),
            "" if binding.effort is None else str(binding.effort),
            str(engine_kind or ""),
            "" if binding.account_scope is None else str(binding.account_scope),
        )

    def _is_expired(self, handle: ModelSessionHandle) -> bool:
        if self._ttl_sec <= 0:
            return False
        return (time.time() - handle.last_used_at) > self._ttl_sec

    def _remove_key_locked(self, key: CacheKey, *, count_invalidation: bool = False) -> ModelSessionHandle | None:
        entry = self._handles.pop(key, None)
        if entry is None:
            return None
        handle, _, _ = entry
        handle.closed = True
        sid = key[1]
        bucket = self._by_session.get(sid)
        if bucket is not None:
            bucket.discard(key)
            if not bucket:
                self._by_session.pop(sid, None)
        if count_invalidation:
            self._invalidations += 1
        return handle

    def _evict_overflow_locked(self) -> list[ModelSessionHandle]:
        evicted: list[ModelSessionHandle] = []
        while len(self._handles) > self._max_handles:
            oldest_key = min(self._handles, key=lambda k: self._handles[k][0].last_used_at)
            h = self._remove_key_locked(oldest_key, count_invalidation=False)
            if h is not None:
                evicted.append(h)
        return evicted

    def _can_resume_from_db(
        self,
        *,
        project_id: str,
        session_id: str,
        binding: ModelBinding,
        fingerprint: str,
        scope_epoch: str,
    ) -> str | None:
        if self._db is None or not hasattr(self._db, "get_model_session_meta"):
            return None
        meta = self._db.get_model_session_meta(session_id)
        if not isinstance(meta, dict):
            return None
        if str(meta.get("project_id") or "") != project_id:
            return None
        if str(meta.get("session_status") or "") != "active":
            return None
        stored_fp = str(meta.get("binding_fingerprint") or "").strip()
        # Legacy DB rows without binding_fingerprint are strictly one-shot and never resumed.
        if not stored_fp or stored_fp != fingerprint:
            return None
        stored_cap = str(meta.get("capability_revision") or "").strip()
        if stored_cap and stored_cap != str(binding.capability_revision or ""):
            return None
        native_id = str(meta.get("native_session_id") or "").strip()
        if not native_id:
            return None
        with self._lock:
            last_ep = self._last_epoch.get(session_id)
        if last_ep is not None and last_ep != scope_epoch:
            return None
        return native_id

    def _persist_active_meta(
        self,
        handle: ModelSessionHandle,
        *,
        fingerprint: str,
        native_session_id: str = "",
        touch_resumed: bool = False,
    ) -> None:
        if self._db is None or not hasattr(self._db, "update_model_session_meta"):
            return
        if hasattr(self._db, "get_model_session_meta"):
            cur = self._db.get_model_session_meta(handle.gamecraft_session_id)
            if cur is None:
                return
            if str(cur.get("project_id") or "") != handle.project_id:
                return
        fields: dict[str, Any] = {
            "provider_id": handle.binding.provider_id,
            "model_id": handle.binding.model_id,
            "protocol": handle.binding.protocol,
            "effort": "" if handle.binding.effort is None else str(handle.binding.effort),
            "binding_fingerprint": fingerprint,
            "capability_revision": str(handle.binding.capability_revision or "r1"),
            "native_session_id": str(native_session_id or ""),
            "session_status": "active",
            "invalidated_reason": "",
        }
        if touch_resumed:
            fields["last_resumed_at"] = _now_iso()
        self._db.update_model_session_meta(handle.gamecraft_session_id, **fields)

    async def acquire(
        self,
        adapter: ProviderAdapter,
        binding: ModelBinding,
        *,
        project_id: str,
        session_id: str,
        engine_kind: str,
        scope_epoch: str = "",
        force_new: bool = False,
    ) -> tuple[ModelSessionHandle, bool]:
        """Acquire a reusable session handle or open a fresh isolated session.

        Returns `(handle, reused)`.
        """
        pid = str(project_id or "")
        sid = str(session_id or "")
        eng = str(engine_kind or "")
        ep = str(scope_epoch or "")
        key = self._make_key(binding, project_id=pid, session_id=sid, engine_kind=eng)
        fp = binding.fingerprint(project_id=pid, session_id=sid, engine_kind=eng)

        stale_to_close: list[ModelSessionHandle] = []

        with self._lock:
            # Displace any handle belonging to this session_id under a different key
            existing_keys = list(self._by_session.get(sid) or ())
            for ek in existing_keys:
                if ek != key or force_new:
                    removed = self._remove_key_locked(ek, count_invalidation=True)
                    if removed is not None:
                        stale_to_close.append(removed)

            if not force_new:
                cached = self._handles.get(key)
                if cached is not None:
                    handle, stored_fp, stored_ep = cached
                    if (
                        not handle.closed
                        and not self._is_expired(handle)
                        and stored_fp == fp
                        and stored_ep == ep
                    ):
                        handle.reused = True
                        handle.touch()
                        self._hits += 1
                        self._last_epoch[sid] = ep
                        self._persist_active_meta(
                            handle,
                            fingerprint=fp,
                            native_session_id=handle.native_session_id or "",
                            touch_resumed=True,
                        )
                        return (handle, True)
                    removed = self._remove_key_locked(key, count_invalidation=True)
                    if removed is not None:
                        stale_to_close.append(removed)

        # Best-effort close displaced handles outside lock
        for old_handle in stale_to_close:
            try:
                await adapter.close(old_handle)
            except Exception:
                pass

        # Attempt safe DB resume when not forcing a fresh session
        resumed_native_id: str | None = None
        if not force_new:
            resumed_native_id = self._can_resume_from_db(
                project_id=pid,
                session_id=sid,
                binding=binding,
                fingerprint=fp,
                scope_epoch=ep,
            )

        handle = await adapter.open_session(binding)
        handle.project_id = pid
        handle.gamecraft_session_id = sid
        handle.engine_kind = eng
        handle.closed = False
        handle.touch()

        if resumed_native_id:
            handle.native_session_id = resumed_native_id
            handle.reused = True
            with self._lock:
                self._handles[key] = (handle, fp, ep)
                self._by_session.setdefault(sid, set()).add(key)
                self._last_epoch[sid] = ep
                self._hits += 1
                evicted = self._evict_overflow_locked()
            self._persist_active_meta(
                handle,
                fingerprint=fp,
                native_session_id=resumed_native_id,
                touch_resumed=True,
            )
            for ev in evicted:
                try:
                    await adapter.close(ev)
                except Exception:
                    pass
            return (handle, True)

        # Fresh session: do not carry over any prior native_session_id
        handle.native_session_id = None
        handle.reused = False
        with self._lock:
            self._handles[key] = (handle, fp, ep)
            self._by_session.setdefault(sid, set()).add(key)
            self._last_epoch[sid] = ep
            self._misses += 1
            evicted = self._evict_overflow_locked()
        self._persist_active_meta(handle, fingerprint=fp, native_session_id="", touch_resumed=False)
        for ev in evicted:
            try:
                await adapter.close(ev)
            except Exception:
                pass
        return (handle, False)

    def record_native_session(self, handle: ModelSessionHandle, native_session_id: str) -> None:
        """Persist a newly issued provider native session ID against its exact binding fingerprint."""
        nid = str(native_session_id or "").strip()
        if not nid:
            return
        handle.native_session_id = nid
        handle.touch()
        fp = handle.fingerprint()
        self._persist_active_meta(handle, fingerprint=fp, native_session_id=nid, touch_resumed=True)

    def _evict_session(
        self,
        session_id: str,
        reason: str,
        *,
        project_id: str | None = None,
        status: str = "invalidated",
    ) -> int:
        sid = str(session_id or "")
        removed_count = 0
        with self._lock:
            keys = list(self._by_session.get(sid) or ())
            for k in keys:
                if project_id is not None and k[0] != str(project_id):
                    continue
                if self._remove_key_locked(k, count_invalidation=True) is not None:
                    removed_count += 1
            if project_id is None or removed_count > 0:
                self._last_epoch.pop(sid, None)
        if self._db is not None and hasattr(self._db, "invalidate_model_session"):
            should_db = True
            if project_id is not None and hasattr(self._db, "get_model_session_meta"):
                cur = self._db.get_model_session_meta(sid)
                if cur is not None and str(cur.get("project_id") or "") != str(project_id):
                    should_db = False
            if should_db:
                self._db.invalidate_model_session(sid, reason, status=status)
        return removed_count

    def invalidate(
        self,
        session_id: str,
        reason: str,
        *,
        project_id: str | None = None,
    ) -> int:
        """Invalidate in-memory and DB session state so the next turn opens a fresh session."""
        return self._evict_session(session_id, reason, project_id=project_id, status="invalidated")

    def handle_auth_failure(
        self,
        session_id: str,
        reason: str,
        *,
        project_id: str | None = None,
    ) -> int:
        """Handle auth/login expiry separately (`auth_invalidated`) without corrupting normal recovery state."""
        return self._evict_session(session_id, reason, project_id=project_id, status="auth_invalidated")

    def stats(self) -> dict[str, Any]:
        """Return cache hit/miss/reuse/invalidation counters."""
        with self._lock:
            total = self._hits + self._misses
            rate = round(self._hits / total, 4) if total > 0 else 0.0
            return {
                "hits": self._hits,
                "misses": self._misses,
                "reuseRate": rate,
                "invalidations": self._invalidations,
                "activeHandles": len(self._handles),
            }
