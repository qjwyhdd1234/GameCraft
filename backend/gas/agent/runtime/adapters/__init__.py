"""Lazy-loading factory for GameCraft ProviderAdapters (Batch R3-B).

Routes strictly from `binding.protocol` / `binding.provider_id` / `binding.tool_mode`
so `loop.py` never needs provider-specific branches.
"""

from __future__ import annotations

from typing import Any

from ..provider_adapter import ProviderAdapter
from ..provider_contracts import ModelBinding

_AGY_PROVIDER_IDS: frozenset[str] = frozenset({"cli_agy", "agy", "antigravity"})
_CODEX_PROVIDER_IDS: frozenset[str] = frozenset({"cli_codex", "codex"})


def _resolve_api_credentials(
    binding: ModelBinding,
    engine_cfg: dict[str, Any],
    channel_cfg: dict[str, Any],
    default_base_url: str,
) -> tuple[str, str]:
    api_key = str(channel_cfg.get("apiKey") or channel_cfg.get("api_key") or "").strip()
    base_url = str(channel_cfg.get("baseUrl") or channel_cfg.get("base_url") or "").strip()
    pid = binding.provider_id.lower()
    if pid.startswith("custom:"):
        if not base_url:
            raise ValueError("未配置当前自定义通道地址。")
        return api_key, base_url
    if not api_key:
        if pid in ("gemini", "gemini_api", "google"):
            keys = engine_cfg.get("geminiApiKeys") or []
            if isinstance(keys, list) and keys:
                api_key = str(keys[0] or "").strip()
        elif pid in ("anthropic", "anthropic_api", "claude", "claude_api"):
            api_key = str(engine_cfg.get("anthropicApiKey") or "").strip()
        else:
            api_key = str(engine_cfg.get("openaiApiKey") or "").strip()
    if not base_url:
        if pid in ("gemini", "gemini_api", "google"):
            base_url = str(engine_cfg.get("geminiBaseUrl") or default_base_url).strip()
        elif pid in ("anthropic", "anthropic_api", "claude", "claude_api"):
            base_url = str(engine_cfg.get("anthropicBaseUrl") or default_base_url).strip()
        else:
            base_url = str(engine_cfg.get("openaiBaseUrl") or default_base_url).strip()
    return api_key, base_url or default_base_url


def create_provider_adapter(
    binding: ModelBinding,
    *,
    engine_cfg: dict[str, Any] | None = None,
    channel_cfg: dict[str, Any] | None = None,
    fallback_provider: Any = None,
) -> ProviderAdapter:
    """Lazily import and construct the matching ProviderAdapter for `binding`."""
    eng = dict(engine_cfg or {})
    ch = dict(channel_cfg or {})
    proto = str(binding.protocol or "").strip().lower()
    pid = str(binding.provider_id or "").strip().lower()
    tool_mode = str(binding.tool_mode or "").strip().lower()

    if proto == "json_compat":
        from .json_compat_adapter import JsonCompatProviderAdapter

        return JsonCompatProviderAdapter(
            provider_id=binding.provider_id,
            model_id=binding.model_id,
            effort=binding.effort,
            engine_cfg=eng,
            channel_cfg=ch,
            fallback_provider=fallback_provider,
        )

    if proto == "cli_session":
        if pid in _AGY_PROVIDER_IDS:
            from .cli_agy_adapter import CliAgyProviderAdapter

            return CliAgyProviderAdapter(
                provider_id=binding.provider_id,
                model_id=binding.model_id,
                engine_cfg=eng,
                channel_cfg=ch,
            )
        if pid in _CODEX_PROVIDER_IDS:
            from .cli_codex_adapter import CliCodexProviderAdapter

            return CliCodexProviderAdapter(
                provider_id=binding.provider_id,
                model_id=binding.model_id,
                engine_cfg=eng,
                channel_cfg=ch,
            )
        from .json_compat_adapter import JsonCompatProviderAdapter

        return JsonCompatProviderAdapter(
            provider_id=binding.provider_id,
            model_id=binding.model_id,
            effort=binding.effort,
            engine_cfg=eng,
            channel_cfg=ch,
            fallback_provider=fallback_provider,
        )

    if fallback_provider is not None and tool_mode == "compat_json":
        from .json_compat_adapter import JsonCompatProviderAdapter

        return JsonCompatProviderAdapter(
            provider_id=binding.provider_id,
            model_id=binding.model_id,
            effort=binding.effort,
            engine_cfg=eng,
            channel_cfg=ch,
            fallback_provider=fallback_provider,
        )

    if proto in ("openai_responses", "openai_chat"):
        from .openai_adapter import OpenAIProviderAdapter

        api_key, base_url = _resolve_api_credentials(
            binding, eng, ch, "https://api.openai.com/v1"
        )
        return OpenAIProviderAdapter(
            provider_id=binding.provider_id,
            model_id=binding.model_id,
            protocol=proto,
            base_url=base_url,
            api_key=api_key,
            account_scope=binding.account_scope,
            engine_cfg=eng,
            channel_cfg=ch,
        )

    if proto == "anthropic_messages":
        from .anthropic_adapter import AnthropicProviderAdapter

        api_key, base_url = _resolve_api_credentials(
            binding, eng, ch, "https://api.anthropic.com"
        )
        return AnthropicProviderAdapter(
            provider_id=binding.provider_id,
            model_id=binding.model_id,
            base_url=base_url,
            api_key=api_key,
            account_scope=binding.account_scope,
            engine_cfg=eng,
            channel_cfg=ch,
        )

    if proto == "gemini_native":
        from .gemini_adapter import GeminiProviderAdapter

        api_key, base_url = _resolve_api_credentials(
            binding, eng, ch, "https://generativelanguage.googleapis.com/v1beta"
        )
        return GeminiProviderAdapter(
            provider_id=binding.provider_id,
            model_id=binding.model_id,
            base_url=base_url,
            api_key=api_key,
            account_scope=binding.account_scope,
            engine_cfg=eng,
            channel_cfg=ch,
        )

    from .json_compat_adapter import JsonCompatProviderAdapter

    return JsonCompatProviderAdapter(
        provider_id=binding.provider_id,
        model_id=binding.model_id,
        effort=binding.effort,
        engine_cfg=eng,
        channel_cfg=ch,
        fallback_provider=fallback_provider,
    )


__all__ = ["create_provider_adapter"]
