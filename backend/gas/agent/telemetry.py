"""Turn telemetry, token/cache accounting, and API-equivalent USD cost estimation (aligned with Antigravity Powertools)."""

from __future__ import annotations

import json
from pathlib import Path
import re
import time
from typing import Any

# Standard list pricing (USD per 1M tokens). Output rate includes thinking/reasoning tokens.
_BUILTIN_RATES: list[dict[str, Any]] = [
    # Antigravity / Gemini 4 family (aligned with agy-powertools/lib/pricing.mjs)
    {"model": "gemini-4-carbon", "input": 4.0, "cache": 0.20, "output": 20.0},
    {"model": "gemini-4-argon", "input": 4.0, "cache": 0.20, "output": 20.0},
    {"model": "gemini-4-neon", "input": 3.0, "cache": 0.15, "output": 15.0},
    {"model": "gemini-4-hydrogen", "input": 1.5, "cache": 0.075, "output": 7.5},
    # Gemini 3 / 2.5 / 2.0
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
    return isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0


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


def _resolve_usage_source(raw_usage: dict[str, Any] | None, source: str = "generic") -> str:
    u = raw_usage if isinstance(raw_usage, dict) else {}
    if source == "gemini_api" or "promptTokenCount" in u:
        return "gemini"
    if source in ("cli_claude", "anthropic") or "cache_read_input_tokens" in u or "cache_creation_input_tokens" in u:
        return "anthropic"
    return str(source or "generic")


def inspect_usage_field_status(raw_usage: dict[str, Any] | None, *, source: str = "generic") -> dict[str, str]:
    """Classify each normalized usage field as 'known' (including explicit 0) or 'unknown' (absent/None)."""
    u = raw_usage if isinstance(raw_usage, dict) else {}
    if not u:
        return {
            "promptTokens": "unknown",
            "completionTokens": "unknown",
            "cachedTokens": "unknown",
            "invisibleTokens": "unknown",
            "cacheWriteTokens": "unknown",
            "totalTokens": "unknown",
        }
    src = _resolve_usage_source(u, source)
    if src == "cli_agy":
        p_ok = _first_present_num(u, "input_tokens") is not None
        c_ok = _first_present_num(u, "cache_read_tokens") is not None
        cw_ok = _first_present_num(u, "cache_write_tokens", "cache_creation_input_tokens") is not None
        out_ok = _first_present_num(u, "output_tokens") is not None
        inv_ok = _first_present_num(u, "thinking_tokens") is not None
        tot_ok = _first_present_num(u, "total_tokens") is not None or (p_ok and out_ok)
    elif src == "cli_codex":
        p_ok = _first_present_num(u, "input_tokens") is not None
        c_ok = _first_present_num(u, "cached_input_tokens", "cache_read_tokens") is not None
        cw_ok = _first_present_num(u, "cache_write_tokens") is not None
        out_ok = _first_present_num(u, "output_tokens") is not None
        inv_ok = _first_present_num(u, "reasoning_output_tokens", "thinking_tokens") is not None
        tot_ok = _first_present_num(u, "total_tokens") is not None or (p_ok and out_ok)
    elif src == "anthropic":
        out_details = u.get("output_tokens_details") if isinstance(u.get("output_tokens_details"), dict) else {}
        p_ok = _first_present_num(u, "input_tokens") is not None
        c_ok = _first_present_num(u, "cache_read_input_tokens", "cache_read_tokens") is not None
        cw_ok = _first_present_num(u, "cache_creation_input_tokens", "cache_write_tokens") is not None
        out_ok = _first_present_num(u, "output_tokens") is not None
        inv_ok = (_first_present_num(u, "thinking_tokens") is not None) or (_first_present_num(out_details, "thinking_tokens") is not None)
        tot_ok = _first_present_num(u, "total_tokens") is not None or (p_ok and out_ok)
    elif src == "cli_gemini":
        p_ok = _first_present_num(u, "input_tokens", "prompt_tokens", "input") is not None
        c_ok = _first_present_num(u, "cached", "cached_tokens", "cache_read_tokens") is not None
        cw_ok = _first_present_num(u, "cache_write_tokens") is not None
        out_ok = _first_present_num(u, "output_tokens", "completion_tokens", "output") is not None
        inv_ok = _first_present_num(u, "thoughts", "thinking_tokens") is not None
        tot_ok = _first_present_num(u, "total_tokens") is not None or (p_ok and out_ok)
    elif src == "gemini":
        p_ok = _first_present_num(u, "promptTokenCount") is not None
        c_ok = _first_present_num(u, "cachedContentTokenCount") is not None
        cw_ok = False
        out_ok = _first_present_num(u, "candidatesTokenCount") is not None
        inv_ok = _first_present_num(u, "thoughtsTokenCount") is not None
        tot_ok = _first_present_num(u, "totalTokenCount") is not None or (p_ok and out_ok)
    else:
        prompt_details = u.get("prompt_tokens_details") or u.get("input_tokens_details") or {}
        comp_details = u.get("completion_tokens_details") or u.get("output_tokens_details") or {}
        pd = prompt_details if isinstance(prompt_details, dict) else {}
        cd = comp_details if isinstance(comp_details, dict) else {}
        p_ok = _first_present_num(u, "prompt_tokens", "input_tokens") is not None
        c_ok = (_first_present_num(pd, "cached_tokens") is not None) or (_first_present_num(u, "cache_read_tokens", "cached_tokens", "cached_input_tokens") is not None)
        cw_ok = (_first_present_num(pd, "cache_write_tokens") is not None) or (_first_present_num(u, "cache_write_tokens") is not None)
        out_ok = _first_present_num(u, "completion_tokens", "output_tokens") is not None
        inv_ok = (_first_present_num(cd, "reasoning_tokens", "thinking_tokens") is not None) or (_first_present_num(u, "thinking_tokens", "reasoning_tokens", "reasoning_output_tokens") is not None)
        tot_ok = _first_present_num(u, "total_tokens") is not None or (p_ok and out_ok)
    return {
        "promptTokens": "known" if p_ok else "unknown",
        "completionTokens": "known" if out_ok else "unknown",
        "cachedTokens": "known" if c_ok else "unknown",
        "invisibleTokens": "known" if inv_ok else "unknown",
        "cacheWriteTokens": "known" if cw_ok else "unknown",
        "totalTokens": "known" if tot_ok else "unknown",
    }


def normalize_usage_optional(raw_usage: dict[str, Any] | None, *, source: str = "generic") -> dict[str, int | None]:
    """Normalize usage while preserving None for unknown fields and 0 for explicitly reported zero."""
    status = inspect_usage_field_status(raw_usage, source=source)
    norm = normalize_usage(raw_usage, source=source)
    return {
        "uncachedInputTokens": norm["uncachedInputTokens"] if status["promptTokens"] == "known" else None,
        "cacheReadTokens": norm["cacheReadTokens"] if status["cachedTokens"] == "known" else None,
        "cacheWriteTokens": norm["cacheWriteTokens"] if status["cacheWriteTokens"] == "known" else None,
        "inputTokens": norm["inputTokens"] if status["promptTokens"] == "known" else None,
        "outputTokens": norm["outputTokens"] if status["completionTokens"] == "known" else None,
        "thinkingTokens": norm["thinkingTokens"] if status["invisibleTokens"] == "known" else None,
        "totalTokens": norm["totalTokens"] if status["totalTokens"] == "known" else None,
    }


def normalize_usage(raw_usage: dict[str, Any] | None, *, source: str = "generic") -> dict[str, int]:
    """Normalize heterogeneous CLI/API usage dicts into unified token counters."""
    u = raw_usage if isinstance(raw_usage, dict) else {}
    if not u:
        return {
            "uncachedInputTokens": 0,
            "cacheReadTokens": 0,
            "cacheWriteTokens": 0,
            "inputTokens": 0,
            "outputTokens": 0,
            "thinkingTokens": 0,
            "totalTokens": 0,
        }

    def _int(val: Any) -> int:
        try:
            return max(0, int(val or 0))
        except (TypeError, ValueError):
            return 0

    if source == "cli_agy":
        # agy reports input_tokens as uncached input and cache_read_tokens separately; output_tokens includes thinking.
        uncached = _int(u.get("input_tokens"))
        cache_read = _int(u.get("cache_read_tokens"))
        cache_write = _int(u.get("cache_write_tokens") or u.get("cache_creation_input_tokens"))
        out = _int(u.get("output_tokens"))
        thinking = _int(u.get("thinking_tokens"))
        total_in = uncached + cache_read + cache_write
        return {
            "uncachedInputTokens": uncached,
            "cacheReadTokens": cache_read,
            "cacheWriteTokens": cache_write,
            "inputTokens": total_in,
            "outputTokens": out,
            "thinkingTokens": thinking,
            "totalTokens": total_in + out,
        }

    if source == "cli_codex":
        # Codex CLI reports input_tokens inclusive of cached_input_tokens
        total_in = _int(u.get("input_tokens"))
        cache_read = min(total_in, _int(u.get("cached_input_tokens") or u.get("cache_read_tokens")))
        uncached = max(0, total_in - cache_read)
        out = _int(u.get("output_tokens"))
        thinking = _int(u.get("reasoning_output_tokens") or u.get("thinking_tokens"))
        return {
            "uncachedInputTokens": uncached,
            "cacheReadTokens": cache_read,
            "cacheWriteTokens": 0,
            "inputTokens": total_in,
            "outputTokens": out,
            "thinkingTokens": thinking,
            "totalTokens": total_in + out,
        }

    if source in ("cli_claude", "anthropic"):
        uncached = _int(u.get("input_tokens"))
        cache_read = _int(u.get("cache_read_input_tokens") or u.get("cache_read_tokens"))
        cache_write = _int(u.get("cache_creation_input_tokens") or u.get("cache_write_tokens"))
        out = _int(u.get("output_tokens"))
        out_details = u.get("output_tokens_details") if isinstance(u.get("output_tokens_details"), dict) else {}
        thinking = _int(u.get("thinking_tokens") or out_details.get("thinking_tokens"))
        total_in = uncached + cache_read + cache_write
        return {
            "uncachedInputTokens": uncached,
            "cacheReadTokens": cache_read,
            "cacheWriteTokens": cache_write,
            "inputTokens": total_in,
            "outputTokens": out,
            "thinkingTokens": thinking,
            "totalTokens": total_in + out,
        }

    if source == "cli_gemini":
        total_in = _int(u.get("input_tokens") or u.get("prompt_tokens") or u.get("input"))
        cache_read = min(total_in, _int(u.get("cached") or u.get("cached_tokens") or u.get("cache_read_tokens")))
        uncached = max(0, total_in - cache_read)
        out = _int(u.get("output_tokens") or u.get("completion_tokens") or u.get("output"))
        thinking = _int(u.get("thoughts") or u.get("thinking_tokens"))
        return {
            "uncachedInputTokens": uncached,
            "cacheReadTokens": cache_read,
            "cacheWriteTokens": 0,
            "inputTokens": total_in,
            "outputTokens": out,
            "thinkingTokens": thinking,
            "totalTokens": total_in + out,
        }

    if source == "gemini":
        # Gemini usageMetadata: promptTokenCount includes cachedContentTokenCount; candidatesTokenCount excludes thoughtsTokenCount
        total_in = _int(u.get("promptTokenCount"))
        cache_read = min(total_in, _int(u.get("cachedContentTokenCount")))
        uncached = max(0, total_in - cache_read)
        cand = _int(u.get("candidatesTokenCount"))
        thinking = _int(u.get("thoughtsTokenCount"))
        out = cand + thinking
        return {
            "uncachedInputTokens": uncached,
            "cacheReadTokens": cache_read,
            "cacheWriteTokens": 0,
            "inputTokens": total_in,
            "outputTokens": out,
            "thinkingTokens": thinking,
            "totalTokens": total_in + out,
        }

    # OpenAI Chat / Responses API / generic
    prompt_details = u.get("prompt_tokens_details") or u.get("input_tokens_details") or {}
    comp_details = u.get("completion_tokens_details") or u.get("output_tokens_details") or {}
    total_in = _int(u.get("prompt_tokens") if "prompt_tokens" in u else u.get("input_tokens"))
    cache_read = min(
        total_in,
        _int(
            (prompt_details.get("cached_tokens") if isinstance(prompt_details, dict) else 0)
            or u.get("cache_read_tokens")
            or u.get("cached_tokens")
        ),
    )
    cache_write = _int(
        (prompt_details.get("cache_write_tokens") if isinstance(prompt_details, dict) else 0)
        or u.get("cache_write_tokens")
    )
    uncached = max(0, total_in - cache_read - cache_write)
    out = _int(u.get("completion_tokens") if "completion_tokens" in u else u.get("output_tokens"))
    thinking = _int(
        (comp_details.get("reasoning_tokens") if isinstance(comp_details, dict) else 0)
        or (comp_details.get("thinking_tokens") if isinstance(comp_details, dict) else 0)
        or u.get("thinking_tokens")
    )
    return {
        "uncachedInputTokens": uncached,
        "cacheReadTokens": cache_read,
        "cacheWriteTokens": cache_write,
        "inputTokens": total_in,
        "outputTokens": out,
        "thinkingTokens": thinking,
        "totalTokens": total_in + out,
    }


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

    def add_cli_result(self, result: dict[str, Any]) -> None:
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
                    att.get("usage"), source=result.get("usage_source") or self.provider,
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
            result.get("usage"), source=result.get("usage_source") or self.provider,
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
        provider_request_id: str | None = None,
    ) -> None:
        """One adapter outcome per call. Token availability is independent of success."""
        raw = raw_usage if isinstance(raw_usage, dict) else {}
        if source == "gemini_api" or "promptTokenCount" in raw:
            source = "gemini"
        elif "cache_read_input_tokens" in raw or "cache_creation_input_tokens" in raw:
            source = "anthropic"
        if model:
            self.set_model(model)
        norm = normalize_usage(raw, source=source)
        field_status = inspect_usage_field_status(raw, source=source)
        self._field_statuses.append(field_status)
        if field_status["cachedTokens"] == "known":
            self._cache_read_has_known = True
            self._cache_read_known_sum += norm["cacheReadTokens"]
        # Providers may explicitly report zero. Empty or unrelated stats are unknown.
        has_usage = any(
            isinstance(raw.get(key), (int, float)) and not isinstance(raw[key], bool) and raw[key] >= 0
            for key in ("input_tokens", "output_tokens", "prompt_tokens", "completion_tokens",
                        "total_tokens", "promptTokenCount", "candidatesTokenCount", "totalTokenCount",
                        "thinking_tokens", "thoughtsTokenCount", "input", "output")
        )
        total = raw.get("total_tokens", raw.get("totalTokenCount"))
        if isinstance(total, int) and total >= 0:
            norm["totalTokens"] = total
        self.llm_calls += 1
        self.attempts.append({
            "attemptId": attempt_id, "providerRequestId": provider_request_id,
            "requestedModel": self.requested_model or None, "effectiveModel": model or None,
            "reportedModel": reported_model or None, "requestedEffort": self.effort or None,
            "effectiveEffort": effective_effort or None, "cliProcessStarted": cli_process_started,
            "innerLlmCalls": inner_llm_calls, "responded": responded,
            "usage": norm if has_usage else None,
            "usageFieldStatus": dict(field_status),
            "cacheReadStatus": field_status["cachedTokens"],
        })
        if not has_usage:
            return
        self.usage_reports += 1
        self.total_tokens += norm["totalTokens"]
        self.uncached_in += norm["uncachedInputTokens"]
        self.cache_read += norm["cacheReadTokens"]
        self.cache_write += norm["cacheWriteTokens"]
        self.output += norm["outputTokens"]
        self.thinking += norm["thinkingTokens"]
        if norm["totalTokens"] != norm["inputTokens"] + norm["outputTokens"]:
            self._unpriced = True
        else:
            call_model = (reported_model or model or self.requested_model or "").strip()
            c = estimate_cost_usd(call_model, norm)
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
        total_in = self.uncached_in + self.cache_read + self.cache_write
        total_tok = self.total_tokens
        usage_field_status = {
            k: _aggregate_field_status([s[k] for s in self._field_statuses])
            for k in ("promptTokens", "completionTokens", "cachedTokens", "invisibleTokens", "cacheWriteTokens")
        }
        cache_read_status = usage_field_status["cachedTokens"]
        cache_hit_pct = (
            round((self.cache_read / total_in) * 100.0, 1)
            if (total_in > 0 and cache_read_status in ("known", "partial"))
            else None
        )
        usage_dict: dict[str, int | None] = {
            "uncachedInputTokens": self.uncached_in,
            "cacheReadTokens": self.cache_read,
            "cacheWriteTokens": self.cache_write,
            "inputTokens": total_in,
            "outputTokens": self.output,
            "thinkingTokens": self.thinking,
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
        last = self.attempts[-1] if self.attempts else {}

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
            "llmCalls": self.llm_calls,
            "modelRequests": self.llm_calls,
            "modelResponses": sum(row["responded"] for row in self.attempts),
            "usageReports": self.usage_reports,
            "outerCliCalls": count_known("cliProcessStarted"),
            "innerLlmCalls": count_known("innerLlmCalls"),
            "usage": usage_dict if self.usage_reports else None,
            **usage_dict,
            "usageFieldStatus": usage_field_status,
            "cacheFieldStatus": cache_read_status,
            "cacheReadStatus": cache_read_status,
            "cacheReadTokensKnown": self._cache_read_known_sum if self._cache_read_has_known else None,
            "cacheHitPct": cache_hit_pct,
            "costUsd": cost_info["costUsd"],
            "cacheSavedUsd": cost_info["cacheSavedUsd"],
            "pricingMatched": cost_info["pricingMatched"],
            "pricingRate": cost_info["rate"],
        }


class AgentUsageLedger:
    """Append-only local JSONL ledger recording per-turn latency, tokens, cost, cache hits & retries."""

    def __init__(self, data_dir: Path, max_rows: int = 5000) -> None:
        self.path = Path(data_dir) / "agent_usage_ledger.jsonl"
        self.max_rows = max(100, int(max_rows))

    def record_turn(
        self, metrics: dict[str, Any] | None, *, session_id: str = "",
        tool_calls: int = 0, cache_hits: int = 0, cache_misses: int = 0,
        retries: int = 0, error_code: str = "", policy_version: int = 1,
    ) -> dict[str, Any]:
        m = metrics if isinstance(metrics, dict) else {}
        usage = m.get("usage") if isinstance(m.get("usage"), dict) else {}
        cost = m.get("cost") if isinstance(m.get("cost"), dict) else {}

        def value(*keys: str) -> Any:
            return next((obj[k] for obj in (usage, cost, m) for k in keys if obj.get(k) is not None), None)

        in_tok = value("inputTokens", "input_tokens")
        out_tok = value("outputTokens", "output_tokens")
        tot_tok = value("totalTokens", "total_tokens")
        if tot_tok is None and in_tok is not None and out_tok is not None:
            tot_tok = int(in_tok) + int(out_tok)
        amount = value("totalUsd", "total_usd", "costUsd", "cost_usd")
        row = {
            "ts": round(time.time(), 3), "sessionId": str(session_id or ""),
            "provider": str(m.get("provider") or ""), "model": str(m.get("model") or ""),
            "lane": str(m.get("lane") or ""),
            "durationSec": round(float(m.get("durationSec") or m.get("duration_sec") or 0.0), 3),
            "ttftSec": m.get("ttftSec"), "inputTokens": in_tok, "outputTokens": out_tok,
            "totalTokens": tot_tok,
            "costUsd": round(float(amount), 6) if amount is not None else None,
            **{k: m.get(k) for k in ("requestedModel", "effectiveModel", "reportedModel",
                                     "requestedEffort", "effectiveEffort", "modelRequests",
                                     "modelResponses", "usageReports", "outerCliCalls", "innerLlmCalls")},
            "toolCalls": int(tool_calls), "cacheHits": int(cache_hits), "cacheMisses": int(cache_misses),
            "retries": int(retries), "errorCode": str(error_code or ""), "policyVersion": int(policy_version),
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            if self.path.stat().st_size > self.max_rows * 260:
                self._rotate_if_needed()
        except Exception:
            pass
        return row

    def _rotate_if_needed(self) -> None:
        if not self.path.is_file():
            return
        lines = [ln for ln in self.path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip()]
        if len(lines) > self.max_rows:
            keep = lines[-self.max_rows:]
            tmp = self.path.with_suffix(".jsonl.tmp")
            tmp.write_text("\n".join(keep) + "\n", encoding="utf-8")
            tmp.replace(self.path)

    def list_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        rows: list[dict[str, Any]] = []
        for line in self.path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
        return list(reversed(rows[-max(1, min(limit, 500)):]))

    def summarize(self, limit: int = 100) -> dict[str, Any]:
        rows = self.list_recent(limit=limit)
        if not rows:
            return {
                "turnCount": 0, "avgDurationSec": 0.0, "totalTokens": 0, "avgTokensPerTurn": 0,
                "totalCostUsd": 0.0, "cacheHits": 0, "cacheMisses": 0, "cacheHitRate": 0.0,
                "totalRetries": 0, "errorCount": 0, "byModel": {},
            }
        n = len(rows)
        tot_dur = sum(float(r.get("durationSec") or 0.0) for r in rows)
        token_rows = [r for r in rows if r.get("totalTokens") is not None]
        cost_rows = [r for r in rows if r.get("costUsd") is not None]
        tot_tok = sum(int(r["totalTokens"]) for r in token_rows)
        tot_cost = sum(float(r.get("costUsd") or 0.0) for r in rows)
        hits = sum(int(r.get("cacheHits") or 0) for r in rows)
        misses = sum(int(r.get("cacheMisses") or 0) for r in rows)
        retries = sum(int(r.get("retries") or 0) for r in rows)
        errs = sum(1 for r in rows if r.get("errorCode"))
        by_model: dict[str, dict[str, Any]] = {}
        for r in rows:
            mk = str(r.get("model") or "unknown")
            bm = by_model.setdefault(mk, {"turns": 0, "tokens": 0, "costUsd": 0.0})
            bm["turns"] += 1
            for key, field in (("tokens", "totalTokens"), ("costUsd", "costUsd")):
                if r.get(field) is None or bm[key] is None:
                    bm[key] = None
                else:
                    bm[key] = round(bm[key] + r[field], 6)
        return {
            "turnCount": n, "avgDurationSec": round(tot_dur / n, 3),
            "totalTokens": tot_tok if len(token_rows) == n else None,
            "avgTokensPerTurn": int(round(tot_tok / n)) if len(token_rows) == n else None,
            "totalCostUsd": round(tot_cost, 6) if len(cost_rows) == n else None,
            "turnsWithUsage": len(token_rows), "turnsWithCost": len(cost_rows), "cacheHits": hits, "cacheMisses": misses,
            "cacheHitRate": round(hits / (hits + misses), 4) if (hits + misses) > 0 else 0.0,
            "totalRetries": retries, "errorCount": errs, "byModel": by_model,
        }
