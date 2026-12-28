"""Safe Agent Runtime Policy: tiered routing, paired tool pruning, read-only cache & circuit breakers."""
from __future__ import annotations
import copy, json, os, re, time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

# Conservative documented context window caps (tokens) by model family.
# Unknown models ALWAYS fall back to policy.model_window_tokens with
# windowSource="conservative_default" rather than returning None.
CONSERVATIVE_DEFAULT_WINDOW_TOKENS = 64_000
CONSERVATIVE_DEFAULT_TURN_SOFT_BUDGET = 128_000

SPEED_TO_EFFORT: dict[str, str] = {
    "fast": "low",
    "balanced": "medium",
    "quality": "high",
    "deep": "high",
}

_VALID_WIRE_PROTOCOLS: frozenset[str] = frozenset(
    {
        "openai_responses",
        "openai_chat",
        "anthropic_messages",
        "gemini_native",
        "cli_session",
        "json_compat",
    }
)


def resolve_effective_effort(
    *,
    effort_override: str | None = None,
    explicit_effort: str | None = None,
    speed: str | None = None,
    provider_default: str = "medium",
) -> tuple[str, str]:
    """Resolve effective reasoning effort and provenance using strict 4-tier priority:
    effort_override > explicit_effort > speed mapping > provider_default.
    """
    ov = str(effort_override or "").strip().lower()
    if ov:
        return ov, "effort_override"
    ex = str(explicit_effort or "").strip().lower()
    if ex:
        return ex, "explicit_effort"
    sp = str(speed or "").strip().lower()
    if sp and sp in SPEED_TO_EFFORT:
        return SPEED_TO_EFFORT[sp], "speed"
    pd = str(provider_default or "").strip().lower() or "medium"
    return pd, "default"


def resolve_protocol_for_provider(
    provider_id: str,
    *,
    channel_cfg: dict[str, Any] | None = None,
    prefer_native: bool = True,
) -> str:
    """Resolve canonical wire protocol for a provider without guessing permissions from model names."""
    pid = str(provider_id or "").strip().lower()
    ch = channel_cfg if isinstance(channel_cfg, dict) else {}

    explicit_proto = str(ch.get("protocol") or ch.get("wireProtocol") or "").strip().lower()
    if explicit_proto in _VALID_WIRE_PROTOCOLS:
        return explicit_proto

    api_fmt = str(
        ch.get("apiFormat") or ch.get("api_format") or ch.get("wireApi") or ch.get("wire_api") or ""
    ).strip().lower()
    if api_fmt in ("responses", "openai_responses"):
        return "openai_responses" if prefer_native else "json_compat"
    if api_fmt in ("anthropic", "anthropic_messages", "messages", "claude"):
        return "anthropic_messages" if prefer_native else "json_compat"
    if api_fmt in ("gemini", "gemini_native", "google"):
        return "gemini_native" if prefer_native else "json_compat"
    if api_fmt in ("chat", "openai", "openai_chat", "chat_completions"):
        return "openai_chat" if prefer_native else "json_compat"

    if pid.startswith("cli_"):
        return "cli_session"
    if pid in ("gemini_api", "gemini", "google_gemini"):
        return "gemini_native" if prefer_native else "json_compat"
    if pid in ("anthropic_api", "anthropic", "claude_api", "claude"):
        return "anthropic_messages" if prefer_native else "json_compat"
    if pid == "openai_responses":
        return "openai_responses" if prefer_native else "json_compat"
    if pid in ("openai_api", "openai_compat", "openai"):
        return "openai_chat" if prefer_native else "json_compat"

    if pid.startswith(("custom:", "ccswitch:")):
        ch_type = str(ch.get("providerType") or ch.get("provider_type") or ch.get("type") or "").strip().lower()
        base_url = str(ch.get("baseUrl") or ch.get("base_url") or ch.get("url") or "").strip().lower()
        if "anthropic" in ch_type or "anthropic" in base_url:
            return "anthropic_messages" if prefer_native else "json_compat"
        if "gemini" in ch_type or "generativelanguage.googleapis.com" in base_url:
            return "gemini_native" if prefer_native else "json_compat"
        if "responses" in ch_type:
            return "openai_responses" if prefer_native else "json_compat"
        return "openai_chat" if prefer_native else "json_compat"

    return "json_compat"


def resolve_model_binding(
    engine_cfg: dict[str, Any] | None,
    *,
    provider: str | None = None,
    model: str | None = None,
    effort_override: str | None = None,
    speed: str | None = None,
    session_id: str | None = None,
    channel_cfg: dict[str, Any] | None = None,
    account_scope: str | None = None,
    prefer_native: bool = False,
    api_capabilities: dict[str, Any] | None = None,
    explicit_effort: str | None = None,
    provider_default_effort: str = "medium",
) -> tuple[Any, Any]:
    """Resolve immutable `(ModelBinding, ProviderCapabilities)` via R1-A contracts."""
    from .runtime.provider_capabilities import (
        ProviderDiscoveryRequest,
        discover_provider_capabilities,
    )
    from .runtime.provider_contracts import ModelBinding

    eng = dict(engine_cfg) if isinstance(engine_cfg, dict) else {}
    ch = dict(channel_cfg) if isinstance(channel_cfg, dict) else {}
    prov_id = str(provider or eng.get("provider") or "").strip()
    if not ch and prov_id.startswith("custom:"):
        target_id = prov_id.split(":", 1)[1]
        found = next(
            (
                row
                for row in (eng.get("customProviders") or ())
                if isinstance(row, dict) and str(row.get("id") or "") == target_id
            ),
            None,
        )
        if isinstance(found, dict):
            ch = dict(found)

    resolved_model = str(model or "").strip()
    if not resolved_model:
        if eng.get("provider") == prov_id and eng.get("model"):
            resolved_model = str(eng.get("model") or "").strip()
        elif prov_id == "gemini_api":
            resolved_model = str(eng.get("geminiModel") or "").strip()
        elif prov_id == "openai_compat":
            resolved_model = str(eng.get("openaiModel") or "").strip()
        elif ch.get("model"):
            resolved_model = str(ch.get("model") or "").strip()

    raw_explicit_effort = explicit_effort if explicit_effort is not None else eng.get("effort")
    eff, eff_src = resolve_effective_effort(
        effort_override=effort_override,
        explicit_effort=raw_explicit_effort,
        speed=speed,
        provider_default=provider_default_effort,
    )
    norm_speed = str(speed).strip().lower() if speed is not None and str(speed).strip() else None

    protocol = resolve_protocol_for_provider(prov_id, channel_cfg=ch, prefer_native=prefer_native)
    caps = discover_provider_capabilities(
        ProviderDiscoveryRequest(
            provider_id=prov_id,
            model_id=resolved_model,
            protocol=protocol,
            engine_cfg=eng,
            channel_cfg=ch,
            api_capabilities=api_capabilities,
        )
    )
    tool_mode = "native" if (prefer_native and caps.native_tool_calls) else "compat_json"
    binding = ModelBinding(
        provider_id=prov_id,
        model_id=resolved_model,
        protocol=protocol,
        account_scope=str(account_scope).strip() if account_scope is not None and str(account_scope).strip() else None,
        effort=eff,
        session_id=str(session_id).strip() if session_id is not None and str(session_id).strip() else None,
        capability_revision=caps.capability_revision,
        tool_mode=tool_mode,
        speed=norm_speed,
        effort_source=eff_src,
    )
    return binding, caps

_KNOWN_MODEL_WINDOW_RULES: tuple[tuple[str, re.Pattern[str], int], ...] = (
    # Google Gemini families (1M context window)
    ("gemini-4", re.compile(r"(?:^|[/\-_.])gemini[\-_. ]?4\b", re.I), 1_000_000),
    ("gemini-3", re.compile(r"(?:^|[/\-_.])gemini[\-_. ]?3\b", re.I), 1_000_000),
    ("gemini-2.5", re.compile(r"(?:^|[/\-_.])gemini[\-_. ]?2\.5\b", re.I), 1_000_000),
    ("gemini-2.0", re.compile(r"(?:^|[/\-_.])gemini[\-_. ]?2\.0\b", re.I), 1_000_000),
    ("gemini-1.5", re.compile(r"(?:^|[/\-_.])gemini[\-_. ]?1\.5\b", re.I), 1_000_000),
    ("gemini-helium", re.compile(r"\bhelium\b", re.I), 1_000_000),
    ("gemini-neon", re.compile(r"\bneon\b", re.I), 1_000_000),
    ("gemini-flash", re.compile(r"\bgemini\b.*\bflash\b", re.I), 1_000_000),
    ("gemini-pro", re.compile(r"\bgemini\b.*\bpro\b", re.I), 1_000_000),
    # OpenAI GPT-5/6/Astra & reasoning families (conservative lower bounds)
    ("gpt-6-astra", re.compile(r"(?:^|[/\-_.])(?:gpt[\-_. ]?6|astra)\b", re.I), 200_000),
    ("gpt-5", re.compile(r"(?:^|[/\-_.])gpt[\-_. ]?5\b", re.I), 200_000),
    ("gpt-4.1", re.compile(r"(?:^|[/\-_.])gpt[\-_. ]?4\.1\b", re.I), 1_000_000),
    ("gpt-4o", re.compile(r"(?:^|[/\-_.])gpt[\-_. ]?4o\b", re.I), 128_000),
    ("openai-o3-o4", re.compile(r"(?:^|[/\-_.])o[34](?:[\-_.]|$)", re.I), 200_000),
    # Anthropic Claude families
    ("claude", re.compile(r"(?:^|[/\-_.])claude(?:[\-_.]|\s|$)", re.I), 200_000),
    # Common open-weight API families
    ("deepseek", re.compile(r"(?:^|[/\-_.])deepseek(?:[\-_.]|\s|$)", re.I), 64_000),
    ("qwen", re.compile(r"(?:^|[/\-_.])qwen\d*(?:[\-_.]|\s|$)", re.I), 128_000),
)


def resolve_model_window_info(
    model_name: str = "",
    provider: str = "",
    *,
    fallback_tokens: int = CONSERVATIVE_DEFAULT_WINDOW_TOKENS,
) -> dict[str, Any]:
    """Resolve model context window capability with explicit provenance.

    Returns ``{windowTokens, windowSource, matchedFamily, isKnownModel}``.
    Never returns ``None`` for ``windowTokens``; unrecognized models receive
    ``fallback_tokens`` tagged ``windowSource="conservative_default"``.
    """
    m_name = str(model_name or "").strip()
    prov = str(provider or "").strip()
    safe_fallback = _clamp_int(fallback_tokens, 8_000, 2_000_000, CONSERVATIVE_DEFAULT_WINDOW_TOKENS)
    if m_name:
        for family, pattern, cap in _KNOWN_MODEL_WINDOW_RULES:
            if pattern.search(m_name):
                return {
                    "windowTokens": int(cap),
                    "windowSource": "known_model_capability",
                    "matchedFamily": family,
                    "isKnownModel": True,
                    "provider": prov,
                }
    return {
        "windowTokens": safe_fallback,
        "windowSource": "conservative_default",
        "matchedFamily": None,
        "isKnownModel": False,
        "provider": prov,
    }

def _clamp_int(val: Any, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(val)))
    except Exception:
        return default

def _clamp_float(val: Any, lo: float, hi: float, default: float) -> float:
    try:
        return max(lo, min(hi, float(val)))
    except Exception:
        return default

@dataclass
class AgentRuntimePolicy:
    version: int = 1
    tiered_routing_enabled: bool = True
    fast_model_override: str = ""
    strong_model_override: str = ""
    keep_recent_messages: int = 6
    tool_output_fold_chars: int = 1600
    tool_output_preview_chars: int = 320
    max_history_turns: int = 24
    read_only_cache_enabled: bool = True
    read_only_cache_ttl_sec: float = 30.0
    read_only_cache_max_entries: int = 128
    max_429_retries: int = 3
    base_backoff_sec: float = 1.5
    max_backoff_sec: float = 30.0
    max_steps_per_turn: int = 0
    max_tokens_per_turn: int = 0
    model_window_tokens: int = CONSERVATIVE_DEFAULT_WINDOW_TOKENS
    output_reserve_tokens: int = 8_192
    safety_margin_tokens: int = 2_048
    turn_soft_token_budget: int = CONSERVATIVE_DEFAULT_TURN_SOFT_BUDGET

    def clamp(self) -> "AgentRuntimePolicy":
        self.version = _clamp_int(self.version, 1, 999, 1)
        self.tiered_routing_enabled = bool(self.tiered_routing_enabled)
        self.fast_model_override = str(self.fast_model_override or "").strip()[:120]
        self.strong_model_override = str(self.strong_model_override or "").strip()[:120]
        self.keep_recent_messages = _clamp_int(self.keep_recent_messages, 2, 40, 6)
        self.tool_output_fold_chars = _clamp_int(self.tool_output_fold_chars, 320, 16000, 1600)
        self.tool_output_preview_chars = _clamp_int(self.tool_output_preview_chars, 120, 2000, 320)
        self.max_history_turns = _clamp_int(self.max_history_turns, 4, 120, 24)
        self.read_only_cache_enabled = bool(self.read_only_cache_enabled)
        self.read_only_cache_ttl_sec = _clamp_float(self.read_only_cache_ttl_sec, 1.0, 300.0, 30.0)
        self.read_only_cache_max_entries = _clamp_int(self.read_only_cache_max_entries, 16, 1024, 128)
        self.max_429_retries = _clamp_int(self.max_429_retries, 0, 6, 3)
        self.base_backoff_sec = _clamp_float(self.base_backoff_sec, 0.5, 10.0, 1.5)
        self.max_backoff_sec = max(self.base_backoff_sec, _clamp_float(self.max_backoff_sec, 2.0, 60.0, 30.0))
        self.max_steps_per_turn = _clamp_int(self.max_steps_per_turn, 0, 1_000_000, 0)
        self.max_tokens_per_turn = _clamp_int(self.max_tokens_per_turn, 0, 2_147_483_647, 0)
        self.model_window_tokens = _clamp_int(
            self.model_window_tokens, 8_000, 2_000_000, CONSERVATIVE_DEFAULT_WINDOW_TOKENS
        )
        self.output_reserve_tokens = _clamp_int(self.output_reserve_tokens, 512, 64_000, 8_192)
        self.safety_margin_tokens = _clamp_int(self.safety_margin_tokens, 256, 32_000, 2_048)
        self.turn_soft_token_budget = _clamp_int(
            self.turn_soft_token_budget, 8_000, 1_000_000, CONSERVATIVE_DEFAULT_TURN_SOFT_BUDGET
        )
        return self

    def resolve_model_window(self, model_name: str = "", provider: str = "") -> tuple[int, str]:
        """Return ``(window_tokens, window_source)`` for the given model and provider."""
        info = resolve_model_window_info(
            model_name=model_name,
            provider=provider,
            fallback_tokens=self.model_window_tokens,
        )
        return int(info["windowTokens"]), str(info["windowSource"])

    def resolve_model_window_tokens(self, model_name: str = "", provider: str = "") -> int:
        """Return a positive integer context window token limit (never None)."""
        tokens, _source = self.resolve_model_window(model_name=model_name, provider=provider)
        return int(tokens)

    def resolve_model(self, default_model: str, *, read_only: bool = False, micro_fast: bool = False) -> str:
        if not self.tiered_routing_enabled:
            return default_model
        if (read_only or micro_fast) and self.fast_model_override:
            return self.fast_model_override
        if not read_only and not micro_fast and self.strong_model_override:
            return self.strong_model_override
        return default_model

    def compute_backoff_delay(self, attempt: int, *, is_rate_limit: bool = False) -> float:
        mult = 2.0 if is_rate_limit else 1.5
        delay = self.base_backoff_sec * (mult ** max(0, int(attempt)))
        return round(min(self.max_backoff_sec, max(self.base_backoff_sec, delay)), 3)

    def check_turn_budget(self, step: int, total_tokens: int) -> tuple[bool, str]:
        if self.max_steps_per_turn and step > self.max_steps_per_turn:
            return False, f"超过单轮最大步数熔断上限 ({step} > {self.max_steps_per_turn})"
        if self.max_tokens_per_turn and total_tokens >= self.max_tokens_per_turn:
            return False, f"达到单轮最大 Token 熔断上限 ({total_tokens} >= {self.max_tokens_per_turn})"
        return True, "ok"


class ReadOnlyToolCache:
    """In-memory TTL cache for read-only tool calls, invalidated on any mutating tool."""
    def __init__(self) -> None:
        self._store: dict[str, tuple[float, dict[str, Any]]] = {}
        self.hits: int = 0
        self.misses: int = 0

    @staticmethod
    def _make_key(tool_name: str, args: dict[str, Any], scope: str = "") -> str:
        try:
            canon = json.dumps(args or {}, ensure_ascii=False, sort_keys=True, default=str)
        except Exception:
            canon = str(args)
        return f"{scope}::{tool_name}::{canon}"

    def get(self, tool_name: str, args: dict[str, Any], *, ttl_sec: float, scope: str = "") -> dict[str, Any] | None:
        key = self._make_key(tool_name, args, scope=scope)
        entry = self._store.get(key)
        if not entry or (time.monotonic() - entry[0]) > ttl_sec:
            if entry:
                self._store.pop(key, None)
            self.misses += 1
            return None
        self.hits += 1
        return copy.deepcopy(entry[1])

    def put(self, tool_name: str, args: dict[str, Any], result: dict[str, Any], *, max_entries: int = 128, scope: str = "") -> None:
        if len(self._store) >= max_entries:
            oldest = min(self._store.items(), key=lambda kv: kv[1][0])[0]
            self._store.pop(oldest, None)
        self._store[self._make_key(tool_name, args, scope=scope)] = (time.monotonic(), copy.deepcopy(result))

    def invalidate_all(self) -> None:
        self._store.clear()

    def pop_turn_stats(self) -> dict[str, int]:
        stats = {"hits": self.hits, "misses": self.misses}
        self.hits = self.misses = 0
        return stats


class RuntimePolicyStore:
    def __init__(self, data_dir: Path, repo_policy_path: Path | None = None) -> None:
        self.path = Path(data_dir) / "agent_runtime_policy.json"
        self.repo_policy_path = Path(repo_policy_path) if repo_policy_path else None

    def load(self) -> AgentRuntimePolicy:
        raw: dict[str, Any] = {}
        for cand in (self.path, self.repo_policy_path):
            if cand and cand.is_file():
                try:
                    data = json.loads(cand.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        raw = data
                        break
                except Exception:
                    continue
        valid = set(AgentRuntimePolicy.__dataclass_fields__.keys())
        return AgentRuntimePolicy(**{k: v for k, v in raw.items() if k in valid}).clamp()

    def save(self, patch: dict[str, Any]) -> AgentRuntimePolicy:
        cur = asdict(self.load())
        valid = set(AgentRuntimePolicy.__dataclass_fields__.keys())
        for k, v in (patch or {}).items():
            if k in valid:
                cur[k] = v
        pol = AgentRuntimePolicy(**cur).clamp()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(pol), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        return pol


def _is_tool_call_msg(it: dict[str, Any], protocol: str) -> bool:
    if protocol == "openai":
        return it.get("role") == "assistant" and bool(it.get("tool_calls"))
    if protocol == "responses":
        return it.get("type") == "function_call"
    if protocol == "anthropic":
        return it.get("role") == "assistant" and isinstance(it.get("content"), list) and any(
            isinstance(b, dict) and b.get("type") == "tool_use" for b in it["content"]
        )
    if protocol == "gemini":
        return it.get("role") == "model" and isinstance(it.get("parts"), list) and any(
            isinstance(p, dict) and "functionCall" in p for p in it["parts"]
        )
    return False


def _is_tool_result_msg(it: dict[str, Any], protocol: str) -> bool:
    if protocol == "openai":
        return it.get("role") == "tool"
    if protocol == "responses":
        return it.get("type") == "function_call_output"
    if protocol == "anthropic":
        return it.get("role") == "user" and isinstance(it.get("content"), list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in it["content"]
        )
    if protocol == "gemini":
        return it.get("role") == "user" and isinstance(it.get("parts"), list) and any(
            isinstance(p, dict) and "functionResponse" in p for p in it["parts"]
        )
    return False


def _group_atomic_blocks(items: list[dict[str, Any]], protocol: str) -> list[list[dict[str, Any]]]:
    """Group full parallel tool-call turns (optional reasoning + 1+ calls + 1+ results) atomically."""
    blocks: list[list[dict[str, Any]]] = []
    i, n = 0, len(items)
    while i < n:
        it = items[i]
        is_resp_reason = (
            protocol == "responses" and isinstance(it, dict) and it.get("type") == "reasoning"
            and (i + 1 < n) and isinstance(items[i + 1], dict) and _is_tool_call_msg(items[i + 1], protocol)
        )
        if is_resp_reason or (isinstance(it, dict) and _is_tool_call_msg(it, protocol)):
            grp = [it]
            j = i + 1
            while j < n and isinstance(items[j], dict) and _is_tool_call_msg(items[j], protocol):
                grp.append(items[j]); j += 1
            while j < n and isinstance(items[j], dict) and _is_tool_result_msg(items[j], protocol):
                grp.append(items[j]); j += 1
            blocks.append(grp); i = j
        else:
            blocks.append([it]); i += 1
    return blocks


def prune_paired_tool_messages(
    items: list[dict[str, Any]], *, protocol: str, max_messages: int, preserve_head: int = 0
) -> list[dict[str, Any]]:
    """Prune oldest messages while preserving atomic parallel (tool_call + tool_result) blocks."""
    if len(items) <= max_messages:
        return list(items)
    all_blocks = _group_atomic_blocks(items, protocol)
    head_blocks: list[list[dict[str, Any]]] = []
    head_count = 0
    split_idx = 0
    for idx, blk in enumerate(all_blocks):
        if head_count >= preserve_head:
            split_idx = idx
            break
        head_blocks.append(blk)
        head_count += len(blk)
        split_idx = idx + 1
    tail_blocks = all_blocks[split_idx:]
    budget = max(0, max_messages - head_count)
    kept: list[list[dict[str, Any]]] = []
    count = 0
    for blk in reversed(tail_blocks):
        if (count + len(blk)) > budget and (kept or head_blocks):
            break
        kept.append(blk)
        count += len(blk)
    kept.reverse()
    out: list[dict[str, Any]] = []
    for blk in head_blocks + kept:
        out.extend(blk)
    return out


def _extract_call_keys(it: dict[str, Any], protocol: str) -> list[str]:
    if protocol == "openai":
        return [str(tc.get("id") or f"idx_{i}") for i, tc in enumerate(it.get("tool_calls") or []) if isinstance(tc, dict)]
    if protocol == "responses":
        return [str(it.get("call_id") or it.get("id") or "")]
    if protocol == "anthropic":
        return [str(b.get("id") or "") for b in (it.get("content") or []) if isinstance(b, dict) and b.get("type") == "tool_use"]
    if protocol == "gemini":
        out = []
        for p in (it.get("parts") or []):
            if isinstance(p, dict) and isinstance(p.get("functionCall"), dict):
                fc = p["functionCall"]
                out.append(f"{fc.get('id') or ''}::{fc.get('name') or ''}")
        return out
    return []


def _extract_result_keys(it: dict[str, Any], protocol: str) -> list[str]:
    if protocol == "openai":
        return [str(it.get("tool_call_id") or "")]
    if protocol == "responses":
        return [str(it.get("call_id") or "")]
    if protocol == "anthropic":
        return [str(b.get("tool_use_id") or "") for b in (it.get("content") or []) if isinstance(b, dict) and b.get("type") == "tool_result"]
    if protocol == "gemini":
        out = []
        for p in (it.get("parts") or []):
            if isinstance(p, dict) and isinstance(p.get("functionResponse"), dict):
                fr = p["functionResponse"]
                out.append(f"{fr.get('id') or ''}::{fr.get('name') or ''}")
        return out
    return []


def validate_tool_call_pairs(items: list[dict[str, Any]], *, protocol: str) -> tuple[bool, str]:
    """Verify strict protocol invariant: every call ID/name has a matching result and zero orphans exist."""
    pending: list[str] = []
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            continue
        is_call = _is_tool_call_msg(it, protocol)
        is_res = _is_tool_result_msg(it, protocol)
        if is_call:
            if pending and protocol != "responses":
                return False, f"Unanswered tool_call(s) {pending} before index {idx} ({protocol})"
            pending.extend(_extract_call_keys(it, protocol))
        elif is_res:
            res_keys = _extract_result_keys(it, protocol)
            if not res_keys:
                return False, f"Empty tool_result at index {idx} ({protocol})"
            for rk in res_keys:
                if rk not in pending:
                    return False, f"Orphan or mismatched tool_result '{rk}' at index {idx} ({protocol})"
                pending.remove(rk)
        else:
            if pending:
                return False, f"Unanswered tool_call(s) {pending} before index {idx} ({protocol})"
    if pending:
        return False, f"Trailing unanswered tool_call(s) {pending} ({protocol})"
    return True, "ok"
