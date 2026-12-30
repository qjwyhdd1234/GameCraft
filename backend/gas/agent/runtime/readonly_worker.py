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
        for private in ("approval", "approvalId", "approvals", "_writeLockHeld", "_allowInternalUndoToken", "persistProgress"):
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


async def run_read_batch(agent, ctx, calls, callback, on_error, *, max_workers=MAX_WORKERS, cancel_event=None):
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

    cancel = cancel_event if cancel_event is not None else ctx.get("_cancelEvent")
    epoch = ctx.get("scopeEpoch")
    started = {}
    results = []

    def stopped():
        if cancel is not None and cancel.is_set():
            return "CANCELLED"
        if ctx.get("scopeEpoch") != epoch or (callable(ctx.get("context_ok")) and not ctx["context_ok"]()):
            return "TOOL_SCOPE_DENIED"
        return ""

    async def execute(i, read_ctx):
        started[i] = time.perf_counter()
        if code := stopped():
            return on_error(i, code, started[i])
        if read_ctx is not ctx:
            read_ctx["_parallelFileRead"] = True
        if cancel is None:
            value = await callback(i, read_ctx)
            if code := stopped():
                return on_error(i, code, started[i])
            return value
        # Cancel the awaiter even if a bounded filesystem thread is finishing.
        # Never let a late result reach the next barrier.
        async def guarded():
            if code := stopped():
                return on_error(i, code, started[i])
            value = await callback(i, read_ctx)
            if code := stopped():
                return on_error(i, code, started[i])
            return value

        task = asyncio.create_task(guarded())
        try:
            while not task.done():
                if cancel.is_set():
                    return on_error(i, "CANCELLED", started[i])
                await asyncio.wait((task,), timeout=.02)
            return task.result()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    pool = ReadOnlyWorkerPool(max_workers=max_workers)
    while len(results) < len(calls):
        start = len(results)
        if code := stopped():
            results.extend(on_error(i, code, time.perf_counter()) for i in range(start, len(calls)))
            break
        name, args = calls[start]
        if (name not in tools.BATCH_READS or not isinstance(args, dict)
                or authz.operation_effect(name) != "read"
                or not authz.authorize_operation(ctx, name, args)["allowed"]):
            results.append(on_error(start, "TOOL_SCOPE_DENIED", time.perf_counter()))
            continue
        # Recompute after each stateful observation or pending write fence.
        end = start
        while end < len(calls) and independent(*calls[end]):
            end += 1
        if end - start < 2:
            results.append(await execute(start, ctx))
            continue
        entries = await pool.run(range(start, end), execute, context=dict(ctx))
        for row in entries:
            i = start + row.index
            results.append(row.value if row.ok else on_error(
                i, "READ_TIMEOUT" if row.timed_out else "READ_FAILED", started[i]))
    return results


async def fanout_readonly(items, callback, *, context=None, max_workers=MAX_WORKERS, timeout_sec=15.0):
    """Small convenience entry point for internal host-owned read fan-out."""
    return await ReadOnlyWorkerPool(max_workers=max_workers, timeout_sec=timeout_sec).run(
        items, callback, context=context
    )
