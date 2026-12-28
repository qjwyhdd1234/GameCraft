"""Codex (`cli_codex`) persistent CLI session ProviderAdapter (Batch R3-B).

Replaceable provider implementation; GameCraft never treats Codex as host center.
"""

from __future__ import annotations

from typing import Any

from .cli_agy_adapter import CliRunner, _CliSessionAdapterBase


class CliCodexProviderAdapter(_CliSessionAdapterBase):
    """Transport-only ProviderAdapter wrapping Codex CLI `--resume` sessions."""

    def __init__(
        self,
        *,
        provider_id: str = "cli_codex",
        model_id: str = "",
        engine_cfg: dict[str, Any] | None = None,
        channel_cfg: dict[str, Any] | None = None,
        api_capabilities: dict[str, Any] | None = None,
        runner: CliRunner | None = None,
        micro_fast: bool = False,
        mode: str = "agent",
        timeout: int = 360,
    ) -> None:
        super().__init__(
            cli_provider="cli_codex",
            provider_id=provider_id,
            model_id=model_id,
            handle_prefix="cdx",
            engine_cfg=engine_cfg,
            channel_cfg=channel_cfg,
            api_capabilities=api_capabilities,
            runner=runner,
            micro_fast=micro_fast,
            mode=mode,
            timeout=timeout,
        )
