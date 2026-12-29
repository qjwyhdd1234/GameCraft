"""Bounded host-owned fan-out for independent read-only observations."""

from __future__ import annotations

import asyncio
import inspect
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable


MAX_WORKERS = 3
# Reads run blocking filesystem code. Limit threads even if a timed-out OS read
# is still completing. No transaction, event sink or write runs on these threads.
FILE_READS = frozenset({"project.read", "project.read_range", "project.read_many",
                        "project.list", "project.check", "project.search"})
FILE_EXECUTOR = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="gc-read")


@dataclass(frozen=True)
class WorkerResult:
    index: int
    ok: bool
    value: Any = None
    error: str = ""
    timed_out: bool = False


class ReadOnlyWorkerPool:
    """Execute bounded read-only callbacks and aggregate deterministically."""

    def __init__(self, *, max_workers: int = MAX_WORKERS, timeout_sec: float = 15.0):
        self.max_workers = max(1, min(MAX_WORKERS, int(max_workers)))
        self.timeout_sec = max(0.05, float(timeout_sec))

    @staticmethod
    def context(base: dict[str, Any] | None = None) -> dict[str, Any]:
        ctx = dict(base or {})
        ctx.update(worker=True, mode="ask", readOnly=True, previewOnly=True)
        for private in ("approval", "approvalId", "_writeLockHeld", "_allowInternalUndoToken", "persistProgress"):
            ctx.pop(private, None)
        return ctx

    async def run(
        self,
        items: Iterable[Any],
        callback: Callable[[Any, dict[str, Any]], Awaitable[Any] | Any],
        *,
        context: dict[str, Any] | None = None,
    ) -> list[WorkerResult]:
        queue = enumerate(items)
        results = []

        async def run_next():
            for index, item in queue:
                async def invoke():
                    result = callback(item, self.context(context))
                    return await result if inspect.isawaitable(result) else result
                try:
                    value = await asyncio.wait_for(invoke(), timeout=self.timeout_sec)
                    results.append(WorkerResult(index=index, ok=True, value=value))
                except asyncio.TimeoutError:
                    results.append(WorkerResult(index=index, ok=False, error="readonly_worker_timeout", timed_out=True))
                except Exception as exc:
                    results.append(WorkerResult(index=index, ok=False, error=str(exc)[:300]))

        await asyncio.gather(*(run_next() for _ in range(self.max_workers)))
        return sorted(results, key=lambda result: result.index)


async def run_read_batch(agent, ctx, calls, callback, on_error, *, max_workers=MAX_WORKERS):
    """Run an already delimited read segment. Stateful observations stay on the host."""
    from . import authz, tools, write_continuity

    def independent(name, args):
        if name not in FILE_READS or name not in authz.READS or name not in tools.READS:
            return False
        if not isinstance(args, dict) or not authz.authorize_operation(ctx, name, args)["allowed"]:
            return False
        # Reconciliation may release a write fence. Keep it in model order.
        journal = getattr(agent, "journal", None)
        if hasattr(journal, "pending_fence"):
            resource = write_continuity.resource_key(ctx, name, args)
            if resource and journal.pending_fence(resource):
                return False
        return True

    if len(calls) < 2 or not all(independent(*call) for call in calls):
        results = []
        for i in range(len(calls)):
            if ctx.get("_cancelEvent") is not None and ctx["_cancelEvent"].is_set():
                results.append(on_error(i, "CANCELLED", time.perf_counter()))
            else:
                results.append(await callback(i, ctx))
        return results

    started = {}

    async def execute(i, worker):
        started[i] = time.perf_counter()
        if ctx.get("_cancelEvent") is not None and ctx["_cancelEvent"].is_set():
            return on_error(i, "CANCELLED", started[i])
        if (worker.get("scopeEpoch") != ctx.get("scopeEpoch")
                or (callable(ctx.get("context_ok")) and not ctx["context_ok"]())):
            return on_error(i, "TOOL_SCOPE_DENIED", started[i])
        worker["_parallelFileRead"] = True
        return await callback(i, worker)

    pool = ReadOnlyWorkerPool(max_workers=max_workers)
    entries = await pool.run(range(len(calls)), execute, context=dict(ctx))
    return [r.value if r.ok else on_error(r.index, "READ_TIMEOUT" if r.timed_out else "READ_FAILED",
                                          started[r.index]) for r in entries]


async def fanout_readonly(items, callback, *, context=None, max_workers=MAX_WORKERS, timeout_sec=15.0):
    """Small convenience entry point for internal host-owned read fan-out."""
    return await ReadOnlyWorkerPool(max_workers=max_workers, timeout_sec=timeout_sec).run(
        items, callback, context=context
    )
