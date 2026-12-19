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
        self._cost_usd_acc = 0.0
        self._cache_saved_acc = 0.0
        self._any_pricing_matched = False
        self._has_per_call_cost = False
        self._last_rate: dict[str, Any] | None = None

    def set_model(self, model: str) -> None:
        if model and model.strip():
            self.model = model.strip()

    def record_ttft(self, sec: float | None) -> None:
        if self.ttft_sec is None and sec is not None and sec >= 0:
            self.ttft_sec = round(float(sec), 2)

    def add_usage(self, raw_usage: dict[str, Any] | None, *, source: str = "generic", model: str = "") -> None:
        if model:
            self.set_model(model)
        norm = normalize_usage(raw_usage, source=source)
        if norm["totalTokens"] > 0 or norm["thinkingTokens"] > 0:
            self.llm_calls += 1
        self.uncached_in += norm["uncachedInputTokens"]
        self.cache_read += norm["cacheReadTokens"]
        self.cache_write += norm["cacheWriteTokens"]
        self.output += norm["outputTokens"]
        self.thinking += norm["thinkingTokens"]
        if norm["totalTokens"] > 0 and self.lane != "micro_direct":
            call_model = (model or self.model or "").strip()
            c = estimate_cost_usd(call_model, norm)
            self._has_per_call_cost = True
            self._cost_usd_acc += float(c.get("costUsd") or 0.0)
            self._cache_saved_acc += float(c.get("cacheSavedUsd") or 0.0)
            if c.get("pricingMatched"):
                self._any_pricing_matched = True
                self._last_rate = c.get("rate")

    def finalize(self, *, duration_sec: float | None = None) -> dict[str, Any]:
        dur = round(duration_sec if duration_sec is not None else (time.perf_counter() - self.t0), 2)
        total_in = self.uncached_in + self.cache_read + self.cache_write
        total_tok = total_in + self.output
        cache_hit_pct = round((self.cache_read / total_in) * 100.0, 1) if total_in > 0 else 0.0
        usage_dict = {
            "uncachedInputTokens": self.uncached_in,
            "cacheReadTokens": self.cache_read,
            "cacheWriteTokens": self.cache_write,
            "inputTokens": total_in,
            "outputTokens": self.output,
            "thinkingTokens": self.thinking,
            "totalTokens": total_tok,
        }
        if self.lane == "micro_direct":
            cost_info = {"costUsd": 0.0, "cacheSavedUsd": 0.0, "pricingMatched": True, "rate": None}
        elif self._has_per_call_cost:
            cost_info = {
                "costUsd": round(self._cost_usd_acc, 6),
                "cacheSavedUsd": round(self._cache_saved_acc, 6),
                "pricingMatched": self._any_pricing_matched,
                "rate": self._last_rate,
            }
        else:
            cost_info = estimate_cost_usd(self.model, usage_dict)
        return {
            "provider": self.provider,
            "model": self.model or self.provider,
            "effort": self.effort,
            "lane": self.lane,
            "durationSec": dur,
            "ttftSec": self.ttft_sec,
            "llmCalls": self.llm_calls,
            **usage_dict,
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
        in_tok = int(usage.get("inputTokens") or usage.get("input_tokens") or m.get("inputTokens") or m.get("input_tokens") or 0)
        out_tok = int(usage.get("outputTokens") or usage.get("output_tokens") or m.get("outputTokens") or m.get("output_tokens") or 0)
        tot_tok = int(usage.get("totalTokens") or usage.get("total_tokens") or m.get("totalTokens") or m.get("total_tokens") or (in_tok + out_tok))
        row = {
            "ts": round(time.time(), 3), "sessionId": str(session_id or ""),
            "provider": str(m.get("provider") or ""), "model": str(m.get("model") or ""),
            "lane": str(m.get("lane") or ""),
            "durationSec": round(float(m.get("durationSec") or m.get("duration_sec") or 0.0), 3),
            "ttftSec": m.get("ttftSec"), "inputTokens": in_tok, "outputTokens": out_tok,
            "totalTokens": tot_tok,
            "costUsd": round(float(cost.get("totalUsd") or cost.get("total_usd") or cost.get("costUsd") or m.get("costUsd") or m.get("cost_usd") or 0.0), 6),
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
        tot_tok = sum(int(r.get("totalTokens") or 0) for r in rows)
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
            bm["tokens"] += int(r.get("totalTokens") or 0)
            bm["costUsd"] = round(bm["costUsd"] + float(r.get("costUsd") or 0.0), 6)
        return {
            "turnCount": n, "avgDurationSec": round(tot_dur / n, 3),
            "totalTokens": tot_tok, "avgTokensPerTurn": int(round(tot_tok / n)),
            "totalCostUsd": round(tot_cost, 6), "cacheHits": hits, "cacheMisses": misses,
            "cacheHitRate": round(hits / (hits + misses), 4) if (hits + misses) > 0 else 0.0,
            "totalRetries": retries, "errorCount": errs, "byModel": by_model,
        }
