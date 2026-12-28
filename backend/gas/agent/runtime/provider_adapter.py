"""Unified ProviderAdapter protocol and session handle (Batch R1)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import AsyncIterator, Protocol, runtime_checkable

from .provider_capabilities import ProviderCapabilities, ProviderDiscoveryRequest
from .provider_contracts import ModelBinding, ModelRequest, ToolResultEnvelope
from .provider_events import ModelEvent


@dataclass
class ModelSessionHandle:
    """Host-owned handle tracking a bound provider session across turns."""

    handle_id: str
    binding: ModelBinding
    project_id: str
    gamecraft_session_id: str
    engine_kind: str
    native_session_id: str | None = None
    created_at: float = field(default_factory=time.time)
    last_used_at: float = field(default_factory=time.time)
    reused: bool = False
    closed: bool = False

    def touch(self) -> None:
        self.last_used_at = time.time()

    def fingerprint(self) -> str:
        return self.binding.fingerprint(
            project_id=self.project_id,
            session_id=self.gamecraft_session_id,
            engine_kind=self.engine_kind,
        )


@runtime_checkable
class ProviderAdapter(Protocol):
    """Transport-only adapter contract. Never executes GameCraft tools or accesses Studio."""

    async def discover(self, request: ProviderDiscoveryRequest) -> ProviderCapabilities: ...

    async def open_session(self, binding: ModelBinding) -> ModelSessionHandle: ...

    def run_turn(
        self,
        session: ModelSessionHandle,
        request: ModelRequest,
    ) -> AsyncIterator[ModelEvent]: ...

    async def submit_tool_result(
        self,
        session: ModelSessionHandle,
        result: ToolResultEnvelope,
    ) -> None: ...

    async def cancel(self, session: ModelSessionHandle, reason: str) -> None: ...

    async def close(self, session: ModelSessionHandle) -> None: ...
