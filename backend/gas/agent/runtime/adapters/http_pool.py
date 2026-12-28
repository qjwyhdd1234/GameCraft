"""Persistent async HTTP client pool shared by native API ProviderAdapters (Batch R3-A)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
import time
from typing import Any

import httpx


def _pool_key(
    provider_id: str,
    base_url: str,
    account_scope: str | None = None,
    verify_tls: bool = True,
) -> tuple[str, str, str, bool]:
    norm_pid = str(provider_id or "").strip().lower()
    norm_url = str(base_url or "").strip().rstrip("/")
    norm_scope = "" if account_scope is None else str(account_scope).strip()
    return (norm_pid, norm_url, norm_scope, bool(verify_tls))


class ProviderHttpPool:
    """Reuses persistent httpx.AsyncClient instances keyed by (provider_id, base_url, account_scope, verify_tls)."""

    def __init__(
        self,
        *,
        max_connections: int = 32,
        max_keepalive_connections: int = 16,
        keepalive_expiry: float = 120.0,
        connect_timeout: float = 15.0,
        read_timeout: float = 120.0,
        write_timeout: float = 30.0,
        pool_timeout: float = 15.0,
        idle_ttl_seconds: float = 300.0,
    ) -> None:
        self._max_connections = int(max_connections)
        self._max_keepalive_connections = int(max_keepalive_connections)
        self._keepalive_expiry = float(keepalive_expiry)
        self._connect_timeout = float(connect_timeout)
        self._read_timeout = float(read_timeout)
        self._write_timeout = float(write_timeout)
        self._pool_timeout = float(pool_timeout)
        self._idle_ttl_seconds = float(idle_ttl_seconds)
        self._idle_compat = {}
        self._expiry = None
        self._clients: dict[tuple[str, str, str, bool], dict[str, Any]] = {}
        self._locks: dict[int, asyncio.Lock] = {}

    def _get_lock(self) -> asyncio.Lock:
        loop_id = id(asyncio.get_running_loop())
        lock = self._locks.get(loop_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[loop_id] = lock
        return lock

    async def acquire_client(
        self,
        provider_id: str,
        base_url: str,
        *,
        account_scope: str | None = None,
        verify_tls: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: httpx.Timeout | None = None,
        leased: bool = False,
    ) -> tuple[httpx.AsyncClient, bool, float]:
        """Return `(client, reused, acquire_ms)`. Reuses existing open client on matching key."""
        t0 = time.perf_counter()
        key = _pool_key(provider_id, base_url, account_scope, verify_tls)
        loop_id = id(asyncio.get_running_loop())
        async with self._get_lock():
            entry = self._clients.get(key)
            if entry is not None:
                client: httpx.AsyncClient = entry["client"]
                if (
                    not client.is_closed
                    and entry.get("loop_id") == loop_id
                    and (transport is None or entry.get("transport") is transport)
                ):
                    entry["last_used"] = time.monotonic()
                    entry["leases"] += int(leased)
                    acquire_ms = round((time.perf_counter() - t0) * 1000.0, 3)
                    return client, True, acquire_ms
                try:
                    if not client.is_closed:
                        await client.aclose()
                except Exception:
                    pass
                self._clients.pop(key, None)

            eff_timeout = timeout or httpx.Timeout(
                connect=self._connect_timeout,
                read=self._read_timeout,
                write=self._write_timeout,
                pool=self._pool_timeout,
            )
            limits = httpx.Limits(
                max_connections=self._max_connections,
                max_keepalive_connections=self._max_keepalive_connections,
                keepalive_expiry=self._keepalive_expiry,
            )
            client_kwargs: dict[str, Any] = {
                "timeout": eff_timeout,
                "limits": limits,
            }
            if transport is not None:
                client_kwargs["transport"] = transport
                client_kwargs["trust_env"] = False
            else:
                client_kwargs["verify"] = bool(verify_tls)
            try:
                new_client = httpx.AsyncClient(**client_kwargs)
            except httpx.InvalidURL:
                # Defensive fallback for bare IPv6 entries in NO_PROXY (e.g. '::1' without brackets)
                client_kwargs["trust_env"] = False
                new_client = httpx.AsyncClient(**client_kwargs)
            self._clients[key] = {
                "client": new_client,
                "last_used": time.monotonic(),
                "loop_id": loop_id,
                "leases": int(leased),
                "transport": transport,
            }
            acquire_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            return new_client, False, acquire_ms

    def release(self, client):
        for entry in self._clients.values():
            if entry["client"] is client:
                entry["leases"] = max(0, entry["leases"] - 1)
                entry["last_used"] = time.monotonic()
                self._schedule_expiry()
                return

    def _schedule_expiry(self):
        if self._expiry or not self._clients:
            return
        loop = asyncio.get_running_loop()

        async def sweep():
            self._expiry = None
            await self.evict_idle()
            self._schedule_expiry()

        self._expiry = loop.call_later(max(1, self._idle_ttl_seconds), lambda: loop.create_task(sweep()))

    async def evict_idle(self, *, max_idle_seconds: float | None = None) -> int:
        """Close and remove clients idle longer than `max_idle_seconds` (defaults to pool TTL)."""
        ttl = self._idle_ttl_seconds if max_idle_seconds is None else float(max_idle_seconds)
        now = time.monotonic()
        stale: list[httpx.AsyncClient] = []
        async with self._get_lock():
            for key in list(self._clients.keys()):
                entry = self._clients[key]
                if not entry["leases"] and (now - float(entry.get("last_used") or 0.0)) >= ttl:
                    stale.append(entry["client"])
                    self._clients.pop(key, None)
        for client in stale:
            try:
                if not client.is_closed:
                    await client.aclose()
            except Exception:
                pass
        return len(stale)

    @asynccontextmanager
    async def borrow_compat(self, identity, factory):
        """Only idle connections are reusable. Never evict in-flight requests."""
        loop = asyncio.get_running_loop()
        key = account_key(identity)
        old = self._idle_compat.pop(key, None)
        if old is not None:
            old[1].cancel()
        reused = old is not None and not old[0].is_closed
        client = old[0] if reused else await asyncio.to_thread(factory)
        success = False
        try:
            yield client, reused
            success = True
        finally:
            if not success or client.is_closed or key in self._idle_compat:
                await client.aclose()
            else:
                client.cookies.clear()

                def expire():
                    if entry := self._idle_compat.pop(key, None):
                        loop.create_task(entry[0].aclose())

                self._idle_compat[key] = (client, loop.call_later(self._keepalive_expiry, expire))
                if len(self._idle_compat) > self._max_keepalive_connections:
                    displaced, timer = self._idle_compat.pop(next(iter(self._idle_compat)))
                    timer.cancel()
                    await displaced.aclose()

    async def aclose_all(self) -> None:
        """Close every pooled HTTP client."""
        async with self._get_lock():
            clients = [entry["client"] for entry in self._clients.values()]
            self._clients.clear()
            if self._expiry:
                self._expiry.cancel()
                self._expiry = None
            for client, timer in self._idle_compat.values():
                timer.cancel()
                clients.append(client)
            self._idle_compat.clear()
        for client in clients:
            try:
                if not client.is_closed:
                    await client.aclose()
            except Exception:
                pass

    def stats(self) -> dict[str, Any]:
        active = sum(1 for e in self._clients.values() if not e["client"].is_closed)
        return {
            "activeClients": active,
            "keys": [
                {
                    "providerId": k[0],
                    "baseUrl": k[1],
                    "accountScope": k[2],
                    "verifyTls": k[3],
                }
                for k in self._clients
            ],
        }


def account_key(*items):
    return hashlib.sha256(json.dumps(items, sort_keys=True, default=str).encode()).hexdigest()


def get_http_pool() -> ProviderHttpPool:
    """Sockets are bound to the application event loop, never shared across loops."""
    loop = asyncio.get_running_loop()
    pool = getattr(loop, "_gc_provider_pool", None)
    if pool is None:
        loop._gc_provider_pool = pool = ProviderHttpPool()
    return pool
