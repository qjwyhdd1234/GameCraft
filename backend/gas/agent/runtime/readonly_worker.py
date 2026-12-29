"""Bounded host-owned fan-out for independent read-only observations."""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable


MAX_WORKERS = 3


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
        return ctx

    async def run(
        self,
        items: Iterable[Any],
        callback: Callable[[Any, dict[str, Any]], Awaitable[Any] | Any],
        *,
        context: dict[str, Any] | None = None,
    ) -> list[WorkerResult]:
        values = list(items)
        sem = asyncio.Semaphore(self.max_workers)
        base = self.context(context)

        async def one(index: int, item: Any) -> WorkerResult:
            async with sem:
                try:
                    async def invoke():
                        result = callback(item, dict(base))
                        return await result if inspect.isawaitable(result) else result
                    value = await asyncio.wait_for(invoke(), timeout=self.timeout_sec)
                    return WorkerResult(index=index, ok=True, value=value)
                except asyncio.TimeoutError:
                    return WorkerResult(index=index, ok=False, error="readonly_worker_timeout", timed_out=True)
                except Exception as exc:
                    return WorkerResult(index=index, ok=False, error=str(exc)[:300])

        results = await asyncio.gather(*(one(i, item) for i, item in enumerate(values)))
        return sorted(results, key=lambda result: result.index)


async def fanout_readonly(items, callback, *, context=None, max_workers=MAX_WORKERS, timeout_sec=15.0):
    """Small convenience entry point for internal host-owned read fan-out."""
    return await ReadOnlyWorkerPool(max_workers=max_workers, timeout_sec=timeout_sec).run(
        items, callback, context=context
    )
