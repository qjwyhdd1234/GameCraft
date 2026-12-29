"""Offline attribution helpers for the Stage 2A first-turn speed benchmark."""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Iterable


@dataclass(frozen=True)
class SpeedReport:
    provider: str
    total_sec: float | None
    process_start_sec: float | None
    ttft_sec: float | None
    tools_describe_round_trips: int
    tools_load_round_trips: int
    discovery_sec: float | None
    model_sec: float | None
    tool_sec: float | None
    cache_read_tokens: int | None
    input_tokens: int | None
    cache_hit_rate: float | None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["schema"] = "s2a.speed.v1"
        return data


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def build_report(provider: str, events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Build a report from recorded events. Unknown measurements remain null."""
    rows = [e for e in events if isinstance(e, dict)]
    times = [_number(e.get("atSec")) for e in rows]
    known = [x for x in times if x is not None]
    first, last = (min(known), max(known)) if known else (None, None)

    def first_of(kind: str) -> float | None:
        vals = [_number(e.get("atSec")) for e in rows if e.get("type") == kind]
        vals = [x for x in vals if x is not None]
        return round(min(vals) - first, 6) if vals and first is not None else None

    def duration(kind: str) -> float | None:
        vals = [_number(e.get("durationSec")) for e in rows if e.get("type") == kind]
        vals = [x for x in vals if x is not None and x >= 0]
        return round(sum(vals), 6) if vals else None

    def count(name: str) -> int:
        return sum(1 for e in rows if e.get("name") == name or e.get("tool") == name)

    usage = next((e.get("usage") for e in reversed(rows) if isinstance(e.get("usage"), dict)), {})
    cache = usage.get("cacheReadTokens", usage.get("cached_tokens"))
    inp = usage.get("inputTokens", usage.get("prompt_tokens"))
    rate = round(float(cache) / float(inp), 6) if isinstance(cache, (int, float)) and isinstance(inp, (int, float)) and inp > 0 else None
    return SpeedReport(
        provider=str(provider or "unknown"),
        total_sec=round(last - first, 6) if first is not None and last is not None else None,
        process_start_sec=first_of("process_started"), ttft_sec=first_of("first_text"),
        tools_describe_round_trips=count("tools.describe"), tools_load_round_trips=count("tools.load"),
        discovery_sec=duration("discovery"), model_sec=duration("model"), tool_sec=duration("tool"),
        cache_read_tokens=cache if isinstance(cache, int) else None,
        input_tokens=inp if isinstance(inp, int) else None, cache_hit_rate=rate,
    ).to_dict()
