"""Normalized provider capability discovery (Batch R1).

Precedence (highest -> lowest):
1. Explicit API-reported capabilities (`api_capabilities`)
2. Protocol-declared capability table
3. Explicit user configuration overrides (`channel_cfg` / `engine_cfg`)
4. Conservative fallback

Wait — per spec §4.2, priority order is:
1. `api_capabilities` (provider API returned)
2. protocol-declared table
3. explicit user config overrides (`channel_cfg` / `engine_cfg`)
4. conservative fallback
Never guesses permissions or capabilities from model name substrings.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

_BOOL_FIELDS: tuple[tuple[str, str], ...] = (
    ("native_tool_calls", "nativeToolCalls"),
    ("streaming", "streaming"),
    ("persistent_session", "persistentSession"),
    ("resumable_session", "resumableSession"),
    ("structured_output", "structuredOutput"),
    ("vision_input", "visionInput"),
    ("usage_reporting", "usageReporting"),
    ("cancel", "cancel"),
)
_INT_FIELDS: tuple[tuple[str, str], ...] = (
    ("max_context_tokens", "maxContextTokens"),
    ("max_output_tokens", "maxOutputTokens"),
)


@dataclass(frozen=True)
class ProviderCapabilities:
    """Normalized capability snapshot exported by every ProviderAdapter."""

    native_tool_calls: bool
    streaming: bool
    persistent_session: bool
    resumable_session: bool
    structured_output: bool
    vision_input: bool
    usage_reporting: bool
    cancel: bool
    max_context_tokens: int
    max_output_tokens: int
    source: str
    capability_revision: str = "r1"

    def to_dict(self) -> dict[str, Any]:
        return {
            "nativeToolCalls": bool(self.native_tool_calls),
            "streaming": bool(self.streaming),
            "persistentSession": bool(self.persistent_session),
            "resumableSession": bool(self.resumable_session),
            "structuredOutput": bool(self.structured_output),
            "visionInput": bool(self.vision_input),
            "usageReporting": bool(self.usage_reporting),
            "cancel": bool(self.cancel),
            "maxContextTokens": int(self.max_context_tokens),
            "maxOutputTokens": int(self.max_output_tokens),
            "source": str(self.source),
            "capabilityRevision": str(self.capability_revision),
        }


@dataclass(frozen=True)
class ProviderDiscoveryRequest:
    """Input for capability discovery; never encodes model-name permission heuristics."""

    provider_id: str
    model_id: str
    protocol: str = ""
    engine_cfg: dict[str, Any] = field(default_factory=dict)
    channel_cfg: dict[str, Any] = field(default_factory=dict)
    api_capabilities: dict[str, Any] | None = None


_CONSERVATIVE_FALLBACK: dict[str, Any] = {
    "native_tool_calls": False,
    "streaming": False,
    "persistent_session": False,
    "resumable_session": False,
    "structured_output": False,
    "vision_input": False,
    "usage_reporting": False,
    "cancel": False,
    "max_context_tokens": 32768,
    "max_output_tokens": 4096,
}

# Explicit protocol capability declarations (no model-name guessing).
_PROTOCOL_TABLES: dict[str, dict[str, Any]] = {
    "openai_responses": {
        "native_tool_calls": True,
        "streaming": True,
        "persistent_session": True,
        "resumable_session": True,
        "structured_output": True,
        "vision_input": True,
        "usage_reporting": True,
        "cancel": True,
        "max_context_tokens": 128000,
        "max_output_tokens": 16384,
    },
    "openai_chat": {
        "native_tool_calls": True,
        "streaming": True,
        "persistent_session": False,
        "resumable_session": False,
        "structured_output": True,
        "vision_input": True,
        "usage_reporting": True,
        "cancel": True,
        "max_context_tokens": 128000,
        "max_output_tokens": 16384,
    },
    "anthropic_messages": {
        "native_tool_calls": True,
        "streaming": True,
        "persistent_session": False,
        "resumable_session": False,
        "structured_output": False,
        "vision_input": True,
        "usage_reporting": True,
        "cancel": True,
        "max_context_tokens": 200000,
        "max_output_tokens": 8192,
    },
    "gemini_native": {
        "native_tool_calls": True,
        "streaming": True,
        "persistent_session": False,
        "resumable_session": False,
        "structured_output": True,
        "vision_input": True,
        "usage_reporting": True,
        "cancel": True,
        "max_context_tokens": 128000,
        "max_output_tokens": 8192,
    },
    "cli_agy": {
        "native_tool_calls": False,
        "streaming": True,
        "persistent_session": True,
        "resumable_session": True,
        "structured_output": False,
        "vision_input": False,
        "usage_reporting": False,
        "cancel": True,
        "max_context_tokens": 128000,
        "max_output_tokens": 8192,
    },
    "cli_codex": {
        "native_tool_calls": False,
        "streaming": True,
        "persistent_session": True,
        "resumable_session": True,
        "structured_output": False,
        "vision_input": False,
        "usage_reporting": True,
        "cancel": True,
        "max_context_tokens": 128000,
        "max_output_tokens": 16384,
    },
    "cli_claude": {
        "native_tool_calls": False,
        "streaming": True,
        "persistent_session": True,
        "resumable_session": True,
        "structured_output": False,
        "vision_input": False,
        "usage_reporting": True,
        "cancel": True,
        "max_context_tokens": 200000,
        "max_output_tokens": 8192,
    },
    "openai_compat": {
        "native_tool_calls": False,
        "streaming": True,
        "persistent_session": False,
        "resumable_session": False,
        "structured_output": False,
        "vision_input": False,
        "usage_reporting": True,
        "cancel": True,
        "max_context_tokens": 64000,
        "max_output_tokens": 4096,
    },
    "json_compat": {
        "native_tool_calls": False,
        "streaming": False,
        "persistent_session": False,
        "resumable_session": False,
        "structured_output": False,
        "vision_input": False,
        "usage_reporting": False,
        "cancel": False,
        "max_context_tokens": 32768,
        "max_output_tokens": 4096,
    },
}

_PROVIDER_TO_TABLE_KEY: dict[str, str] = {
    "openai": "openai_responses",
    "gpt": "openai_responses",
    "anthropic": "anthropic_messages",
    "claude": "anthropic_messages",
    "gemini": "gemini_native",
    "gemini_api": "gemini_native",
    "google": "gemini_native",
    "agy": "cli_agy",
    "antigravity": "cli_agy",
    "codex": "cli_codex",
    "claude_cli": "cli_claude",
    "openai_compat": "openai_compat",
    "openai-compatible": "openai_compat",
    "custom": "openai_compat",
    "ollama": "openai_compat",
    "vllm": "openai_compat",
}


def _extract_known_fields(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for snake, camel in _BOOL_FIELDS:
        if snake in raw and isinstance(raw[snake], bool):
            out[snake] = raw[snake]
        elif camel in raw and isinstance(raw[camel], bool):
            out[snake] = raw[camel]
    for snake, camel in _INT_FIELDS:
        val = raw.get(snake) if snake in raw else raw.get(camel)
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            out[snake] = val
    return out


def _select_protocol_key(req: ProviderDiscoveryRequest) -> str | None:
    proto = str(req.protocol or "").strip().lower()
    if proto in _PROTOCOL_TABLES:
        return proto
    if proto == "cli_session":
        pid = str(req.provider_id or "").strip().lower()
        if pid in ("agy", "antigravity"):
            return "cli_agy"
        if pid == "codex":
            return "cli_codex"
        if pid in ("claude", "claude_cli", "anthropic"):
            return "cli_claude"
        return "cli_agy"
    pid = str(req.provider_id or "").strip().lower()
    return _PROVIDER_TO_TABLE_KEY.get(pid)


def discover_provider_capabilities(req: ProviderDiscoveryRequest) -> ProviderCapabilities:
    """Resolve normalized capabilities following strict 4-tier precedence.

    Higher tiers win per field:
    1. `api_capabilities`
    2. protocol-declared table
    3. user explicit overrides (`channel_cfg` over `engine_cfg`, also checking nested `capabilities`)
    4. conservative fallback
    """
    merged: dict[str, Any] = dict(_CONSERVATIVE_FALLBACK)
    applied_sources: list[str] = []

    def _apply(values: dict[str, Any], label: str) -> None:
        if values:
            merged.update(values)
            applied_sources.append(label)

    # Layer 3 (lowest non-fallback): user explicit overrides (engine_cfg < channel_cfg).
    eng_overrides = _extract_known_fields(
        req.engine_cfg.get("capabilities") if isinstance(req.engine_cfg.get("capabilities"), dict) else req.engine_cfg
    )
    _apply(eng_overrides, "engine_cfg")
    ch_overrides = _extract_known_fields(
        req.channel_cfg.get("capabilities") if isinstance(req.channel_cfg.get("capabilities"), dict) else req.channel_cfg
    )
    _apply(ch_overrides, "channel_cfg")

    # Layer 2: declared protocol capability table.
    proto_key = _select_protocol_key(req)
    if proto_key and proto_key in _PROTOCOL_TABLES:
        _apply(_PROTOCOL_TABLES[proto_key], f"protocol:{proto_key}")

    # Layer 1 (highest): live API-reported capabilities.
    api_vals = _extract_known_fields(req.api_capabilities)
    _apply(api_vals, "api_capabilities")

    if not applied_sources:
        source = "fallback"
    elif "api_capabilities" in applied_sources:
        source = "api_capabilities"
    elif any(s.startswith("protocol:") for s in applied_sources):
        source = next(s for s in reversed(applied_sources) if s.startswith("protocol:"))
    else:
        source = applied_sources[-1]

    cap_rev = str(
        (req.api_capabilities or {}).get("capabilityRevision")
        or (req.api_capabilities or {}).get("capability_revision")
        or req.channel_cfg.get("capabilityRevision")
        or req.channel_cfg.get("capability_revision")
        or req.engine_cfg.get("capabilityRevision")
        or req.engine_cfg.get("capability_revision")
        or "r1"
    )

    return ProviderCapabilities(
        native_tool_calls=bool(merged["native_tool_calls"]),
        streaming=bool(merged["streaming"]),
        persistent_session=bool(merged["persistent_session"]),
        resumable_session=bool(merged["resumable_session"]),
        structured_output=bool(merged["structured_output"]),
        vision_input=bool(merged["vision_input"]),
        usage_reporting=bool(merged["usage_reporting"]),
        cancel=bool(merged["cancel"]),
        max_context_tokens=int(merged["max_context_tokens"]),
        max_output_tokens=int(merged["max_output_tokens"]),
        source=source,
        capability_revision=cap_rev,
    )
