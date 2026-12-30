"""Turn telemetry, token/cache accounting, and API-equivalent USD cost estimation (aligned with Antigravity Powertools)."""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
import threading
import time
from typing import Any


def first_user_visible_seconds(metrics: dict[str, Any]) -> float | None:
    """Resolve current and legacy public milestones, preserving unknown and zero."""
    sources = [metrics] + [metrics.get(k) for k in (
        "efficiencyProfile", "turnTelemetry", "milestones", "phaseTimings")]
    for key, scale in (("firstUserVisibleSec", 1), ("firstUserVisibleMs", 1000)):
        for source in sources:
            value = source.get(key) if isinstance(source, dict) else None
            if type(value) in (float, int) and 0 <= value and math.isfinite(value):
                return round(value / scale, 3)
    return None


# Standard list pricing (USD per 1M tokens). Output rate includes thinking/reasoning tokens.
_BUILTIN_RATES: list[dict[str, Any]] = [
    # Antigravity / Gemini 4 family (aligned with agy-powertools/lib/pricing.mjs)
    {"model": "gemini-4-carbon", "input": 4.0, "cache": 0.20, "output": 20.0},
    {"model": "gemini-4-argon", "input": 4.0, "cache": 0.20, "output": 20.0},
    {"model": "gemini-4-neon", "input": 3.0, "cache": 0.15, "output": 15.0},
    {"model": "gemini-4-hydrogen", "input": 1.5, "cache": 0.075, "output": 7.5},
    {"model": "gemini-4-helium", "input": 1.25, "cache": 0.0625, "output": 6.0},
    {"model": "gemini-helium", "input": 1.25, "cache": 0.0625, "output": 6.0},
    # Gemini 3 / 2.5 / 2.0
    {"model": "gemini-3.5-flash-lite", "input": 0.10, "cache": 0.01, "output": 0.40},
    {"model": "gemini-3.5-flash", "input": 0.30, "cache": 0.03, "output": 2.50},
    {"model": "gemini-3.1-pro", "input": 2.0, "cache": 0.20, "output": 12.0},
    {"model": "gemini-3-pro", "input": 2.0, "cache": 0.20, "output": 12.0},
    {"model": "gemini-3-flash", "input": 0.50, "cache": 0.05, "output": 3.0},
    {"model": "gemini-2.5-pro", "input": 1.25, "cache": 0.125, "output": 10.0},
    {"model": "gemini-2.5-flash-lite", "input": 0.10, "cache": 0.01, "output": 0.40},
    {"model": "gemini-2.5-flash", "input": 0.30, "cache": 0.03, "output": 2.50},
    {"model": "gemini-2.0-flash", "input": 0.10, "cache": 0.025, "output": 0.40},
    # Claude 5.x / 4.x / 3.7
    {"model": "claude-opus-5-5", "input": 4.0, "cache": 0.20, "cacheWrite": 5.0, "output": 20.0},
    {"model": "claude-sonnet-5-5", "input": 2.0, "cache": 0.10, "cacheWrite": 2.5, "output": 10.0},
    {"model": "claude-opus-4-6", "input": 5.0, "cache": 0.50, "cacheWrite": 6.25, "output": 25.0},
    {"model": "claude-opus-4-5", "input": 5.0, "cache": 0.50, "cacheWrite": 6.25, "output": 25.0},
    {"model": "claude-opus-4", "input": 15.0, "cache": 1.50, "cacheWrite": 18.75, "output": 75.0},
    {"model": "claude-sonnet-4-6", "input": 3.0, "cache": 0.30, "cacheWrite": 3.75, "output": 15.0},
    {"model": "claude-sonnet-4-5", "input": 3.0, "cache": 0.30, "cacheWrite": 3.75, "output": 15.0},
    {"model": "claude-sonnet-4", "input": 3.0, "cache": 0.30, "cacheWrite": 3.75, "output": 15.0},
    {"model": "claude-haiku-4-5", "input": 1.0, "cache": 0.10, "cacheWrite": 1.25, "output": 5.0},
    {"model": "claude-haiku-4", "input": 0.80, "cache": 0.08, "cacheWrite": 1.0, "output": 4.0},
    # OpenAI / Codex GPT-6 / GPT-5 / GPT-4 / o-series
    {"model": "gpt-6.3-astra", "input": 2.50, "cache": 0.25, "output": 15.0},
    {"model": "gpt-6", "input": 2.50, "cache": 0.25, "output": 15.0},
    {"model": "gpt-5.4-mini", "input": 0.40, "cache": 0.04, "output": 2.0},
    {"model": "gpt-5.4", "input": 2.50, "cache": 0.25, "output": 15.0},
    {"model": "gpt-5.3-codex", "input": 1.75, "cache": 0.175, "output": 14.0},
    {"model": "gpt-5.2-codex", "input": 1.75, "cache": 0.175, "output": 14.0},
    {"model": "gpt-5-codex", "input": 1.25, "cache": 0.125, "output": 10.0},
    {"model": "gpt-5-mini", "input": 0.25, "cache": 0.025, "output": 2.0},
    {"model": "gpt-5-nano", "input": 0.05, "cache": 0.005, "output": 0.40},
    {"model": "gpt-5", "input": 1.25, "cache": 0.125, "output": 10.0},
    {"model": "gpt-4.1-mini", "input": 0.40, "cache": 0.10, "output": 1.60},
    {"model": "gpt-4.1", "input": 2.0, "cache": 0.50, "output": 8.0},
    {"model": "gpt-4o-mini", "input": 0.15, "cache": 0.075, "output": 0.60},
    {"model": "gpt-4o", "input": 2.50, "cache": 1.25, "output": 10.0},
    {"model": "o4-mini", "input": 1.10, "cache": 0.275, "output": 4.40},
    {"model": "o3", "input": 2.0, "cache": 0.50, "output": 8.0},
    # DeepSeek / Qwen / Moonshot / GLM
    {"model": "deepseek-reasoner", "input": 0.55, "cache": 0.14, "output": 2.19},
    {"model": "deepseek-r1", "input": 0.55, "cache": 0.14, "output": 2.19},
    {"model": "deepseek-chat", "input": 0.27, "cache": 0.07, "output": 1.10},
    {"model": "deepseek-v3", "input": 0.27, "cache": 0.07, "output": 1.10},
    {"model": "qwen3-coder", "input": 0.30, "cache": 0.06, "output": 1.20},
    {"model": "qwen-max", "input": 1.60, "cache": 0.40, "output": 6.40},
    {"model": "qwen-plus", "input": 0.40, "cache": 0.10, "output": 1.20},
    {"model": "kimi-k2", "input": 0.60, "cache": 0.15, "output": 2.50},
    {"model": "glm-4", "input": 0.50, "cache": 0.10, "output": 2.0},
]

_POWERTOOLS_CACHE: tuple[float, list[dict[str, Any]]] = (0.0, [])


def _load_powertools_rates() -> list[dict[str, Any]]:
    """Optionally merge locally cached agy-powertools pricing.json if present."""
    global _POWERTOOLS_CACHE
    now = time.time()
    if now - _POWERTOOLS_CACHE[0] < 120.0:
        return _POWERTOOLS_CACHE[1]
    rates: list[dict[str, Any]] = []
    home = Path.home()
    candidates = [
        home / ".gemini" / "antigravity" / "plugin_data" / "agy-powertools" / "pricing.json",
        home / ".gemini" / "antigravity-cli" / "plugin_data" / "agy-powertools" / "pricing.json",
    ]
    for p in candidates:
        try:
            if not p.is_file():
                continue
            data = json.loads(p.read_text(encoding="utf-8"))
            raw_list = data.get("rates") if isinstance(data, dict) else None
            if not isinstance(raw_list, list):
                continue
            for item in raw_list:
                if not isinstance(item, dict) or not item.get("model"):
                    continue
                active = item.get("next") if (item.get("until") and isinstance(item.get("next"), dict)) else item
                if all(isinstance(active.get(k), (int, float)) for k in ("input", "output")):
                    rates.append({
                        "model": str(item["model"]).lower().strip(),
                        "input": float(active["input"]),
                        "cache": float(active.get("cache", float(active["input"]) * 0.1)),
                        "cacheWrite": float(active["cacheWrite"]) if isinstance(active.get("cacheWrite"), (int, float)) else None,
                        "output": float(active["output"]),
                    })
            if rates:
                break
        except Exception:
            continue
    _POWERTOOLS_CACHE = (now, rates)
    return rates


def normalize_model_key(model: str) -> str:
    raw = str(model or "").strip().lower()
    if "/" in raw:
        raw = raw.rsplit("/", 1)[-1]
    raw = re.sub(r"\([^)]*\)", "", raw).strip()
    raw = re.sub(r"\s+", "-", raw)
    raw = re.sub(r"(claude-(?:opus|sonnet|haiku)-\d+)\.(\d+)", r"\1-\2", raw)
    return raw


def resolve_model_rate(model: str) -> dict[str, Any] | None:
    key = normalize_model_key(model)
    if not key:
        return None
    pool = _load_powertools_rates() + _BUILTIN_RATES
    for r in pool:
        if key == r["model"]:
            return r
    # https://aistudio.google.com/docs/pricing#gemini-3.8-flash
    # Exact text SKU only. Lite, TTS and other siblings have separate tariffs.
    if key == "gemini-3.8-flash":
        if time.gmtime().tm_year < 2027:
            return {"model": key, "input": 0.75, "cache": 0.075, "output": 3.75}
        return {"model": key, "input": 1.50, "cache": 0.15, "output": 7.50}
    best: dict[str, Any] | None = None
    for r in pool:
        prefix = r["model"]
        if key.startswith(prefix) and (len(key) == len(prefix) or key[len(prefix)] in ("-", "_", ".", ":")):
            if best is None or len(prefix) > len(best["model"]):
                best = r
    if best:
        return best
    # Soft family fallback
    for r in pool:
        if r["model"] in key:
            if best is None or len(r["model"]) > len(best["model"]):
                best = r
    return best


def _has_nonneg_num(val: Any) -> bool:
    return (type(val) is int or (isinstance(val, float) and val.is_integer())) and val >= 0


def _first_present_num(mapping: dict[str, Any], *keys: str) -> int | None:
    if not isinstance(mapping, dict):
        return None
    for k in keys:
        val = mapping.get(k)
        if _has_nonneg_num(val):
            return max(0, int(val))
    return None


def _aggregate_field_status(statuses: list[str]) -> str:
    if not statuses:
        return "unknown"
    known_count = sum(1 for s in statuses if s == "known")
    if known_count == 0:
        return "unknown"
    if known_count == len(statuses):
        return "known"
    return "partial"


def normalize_usage_optional(raw_usage: dict[str, Any] | None, *, source: str = "generic") -> dict[str, int | None]:
    """Same provider semantics as the runtime spans. Unknown fields stay unknown."""
    from .models import normalize_provider_usage

    raw = raw_usage if isinstance(raw_usage, dict) else {}
    if source == "generic" and ("cache_read_input_tokens" in raw or "cache_creation_input_tokens" in raw):
        source = "anthropic"
    n = normalize_provider_usage(raw, source)
    prompt, output = n["prompt_tokens"], n["completion_tokens"]
    total = _first_present_num(raw, "total_tokens", "totalTokenCount")
    if total is None and prompt is not None and output is not None:
        total = prompt + output
    return {
        "uncachedInputTokens": n["uncached_input_tokens"],
        "cacheReadTokens": n["cached_tokens"],
        "cacheWriteTokens": n["cache_write_tokens"],
        "inputTokens": prompt,
        "outputTokens": output,
        "thinkingTokens": n["invisible_tokens"],
        "totalTokens": total,
    }


def _field_status(n: dict[str, int | None]) -> dict[str, str]:
    return {key: "known" if n[field] is not None else "unknown" for key, field in (
        ("promptTokens", "inputTokens"), ("completionTokens", "outputTokens"),
        ("cachedTokens", "cacheReadTokens"), ("invisibleTokens", "thinkingTokens"),
        ("cacheWriteTokens", "cacheWriteTokens"), ("totalTokens", "totalTokens"),
    )}


def inspect_usage_field_status(raw_usage: dict[str, Any] | None, *, source: str = "generic") -> dict[str, str]:
    return _field_status(normalize_usage_optional(raw_usage, source=source))


def _numeric_usage(n: dict[str, int | None]) -> dict[str, int]:
    counts = {key: value or 0 for key, value in n.items()}
    counts["totalTokens"] = counts["inputTokens"] + counts["outputTokens"]
    return counts


def normalize_usage(raw_usage: dict[str, Any] | None, *, source: str = "generic") -> dict[str, int]:
    """Legacy arithmetic view. totalTokens here includes cache reads."""
    return _numeric_usage(normalize_usage_optional(raw_usage, source=source))


def estimate_cost_usd(model: str, usage: dict[str, int]) -> dict[str, Any]:
    """Compute API-equivalent USD cost and cache savings for normalized token usage."""
    rate = resolve_model_rate(model)
    if not rate:
        return {"costUsd": None, "cacheSavedUsd": 0.0, "pricingMatched": False, "rate": None}
    uncached = usage.get("uncachedInputTokens", 0)
    cache_read = usage.get("cacheReadTokens", 0)
    cache_write = usage.get("cacheWriteTokens", 0)
    out = usage.get("outputTokens", 0)
    in_rate = float(rate["input"])
    cache_rate = float(rate.get("cache", in_rate * 0.1))
    write_rate = float(rate["cacheWrite"]) if rate.get("cacheWrite") is not None else in_rate * 1.25
    out_rate = float(rate["output"])
    cost = (uncached * in_rate + cache_read * cache_rate + cache_write * write_rate + out * out_rate) / 1_000_000.0
    saved = max(0.0, cache_read * max(0.0, in_rate - cache_rate) / 1_000_000.0)
    return {
        "costUsd": round(cost, 6),
        "cacheSavedUsd": round(saved, 6),
        "pricingMatched": True,
        "rate": {
            "model": rate["model"],
            "input": in_rate,
            "cache": cache_rate,
            "output": out_rate,
        },
    }


class TurnMetricsAccumulator:
    """Collects model, timing, token, cache, and cost metrics across an entire turn."""

    def __init__(self, *, provider: str, model: str = "", effort: str = "", lane: str = "fast") -> None:
        self.provider = provider
        self.requested_model = model
        self.model = model
        self.effort = effort
        self.lane = lane
        self.t0 = time.perf_counter()
        self.ttft_sec: float | None = None
        self.uncached_in = 0
        self.cache_read = 0
        self.cache_write = 0
        self.output = 0
        self.thinking = 0
        self.llm_calls = 0
        self.attempts: list[dict[str, Any]] = []
        self.usage_reports = 0
        self.total_tokens = 0
        self._input_tokens = 0
        self._reported_count = 0
        self._reported_total = 0
        self._excludes_cache_read = False
        self._inconsistent = False
        self._unpriced = False
        self._cost_usd_acc = 0.0
        self._cache_saved_acc = 0.0
        self._any_pricing_matched = False
        self._has_per_call_cost = False
        self._last_rate: dict[str, Any] | None = None
        self._field_statuses: list[dict[str, str]] = []
        self._cache_read_known_sum = 0
        self._cache_read_has_known = False

    def set_model(self, model: str) -> None:
        if model and model.strip():
            self.model = model.strip()

    def record_ttft(self, sec: float | None) -> None:
        if self.ttft_sec is None and sec is not None and sec >= 0:
            self.ttft_sec = round(float(sec), 2)

    def add_cli_result(self, result: dict[str, Any], *, purpose: str = "primary") -> None:
        """Record a terminal CLI attempt (or all retry attempts) without double-counting."""
        attempts = result.get("cli_attempts")
        if isinstance(attempts, list) and len(attempts) > 1:
            # A stream that was discarded by the planner cannot be the
            # first usable response. Keep these durations in diagnostics only.
            if result.get("ok"):
                for att in attempts:
                    if isinstance(att, dict) and att.get("ok") and not att.get("intercepted"):
                        self.record_ttft(att.get("ttft_sec"))
                self.record_ttft(result.get("ttft_sec"))
            for att in attempts:
                if not isinstance(att, dict):
                    continue
                self.add_usage(
                    att.get("usage"), source=result.get("usage_source") or self.provider, purpose=purpose,
                    model=att.get("resolved_model") or result.get("resolved_model") or "",
                    reported_model=att.get("reported_model"),
                    effective_effort=att.get("effective_effort") or result.get("effective_effort"),
                    responded=bool(att.get("ok")),
                    cli_process_started=att.get("cli_process_started"),
                    inner_llm_calls=att.get("inner_llm_calls"),
                    attempt_id=att.get("attemptId") or att.get("attempt_id"),
                    provider_request_id=att.get("provider_request_id"),
                )
            return
        if result.get("ok"):
            self.record_ttft(result.get("ttft_sec"))
        self.add_usage(
            result.get("usage"), source=result.get("usage_source") or self.provider, purpose=purpose,
            model=result.get("resolved_model") or "", reported_model=result.get("reported_model"),
            effective_effort=result.get("effective_effort"), responded=bool(result.get("ok")),
            cli_process_started=result.get("cli_process_started"),
            inner_llm_calls=result.get("inner_llm_calls"), attempt_id=result.get("attempt_id"),
            provider_request_id=result.get("provider_request_id"),
        )

    def add_usage(
        self, raw_usage: dict[str, Any] | None, *, source: str = "generic", model: str = "",
        reported_model: str | None = None, effective_effort: str | None = None,
        responded: bool = True, cli_process_started: bool | None = None,
        inner_llm_calls: int | None = None, attempt_id: str | None = None,
        provider_request_id: str | None = None, purpose: str = "primary",
    ) -> None:
        """One adapter outcome per call. Token availability is independent of success."""
        raw = raw_usage if isinstance(raw_usage, dict) else {}
        if model and purpose == "primary":
            self.set_model(model)
        optional = normalize_usage_optional(raw, source=source)
        norm = _numeric_usage(optional)
        field_status = _field_status(optional)
        self._field_statuses.append(field_status)
        if field_status["cachedTokens"] == "known":
            self._cache_read_has_known = True
            self._cache_read_known_sum += norm["cacheReadTokens"]
        # Providers may explicitly report zero. Empty or unrelated stats are unknown.
        has_usage = any(value is not None for value in optional.values())
        total = _first_present_num(raw, "total_tokens", "totalTokenCount")
        complete = optional["inputTokens"] is not None and optional["outputTokens"] is not None
        consistent = norm["inputTokens"] >= norm["cacheReadTokens"] + norm["cacheWriteTokens"]
        if total is not None:
            self._reported_total += total
            self._reported_count += 1
            difference = norm["totalTokens"] - total
            if complete and difference:
                if source == "cli_agy" and difference == norm["cacheReadTokens"]:
                    self._excludes_cache_read = True
                else:
                    consistent = False
            norm["totalTokens"] = total
        if not consistent and optional["inputTokens"] is not None:
            self._inconsistent = True
        self.llm_calls += 1
        self.attempts.append({
            "attemptId": attempt_id, "providerRequestId": provider_request_id,
            "purpose": purpose, "consistent": consistent,
            "requestedModel": self.requested_model or None, "effectiveModel": model or None,
            "reportedModel": reported_model or None, "requestedEffort": self.effort or None,
            "effectiveEffort": effective_effort or None, "cliProcessStarted": cli_process_started,
            "innerLlmCalls": inner_llm_calls, "responded": responded,
            "usage": optional if has_usage else None,
            "usageFieldStatus": dict(field_status),
            "cacheReadStatus": field_status["cachedTokens"],
        })
        if not has_usage:
            return
        self.usage_reports += 1
        self.total_tokens += norm["totalTokens"]
        self._input_tokens += norm["inputTokens"]
        self.uncached_in += norm["uncachedInputTokens"]
        self.cache_read += norm["cacheReadTokens"]
        self.cache_write += norm["cacheWriteTokens"]
        self.output += norm["outputTokens"]
        self.thinking += norm["thinkingTokens"]
        if not complete or not consistent:
            self._unpriced = True
        else:
            call_model = (reported_model or model or self.requested_model or "").strip()
            c = estimate_cost_usd(call_model, norm)
            self.attempts[-1]["costUsd"] = c.get("costUsd")
            self._has_per_call_cost = True
            self._cost_usd_acc += float(c.get("costUsd") or 0.0)
            self._cache_saved_acc += float(c.get("cacheSavedUsd") or 0.0)
            if not c.get("pricingMatched"):
                self._unpriced = True
            else:
                self._any_pricing_matched = True
                self._last_rate = c.get("rate")

    def finalize(self, *, duration_sec: float | None = None) -> dict[str, Any]:
        dur = round(duration_sec if duration_sec is not None else (time.perf_counter() - self.t0), 2)
        total_in = self._input_tokens
        total_tok = self.total_tokens
        usage_field_status = {
            k: _aggregate_field_status([s[k] for s in self._field_statuses])
            for k in ("promptTokens", "completionTokens", "cachedTokens", "invisibleTokens", "cacheWriteTokens")
        }
        cache_read_status = usage_field_status["cachedTokens"]
        cache_hit_pct = (
            round((self.cache_read / total_in) * 100.0, 1)
            if (total_in > 0 and cache_read_status == "known"
                and usage_field_status["promptTokens"] == "known" and not self._inconsistent)
            else None
        )
        complete = all(usage_field_status[k] == "known" for k in ("promptTokens", "completionTokens"))
        reported = self._reported_total if self._reported_count == self.llm_calls and self.llm_calls else None
        if not complete:
            basis = "partial" if self.usage_reports else "unknown"
        elif self._inconsistent:
            basis = "inconsistent"
        elif reported is None:
            basis = "mixed" if self._reported_count else "normalized"
        else:
            basis = "provider_reported_excludes_cache_read" if self._excludes_cache_read else "provider_reported"
        usage_dict: dict[str, int | None] = {
            "uncachedInputTokens": self.uncached_in if usage_field_status["promptTokens"] != "unknown" else None,
            "cacheReadTokens": self.cache_read if self._cache_read_has_known else None,
            "cacheWriteTokens": self.cache_write if usage_field_status["cacheWriteTokens"] != "unknown" else None,
            "inputTokens": total_in if usage_field_status["promptTokens"] != "unknown" else None,
            "outputTokens": self.output if usage_field_status["completionTokens"] != "unknown" else None,
            "thinkingTokens": self.thinking if usage_field_status["invisibleTokens"] != "unknown" else None,
            "totalTokens": total_tok,
        }
        if not self.usage_reports:
            usage_dict = dict.fromkeys(usage_dict)
        if self._has_per_call_cost and not self._unpriced and self.usage_reports == self.llm_calls:
            cost_info = {
                "costUsd": round(self._cost_usd_acc, 6),
                "cacheSavedUsd": round(self._cache_saved_acc, 6),
                "pricingMatched": self._any_pricing_matched,
                "rate": self._last_rate,
            }
        else:
            cost_info = {"costUsd": None, "cacheSavedUsd": None, "pricingMatched": False, "rate": None}
        if cost_info["costUsd"] is not None:
            cost_status = "estimated"
        elif not complete:
            cost_status = "usage_incomplete"
        elif self._inconsistent:
            cost_status = "usage_inconsistent"
        else:
            cost_status = "rate_unknown"
        last = next((a for a in reversed(self.attempts) if a["purpose"] == "primary"), {})
        by_purpose = {}
        for purpose in ("primary", "compaction"):
            rows = [a for a in self.attempts if a["purpose"] == purpose]
            if not rows:
                continue
            def known(key):
                values = [(row["usage"] or {}).get(key) for row in rows]
                return sum(values) if None not in values else None
            values = {k: known(k) for k in ("inputTokens", "outputTokens", "totalTokens",
                      "uncachedInputTokens", "cacheReadTokens", "cacheWriteTokens")}
            cache, inputs = values["cacheReadTokens"], values["inputTokens"]
            costs = [a.get("costUsd") for a in rows]
            by_purpose[purpose] = {
                **values, "requests": len(rows),
                "cacheHitPct": round(cache * 100 / inputs, 1) if inputs and cache is not None
                               and all(a["consistent"] for a in rows) else None,
                "costUsd": round(sum(costs), 6) if None not in costs else None,
            }

        def count_known(key: str) -> int | None:
            if not self.attempts or any(row[key] is None for row in self.attempts):
                return None
            return sum(row[key] for row in self.attempts)
        return {
            "provider": self.provider,
            "model": self.model or self.provider,
            "effort": self.effort,
            "lane": self.lane,
            "durationSec": dur,
            "ttftSec": self.ttft_sec,
            "requestedModel": self.requested_model or None,
            "effectiveModel": last.get("effectiveModel"),
            "reportedModel": last.get("reportedModel"),
            "requestedEffort": self.effort or None,
            "effectiveEffort": last.get("effectiveEffort"),
            "modelAttempts": list(self.attempts),
            "usageByPurpose": by_purpose,
            "completeTotalTokens": total_tok if self.attempts and all(
                (row["usage"] or {}).get("totalTokens") is not None for row in self.attempts) else None,
            "llmCalls": self.llm_calls,
            "modelRequests": self.llm_calls,
            "modelResponses": sum(row["responded"] for row in self.attempts),
            "usageReports": self.usage_reports,
            "outerCliCalls": count_known("cliProcessStarted"),
            "innerLlmCalls": count_known("innerLlmCalls"),
            "usage": usage_dict if self.usage_reports else None,
            **usage_dict,
            "reportedTotalTokens": reported,
            "processedTokens": total_in + self.output if complete else None,
            "totalTokensBasis": basis,
            "usageFieldStatus": usage_field_status,
            "cacheFieldStatus": cache_read_status,
            "cacheReadStatus": cache_read_status,
            "cacheReadTokensKnown": self._cache_read_known_sum if self._cache_read_has_known else None,
            "cacheHitPct": cache_hit_pct,
            "cacheHitRate": round(self.cache_read / total_in, 6) if cache_hit_pct is not None else None,
            "costUsd": cost_info["costUsd"],
            "costStatus": cost_status,
            "cacheSavedUsd": cost_info["cacheSavedUsd"],
            "pricingMatched": cost_info["pricingMatched"],
            "pricingRate": cost_info["rate"],
        }


class AgentUsageLedger:
    """Append-only local JSONL ledger recording per-turn latency, tokens, cost, cache hits & retries."""

    _LOCK_GUARD = threading.Lock()
    _PATH_LOCKS: dict[str, threading.RLock] = {}

    def __init__(self, data_dir: Path, max_rows: int = 5000) -> None:
        self.path = Path(data_dir) / "agent_usage_ledger.jsonl"
        self.max_rows = max(100, int(max_rows))
        self._lock = self._lock_for(self.path)

    @classmethod
    def _lock_for(cls, path: Path) -> threading.RLock:
        key = str(path.resolve())
        with cls._LOCK_GUARD:
            lock = cls._PATH_LOCKS.get(key)
            if lock is None:
                lock = threading.RLock()
                cls._PATH_LOCKS[key] = lock
            return lock

    @staticmethod
    def _is_nonneg_int(val: Any) -> bool:
        return isinstance(val, int) and not isinstance(val, bool) and val >= 0

    @staticmethod
    def _is_num(val: Any) -> bool:
        return isinstance(val, (int, float)) and not isinstance(val, bool)

    def record_turn(
        self, metrics: dict[str, Any] | None, *, session_id: str = "",
        tool_calls: int = 0, cache_hits: int | None = None, cache_misses: int | None = None,
        retries: int = 0, error_code: str = "", policy_version: int = 1,
        project_id: str = "", run_id: str = "", status: str = "", protocol: str = "", tool_mode: str = "",
    ) -> dict[str, Any]:
        m = metrics if isinstance(metrics, dict) else {}
        usage = m.get("usage") if isinstance(m.get("usage"), dict) else {}
        cost = m.get("cost") if isinstance(m.get("cost"), dict) else {}
        turn_summary = m.get("turnTelemetry") if isinstance(m.get("turnTelemetry"), dict) else {}
        correlation = turn_summary.get("correlation") if isinstance(turn_summary.get("correlation"), dict) else {}
        eff = m.get("efficiencyProfile") if isinstance(m.get("efficiencyProfile"), dict) else {}
        prompt_profile = m.get("promptProfile") if isinstance(m.get("promptProfile"), dict) else {}
        compaction = m.get("compaction") if isinstance(m.get("compaction"), dict) else {}
        wire_budget = m.get("wireBudget") if isinstance(m.get("wireBudget"), dict) else {}
        phase_timings = m.get("phaseTimings") if isinstance(m.get("phaseTimings"), dict) else {}
        token_savings = (
            turn_summary.get("tokenSavings")
            if isinstance(turn_summary.get("tokenSavings"), dict)
            else (m.get("tokenSavings") if isinstance(m.get("tokenSavings"), dict) else {})
        )
        compaction_by_purpose = (
            (m.get("usageByPurpose") or {}).get("compaction")
            if isinstance(m.get("usageByPurpose"), dict)
            and isinstance((m.get("usageByPurpose") or {}).get("compaction"), dict)
            else {}
        )

        def value(*keys: str) -> Any:
            return next((obj[k] for obj in (usage, cost, m) for k in keys if obj.get(k) is not None), None)

        def first_from(objs: tuple[dict[str, Any], ...], *keys: str) -> Any:
            for obj in objs:
                for k in keys:
                    if obj.get(k) is not None:
                        return obj.get(k)
            return None

        def opt_sec(sec_val: Any, ms_val: Any) -> float | None:
            if self._is_num(sec_val) and float(sec_val) >= 0:
                return round(float(sec_val), 3)
            if self._is_num(ms_val) and float(ms_val) >= 0:
                return round(float(ms_val) / 1000.0, 3)
            return None

        in_tok = value("inputTokens", "input_tokens")
        out_tok = value("outputTokens", "output_tokens")
        tot_tok = value("totalTokens", "total_tokens")
        if tot_tok is None and in_tok is not None and out_tok is not None:
            tot_tok = int(in_tok) + int(out_tok)
        known_tokens = tot_tok
        if "completeTotalTokens" in m:
            tot_tok = m["completeTotalTokens"]
        elif m.get("totalTokensBasis") == "partial":
            tot_tok = None
        stats = turn_summary.get("cacheStats")
        stats = stats if isinstance(stats, dict) else {}
        if cache_hits is None:
            cache_hits = stats.get("hits", 0)
        if cache_misses is None:
            cache_misses = stats.get("misses", 0)
        amount = value("totalUsd", "total_usd", "costUsd", "cost_usd")
        cache_saved = value("cacheSavedUsd", "cache_saved_usd")
        eff_project_id = str(
            project_id
            or first_from((m, turn_summary, correlation), "projectId", "project_id")
            or ""
        )
        eff_run_id = str(
            run_id
            or first_from((m, correlation, turn_summary), "runId", "run_id", "turnId")
            or ""
        )
        eff_status = str(status or first_from((m, turn_summary), "status") or "")
        eff_protocol = str(protocol or first_from((m, turn_summary), "protocol") or "")
        eff_tool_mode = str(tool_mode or first_from((m, turn_summary), "toolMode", "tool_mode") or "")

        eff_error_code = str(error_code or "")
        if not eff_error_code:
            fallback_err = turn_summary.get("errorCategory")
            if isinstance(fallback_err, str) and fallback_err.strip():
                eff_error_code = fallback_err.strip()

        eff_retries = int(retries or 0)
        if eff_retries == 0:
            extra_rt = first_from((turn_summary, m), "extraModelRoundTrips", "extra_model_round_trips")
            m_req = m.get("modelRequests")
            m_resp = m.get("modelResponses")
            gap = (
                max(0, m_req - m_resp)
                if self._is_nonneg_int(m_req) and self._is_nonneg_int(m_resp)
                else 0
            )
            if self._is_nonneg_int(extra_rt):
                eff_retries = max(extra_rt, gap)
            else:
                eff_retries = gap

        first_user_visible_sec = first_user_visible_seconds(m)
        first_write_sec = opt_sec(
            first_from((m, eff, turn_summary, phase_timings), "firstWriteSec"),
            first_from((turn_summary, eff, m), "firstWriteMs"),
        )
        prompt_chars_avg_raw = first_from(
            (prompt_profile, m, eff),
            "promptCharsAvg",
            "avgPromptChars",
            "avgChars",
        )
        prompt_chars_avg = (
            round(float(prompt_chars_avg_raw), 1)
            if self._is_num(prompt_chars_avg_raw) and float(prompt_chars_avg_raw) >= 0
            else None
        )
        compaction_tokens_raw = first_from(
            (compaction, m, compaction_by_purpose),
            "compactionTokens",
            "totalTokens",
            "tokens",
        )
        compaction_tokens = (
            int(compaction_tokens_raw)
            if self._is_nonneg_int(compaction_tokens_raw)
            else None
        )
        compaction_requests_raw = first_from(
            (compaction, m, compaction_by_purpose),
            "compactionRequests",
            "requests",
        )
        compaction_requests = (
            int(compaction_requests_raw)
            if self._is_nonneg_int(compaction_requests_raw)
            else None
        )
        micro_saved_raw = first_from(
            (token_savings, compaction, eff, m, turn_summary),
            "microCompactedSavedChars",
        )
        micro_saved_chars = (
            int(micro_saved_raw)
            if self._is_nonneg_int(micro_saved_raw)
            else None
        )
        wire_est_raw = first_from(
            (wire_budget, m, eff, prompt_profile),
            "wireEstimatedTokens",
            "estimatedTokens",
        )
        wire_est_tokens = (
            int(wire_est_raw)
            if self._is_nonneg_int(wire_est_raw)
            else None
        )

        transport = m.get("transportStats")
        if not isinstance(transport, dict):
            transport = {}
        reuse = transport.get("reuseByDecision")
        row = {
            "outboundPrefixMatchRatio": prompt_profile.get("outboundPrefixMatchRatio"),
            "warmPoolHit": transport.get("warmPoolHit"),
            "crossTurnReused": transport.get("crossTurnReused"),
            "reuseByDecision": {k: reuse[k] for k in ("readonly", "host_call", "cross_turn")
                                if isinstance(reuse, dict) and self._is_nonneg_int(reuse.get(k))},
            "ts": round(time.time(), 3), "sessionId": str(session_id or ""),
            "projectId": eff_project_id, "runId": eff_run_id, "status": eff_status,
            "protocol": eff_protocol, "toolMode": eff_tool_mode,
            "provider": str(m.get("provider") or ""), "model": str(m.get("model") or ""),
            "lane": str(m.get("lane") or ""),
            "durationSec": round(float(m.get("durationSec") or m.get("duration_sec") or 0.0), 3),
            "ttftSec": m.get("ttftSec"), "inputTokens": in_tok, "outputTokens": out_tok,
            "totalTokens": tot_tok, "knownTokens": known_tokens,
            "costUsd": round(float(amount), 6) if self._is_num(amount) else None,
            "cacheSavedUsd": round(float(cache_saved), 6) if self._is_num(cache_saved) else None,
            "firstUserVisibleSec": first_user_visible_sec,
            "firstWriteSec": first_write_sec,
            "promptCharsAvg": prompt_chars_avg,
            "compactionTokens": compaction_tokens,
            "compactionRequests": compaction_requests,
            "microCompactedSavedChars": micro_saved_chars,
            "wireEstimatedTokens": wire_est_tokens,
            **{k: m.get(k) for k in ("requestedModel", "effectiveModel", "reportedModel",
                                     "requestedEffort", "effectiveEffort", "modelRequests",
                                     "modelResponses", "usageReports", "outerCliCalls", "innerLlmCalls",
                                     "reportedTotalTokens", "processedTokens", "totalTokensBasis", "costStatus",
                                     "usageByPurpose", "completeTotalTokens",
                                     "cacheReadTokens", "cacheReadStatus", "cacheHitPct", "cacheHitRate", "cacheWriteTokens",
                                     "uncachedInputTokens", "thinkingTokens")},
            "toolCalls": int(tool_calls or 0), "cacheHits": int(cache_hits or 0), "cacheMisses": int(cache_misses or 0),
            "retries": eff_retries, "errorCode": eff_error_code, "policyVersion": int(policy_version),
        }
        line = json.dumps(row, ensure_ascii=False) + "\n"
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line)
                    fh.flush()
                if self.path.stat().st_size > self.max_rows * 260:
                    self._rotate_if_needed()
        except Exception:
            pass
        return row

    def _rotate_if_needed(self) -> None:
        with self._lock:
            if not self.path.is_file():
                return
            lines = [ln for ln in self.path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
            if len(lines) > self.max_rows:
                keep = lines[-self.max_rows:]
                tmp = self.path.with_name(f".{self.path.name}.{threading.get_ident()}.tmp")
                tmp.write_text("\n".join(keep) + "\n", encoding="utf-8")
                tmp.replace(self.path)

    def list_recent(
        self, limit: int = 50, *, project_id: str = "", session_id: str = ""
    ) -> list[dict[str, Any]]:
        with self._lock:
            if not self.path.is_file():
                return []
            raw_lines = self.path.read_text(encoding="utf-8", errors="ignore").splitlines()
        pid_filter = str(project_id or "")
        sid_filter = str(session_id or "")
        rows: list[dict[str, Any]] = []
        for line in raw_lines:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            if not isinstance(row, dict):
                continue
            if pid_filter and str(row.get("projectId") or "") != pid_filter:
                continue
            if sid_filter and str(row.get("sessionId") or "") != sid_filter:
                continue
            rows.append(row)
        return list(reversed(rows[-max(1, min(limit, 500)):]))

    def summarize(
        self, limit: int = 100, *, project_id: str = "", session_id: str = ""
    ) -> dict[str, Any]:
        rows = self.list_recent(limit=limit, project_id=project_id, session_id=session_id)
        if not rows:
            return {
                "turnCount": 0, "avgDurationSec": 0.0, "totalTokens": 0, "avgTokensPerTurn": 0,
                "totalCostUsd": 0.0, "turnsWithUsage": 0, "turnsWithCost": 0,
                "cacheHits": 0, "cacheMisses": 0, "cacheHitRate": 0.0,
                "modelCacheHitPct": None, "toolCacheHitRate": None,
                "totalRetries": 0, "errorCount": 0, "byModel": {},
                "knownTotalTokens": 0, "knownAvgTokensPerTurn": None,
                "knownInputTokens": 0, "knownOutputTokens": 0,
                "knownCacheReadTokens": 0, "knownCacheWriteTokens": 0, "knownThinkingTokens": 0,
                "knownTotalCostUsd": 0.0, "knownCacheSavedUsd": 0.0,
                "knownModelCacheHitPct": None,
                "usageCoveragePct": 0.0, "costCoveragePct": 0.0,
                "compactionTotalTokens": 0, "avgFirstUserVisibleSec": None,
                "byProvider": {},
            }
        n = len(rows)
        tot_dur = sum(float(r.get("durationSec") or 0.0) for r in rows)
        # Older ledgers may have saved a partial subtotal as the whole turn.
        rows = [dict(r, totalTokens=None) if r.get("totalTokensBasis") == "partial"
                and r.get("completeTotalTokens") is None else r for r in rows]
        token_rows = [r for r in rows if r.get("totalTokens") is not None]
        cost_rows = [r for r in rows if r.get("costUsd") is not None]
        tot_tok = sum(int(r["totalTokens"]) for r in token_rows)
        tot_cost = sum(float(r.get("costUsd") or 0.0) for r in rows)
        hits = sum(int(r.get("cacheHits") or 0) for r in rows)
        misses = sum(int(r.get("cacheMisses") or 0) for r in rows)
        # Tool memoization and model prefix caching have different denominators.
        model_cache_pct = None
        if all(r.get("cacheHitPct") is not None and r.get("cacheReadTokens") is not None
               and r.get("inputTokens") is not None for r in rows):
            inputs = sum(r["inputTokens"] for r in rows)
            if inputs:
                model_cache_pct = round(100 * sum(r["cacheReadTokens"] for r in rows) / inputs, 1)

        def _row_known_tokens(r: dict[str, Any]) -> int | None:
            val = r.get("totalTokens") if r.get("totalTokens") is not None else r.get("knownTokens")
            return int(val) if self._is_num(val) else None

        def _sum_known_int(field: str) -> int:
            return sum(int(r[field]) for r in rows if self._is_num(r.get(field)))

        known_total_tokens = sum(t for t in (_row_known_tokens(r) for r in rows) if t is not None)
        known_avg_tokens = int(round(tot_tok / len(token_rows))) if token_rows else None
        known_total_cost = round(sum(float(r["costUsd"]) for r in cost_rows if self._is_num(r.get("costUsd"))), 6)
        known_cache_saved = round(
            sum(float(r["cacheSavedUsd"]) for r in rows if self._is_num(r.get("cacheSavedUsd"))), 6
        )
        known_cache_rows = [
            r for r in rows
            if self._is_num(r.get("cacheReadTokens"))
            and self._is_num(r.get("inputTokens"))
            and float(r["inputTokens"]) > 0
        ]
        known_cache_in_sum = sum(float(r["inputTokens"]) for r in known_cache_rows)
        known_model_cache_pct = (
            round(100.0 * sum(float(r["cacheReadTokens"]) for r in known_cache_rows) / known_cache_in_sum, 1)
            if known_cache_in_sum > 0
            else None
        )
        fuv_vals = [float(r["firstUserVisibleSec"]) for r in rows if self._is_num(r.get("firstUserVisibleSec"))]
        avg_fuv = round(sum(fuv_vals) / len(fuv_vals), 3) if fuv_vals else None

        retries = sum(int(r.get("retries") or 0) for r in rows)
        errs = sum(1 for r in rows if r.get("errorCode"))
        by_model: dict[str, dict[str, Any]] = {}
        bm_meta: dict[str, dict[str, float]] = {}
        by_provider: dict[str, dict[str, Any]] = {}
        for r in rows:
            mk = str(r.get("model") or "unknown")
            bm = by_model.setdefault(
                mk,
                {
                    "turns": 0,
                    "tokens": 0,
                    "costUsd": 0.0,
                    "knownTokens": 0,
                    "knownCostUsd": 0.0,
                    "knownCacheHitPct": None,
                    "avgDurationSec": 0.0,
                },
            )
            meta = bm_meta.setdefault(mk, {"durSum": 0.0, "cacheRead": 0.0, "cacheIn": 0.0})
            bm["turns"] += 1
            meta["durSum"] += float(r.get("durationSec") or 0.0)
            for key, field in (("tokens", "totalTokens"), ("costUsd", "costUsd")):
                if r.get(field) is None or bm[key] is None:
                    bm[key] = None
                else:
                    bm[key] = round(bm[key] + r[field], 6)
            rkt = _row_known_tokens(r)
            if rkt is not None:
                bm["knownTokens"] += rkt
            if self._is_num(r.get("costUsd")):
                bm["knownCostUsd"] = round(bm["knownCostUsd"] + float(r["costUsd"]), 6)
            if (
                self._is_num(r.get("cacheReadTokens"))
                and self._is_num(r.get("inputTokens"))
                and float(r["inputTokens"]) > 0
            ):
                meta["cacheRead"] += float(r["cacheReadTokens"])
                meta["cacheIn"] += float(r["inputTokens"])

            pk = str(r.get("provider") or "unknown")
            bp = by_provider.setdefault(
                pk, {"turns": 0, "knownTokens": 0, "knownCostUsd": 0.0, "errorCount": 0}
            )
            bp["turns"] += 1
            if rkt is not None:
                bp["knownTokens"] += rkt
            if self._is_num(r.get("costUsd")):
                bp["knownCostUsd"] = round(bp["knownCostUsd"] + float(r["costUsd"]), 6)
            if r.get("errorCode"):
                bp["errorCount"] += 1

        for mk, bm in by_model.items():
            meta = bm_meta[mk]
            bm["avgDurationSec"] = round(meta["durSum"] / bm["turns"], 3) if bm["turns"] else 0.0
            bm["knownCacheHitPct"] = (
                round(100.0 * meta["cacheRead"] / meta["cacheIn"], 1)
                if meta["cacheIn"] > 0
                else None
            )

        return {
            "turnCount": n, "avgDurationSec": round(tot_dur / n, 3),
            "totalTokens": tot_tok if len(token_rows) == n else None,
            "avgTokensPerTurn": int(round(tot_tok / n)) if len(token_rows) == n else None,
            "totalCostUsd": round(tot_cost, 6) if len(cost_rows) == n else None,
            "turnsWithUsage": len(token_rows), "turnsWithCost": len(cost_rows), "cacheHits": hits, "cacheMisses": misses,
            "modelCacheHitPct": model_cache_pct,
            "toolCacheHitRate": round(hits / (hits + misses), 4) if hits + misses else None,
            "cacheHitRate": round(hits / (hits + misses), 4) if (hits + misses) > 0 else 0.0,
            "totalRetries": retries, "errorCount": errs, "byModel": by_model,
            "knownTotalTokens": known_total_tokens,
            "knownAvgTokensPerTurn": known_avg_tokens,
            "knownInputTokens": _sum_known_int("inputTokens"),
            "knownOutputTokens": _sum_known_int("outputTokens"),
            "knownCacheReadTokens": _sum_known_int("cacheReadTokens"),
            "knownCacheWriteTokens": _sum_known_int("cacheWriteTokens"),
            "knownThinkingTokens": _sum_known_int("thinkingTokens"),
            "knownTotalCostUsd": known_total_cost,
            "knownCacheSavedUsd": known_cache_saved,
            "knownModelCacheHitPct": known_model_cache_pct,
            "usageCoveragePct": round(100.0 * len(token_rows) / n, 1),
            "costCoveragePct": round(100.0 * len(cost_rows) / n, 1),
            "compactionTotalTokens": _sum_known_int("compactionTokens"),
            "avgFirstUserVisibleSec": avg_fuv,
            "byProvider": by_provider,
        }
