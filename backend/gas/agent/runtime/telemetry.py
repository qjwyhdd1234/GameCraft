"""Batch 3.4 A1 Telemetry Baseline: Real request, tool, provider usage, and concurrency overlap metrics."""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any


@dataclass
class ToolSpan:
    tool: str
    effect: str
    started_at: float
    ended_at: float = 0.0
    ok: bool = True
    batch_id: str = ""
    cache_hit: bool = False

    @property
    def duration_ms(self) -> float:
        if self.ended_at <= 0:
            return 0.0
        return round(max(0.0, (self.ended_at - self.started_at) * 1000.0), 2)


@dataclass
class ProviderSpan:
    provider: str
    model: str
    started_at: float
    ended_at: float = 0.0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cached_tokens: int | None = None
    invisible_tokens: int | None = None
    ok: bool = True

    @property
    def usage_known(self) -> bool:
        return any(
            v is not None
            for v in (
                self.prompt_tokens,
                self.completion_tokens,
                self.cached_tokens,
                self.invisible_tokens,
            )
        )

    @property
    def latency_ms(self) -> float:
        if self.ended_at <= 0:
            return 0.0
        return round(max(0.0, (self.ended_at - self.started_at) * 1000.0), 2)


class TurnTelemetry:
    """Per-turn telemetry collector distinguishing first useful result, completion, invisible cost, and overlap."""

    def __init__(self, *, turn_id: str, project_id: str = "", enabled: bool = True) -> None:
        self.turn_id = str(turn_id or "")
        self.project_id = str(project_id or "")
        self.enabled = bool(enabled)
        self.started_at = time.perf_counter()
        self.first_useful_at: float | None = None
        self.first_write_at: float | None = None
        self.first_build_at: float | None = None
        self.first_render_at: float | None = None
        self.first_interaction_verified_at: float | None = None
        self.first_playable_at: float | None = None
        self.completed_at: float | None = None
        self.tool_spans: list[ToolSpan] = []
        self.provider_spans: list[ProviderSpan] = []

    def mark_first_useful(self) -> None:
        if self.enabled and self.first_useful_at is None:
            self.first_useful_at = time.perf_counter()

    def mark_milestone(self, name: str) -> None:
        if not self.enabled:
            return
        attr = {
            "write": "first_write_at",
            "build": "first_build_at",
            "render": "first_render_at",
            "interaction_verified": "first_interaction_verified_at",
            "playable": "first_playable_at",
        }.get(name)
        if attr and getattr(self, attr) is None:
            setattr(self, attr, time.perf_counter())

    def mark_completed(self) -> None:
        if self.enabled:
            self.completed_at = time.perf_counter()

    def record_tool(
        self,
        *,
        tool: str,
        effect: str,
        started_at: float,
        ended_at: float,
        ok: bool,
        batch_id: str = "",
        cache_hit: bool = False,
    ) -> None:
        if not self.enabled:
            return
        self.tool_spans.append(
            ToolSpan(
                tool=str(tool),
                effect=str(effect),
                started_at=float(started_at),
                ended_at=float(ended_at),
                ok=bool(ok),
                batch_id=str(batch_id or ""),
                cache_hit=bool(cache_hit),
            )
        )

    def record_provider(
        self,
        *,
        provider: str,
        model: str,
        started_at: float,
        ended_at: float,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        cached_tokens: int | None = None,
        invisible_tokens: int | None = None,
        ok: bool = True,
    ) -> None:
        if not self.enabled:
            return
        self.provider_spans.append(
            ProviderSpan(
                provider=str(provider),
                model=str(model),
                started_at=float(started_at),
                ended_at=float(ended_at),
                prompt_tokens=None if prompt_tokens is None else max(0, int(prompt_tokens)),
                completion_tokens=None if completion_tokens is None else max(0, int(completion_tokens)),
                cached_tokens=None if cached_tokens is None else max(0, int(cached_tokens)),
                invisible_tokens=None if invisible_tokens is None else max(0, int(invisible_tokens)),
                ok=bool(ok),
            )
        )

    def _compute_overlap_ms(self) -> float:
        if len(self.tool_spans) < 2:
            return 0.0
        intervals = sorted((s.started_at, s.ended_at) for s in self.tool_spans if s.ended_at > s.started_at)
        if not intervals:
            return 0.0
        total_span = sum(e - s for s, e in intervals)
        merged_start, merged_end = intervals[0]
        union_span = 0.0
        for s, e in intervals[1:]:
            if s <= merged_end:
                merged_end = max(merged_end, e)
            else:
                union_span += merged_end - merged_start
                merged_start, merged_end = s, e
        union_span += merged_end - merged_start
        return round(max(0.0, (total_span - union_span) * 1000.0), 2)

    def summary(self) -> dict[str, Any]:
        end_ts = self.completed_at or time.perf_counter()
        first_ms = (
            round(max(0.0, (self.first_useful_at - self.started_at) * 1000.0), 2)
            if self.first_useful_at is not None
            else None
        )
        completion_ms = round(max(0.0, (end_ts - self.started_at) * 1000.0), 2)

        def _sum_optional(attr: str) -> int | None:
            vals = [getattr(p, attr) for p in self.provider_spans if getattr(p, attr) is not None]
            return sum(vals) if vals else None

        known_calls = sum(1 for p in self.provider_spans if p.usage_known)
        unknown_calls = len(self.provider_spans) - known_calls
        def _rel_ms(ts: float | None) -> float | None:
            return round(max(0.0, (ts - self.started_at) * 1000.0), 2) if ts is not None else None

        return {
            "turnId": self.turn_id,
            "projectId": self.project_id,
            "enabled": self.enabled,
            "firstUsefulMs": first_ms,
            "firstWriteMs": _rel_ms(self.first_write_at),
            "firstBuildMs": _rel_ms(self.first_build_at),
            "firstRenderMs": _rel_ms(self.first_render_at),
            "firstInteractionVerifiedMs": _rel_ms(self.first_interaction_verified_at),
            "firstPlayableMs": _rel_ms(self.first_playable_at),
            "completionMs": completion_ms,
            "toolCount": len(self.tool_spans),
            "toolCacheHits": sum(1 for s in self.tool_spans if s.cache_hit),
            "toolTotalMs": round(sum(s.duration_ms for s in self.tool_spans), 2),
            "concurrencyOverlapMs": self._compute_overlap_ms(),
            "providerCalls": len(self.provider_spans),
            "providerLatencyMs": round(sum(p.latency_ms for p in self.provider_spans), 2),
            "usageKnown": bool(self.provider_spans) and unknown_calls == 0,
            "usageUnknownCalls": unknown_calls,
            "usage": {
                "promptTokens": _sum_optional("prompt_tokens"),
                "completionTokens": _sum_optional("completion_tokens"),
                "cachedTokens": _sum_optional("cached_tokens"),
                "invisibleTokens": _sum_optional("invisible_tokens"),
            },
        }
