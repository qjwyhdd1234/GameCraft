"""Standardized, sanitized model runtime events (Batch R1)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from .provider_contracts import classify_runtime_error, strip_sensitive_payload

MODEL_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "model_session_started",
        "model_turn_started",
        "model_text_delta",
        "model_status",
        "model_tool_call",
        "model_tool_result",
        "model_usage",
        "model_turn_completed",
        "model_error",
        "model_cancelled",
    }
)

# Whitelisted user-visible status codes (never expose raw thinking/prompts/tokens).
SAFE_STATUS_CODES: dict[str, str] = {
    "connecting": "正在连接模型",
    "receiving": "正在接收模型输出",
    "resuming_session": "正在恢复会话",
    "analyzing": "正在分析请求",
    "reading_scene": "正在读取场景",
    "reading_project": "正在读取工程",
    "executing_tool": "正在执行工具",
    "verifying_result": "正在验证结果",
    "retrying": "正在重试连接",
    "stopping": "正在停止任务",
    "idle": "待机",
}

_BLOCKED_EVENT_KEYS: frozenset[str] = frozenset(
    {
        "thinking",
        "rawthinking",
        "raw_thinking",
        "chainofthought",
        "chain_of_thought",
        "reasoningcontent",
        "reasoning_content",
        "systemprompt",
        "system_prompt",
        "rawprompt",
        "raw_prompt",
    }
)


def sanitize_event_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Strip sensitive keys, secrets, undo tokens, raw thinking, and internal prompts."""
    if not isinstance(payload, dict):
        return {}
    filtered: dict[str, Any] = {}
    for k, v in payload.items():
        norm = str(k or "").strip().lower()
        if norm in _BLOCKED_EVENT_KEYS:
            continue
        filtered[str(k)] = v
    return strip_sensitive_payload(filtered)


def safe_status_label(status_code: str) -> tuple[str, str]:
    """Map an arbitrary status string onto a whitelisted (statusCode, message) pair."""
    norm = str(status_code or "").strip().lower()
    if norm in SAFE_STATUS_CODES:
        return norm, SAFE_STATUS_CODES[norm]
    return "analyzing", SAFE_STATUS_CODES["analyzing"]


@dataclass
class ModelEvent:
    """Standard event emitted by ProviderAdapters and consumed by host/UI."""

    type: str
    turn_id: str
    session_id: str
    payload: dict[str, Any] = field(default_factory=dict)
    seq: int = 0
    ts: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        if self.type not in MODEL_EVENT_TYPES:
            raise ValueError(
                f"Invalid ModelEvent.type '{self.type}'; expected one of {sorted(MODEL_EVENT_TYPES)}"
            )
        self.payload = sanitize_event_payload(self.payload)

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "eventVersion": 1,
            "turnId": self.turn_id,
            "sessionId": self.session_id,
            "seq": int(self.seq),
            "ts": float(self.ts),
            "payload": sanitize_event_payload(self.payload),
        }


def make_session_started(
    *,
    turn_id: str,
    session_id: str,
    provider_id: str,
    model_id: str,
    protocol: str,
    reused: bool = False,
    seq: int = 0,
) -> ModelEvent:
    return ModelEvent(
        type="model_session_started",
        turn_id=turn_id,
        session_id=session_id,
        seq=seq,
        payload={
            "providerId": provider_id,
            "modelId": model_id,
            "protocol": protocol,
            "reused": bool(reused),
        },
    )


def make_turn_started(
    *,
    turn_id: str,
    session_id: str,
    effort: str | None = None,
    tool_mode: str = "compat_json",
    seq: int = 0,
) -> ModelEvent:
    return ModelEvent(
        type="model_turn_started",
        turn_id=turn_id,
        session_id=session_id,
        seq=seq,
        payload={"effort": effort, "toolMode": tool_mode},
    )


def make_text_delta(
    *,
    turn_id: str,
    session_id: str,
    text: str,
    seq: int = 0,
) -> ModelEvent:
    return ModelEvent(
        type="model_text_delta",
        turn_id=turn_id,
        session_id=session_id,
        seq=seq,
        payload={"text": str(text or "")},
    )


def make_status(
    *,
    turn_id: str,
    session_id: str,
    status_code: str,
    seq: int = 0,
) -> ModelEvent:
    code, label = safe_status_label(status_code)
    return ModelEvent(
        type="model_status",
        turn_id=turn_id,
        session_id=session_id,
        seq=seq,
        payload={"statusCode": code, "message": label},
    )


def make_tool_call(
    *,
    turn_id: str,
    session_id: str,
    call_id: str,
    name: str,
    arguments: dict[str, Any] | None = None,
    origin: str = "model_native",
    seq: int = 0,
) -> ModelEvent:
    return ModelEvent(
        type="model_tool_call",
        turn_id=turn_id,
        session_id=session_id,
        seq=seq,
        payload={
            "callId": call_id,
            "name": name,
            "arguments": arguments if isinstance(arguments, dict) else {},
            "origin": origin,
        },
    )


def make_tool_result(
    *,
    turn_id: str,
    session_id: str,
    call_id: str,
    ok: bool,
    status: str,
    summary: str = "",
    error_code: str | None = None,
    operation_id: str | None = None,
    undoable: bool = False,
    seq: int = 0,
) -> ModelEvent:
    return ModelEvent(
        type="model_tool_result",
        turn_id=turn_id,
        session_id=session_id,
        seq=seq,
        payload={
            "callId": call_id,
            "ok": bool(ok),
            "status": str(status),
            "summary": str(summary or ""),
            "errorCode": error_code,
            "operationId": operation_id,
            "undoable": bool(undoable),
        },
    )


def make_usage(
    *,
    turn_id: str,
    session_id: str,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    cache_read_tokens: int | None = None,
    seq: int = 0,
) -> ModelEvent:
    return ModelEvent(
        type="model_usage",
        turn_id=turn_id,
        session_id=session_id,
        seq=seq,
        payload={
            "inputTokens": input_tokens,
            "outputTokens": output_tokens,
            "cacheReadTokens": cache_read_tokens,
        },
    )


def make_provider_usage(*, source: str, usage: dict, turn_id: str, session_id: str, seq: int) -> ModelEvent:
    """Stream inclusive input/output once. Thinking is a subset of output."""
    from ..telemetry import normalize_usage_optional

    n = normalize_usage_optional(usage, source=source)
    event = make_usage(turn_id=turn_id, session_id=session_id, seq=seq,
                       input_tokens=n["inputTokens"], output_tokens=n["outputTokens"],
                       cache_read_tokens=n["cacheReadTokens"])
    for key in ("cacheWriteTokens", "thinkingTokens", "totalTokens"):
        if key == "totalTokens" and usage.get("total_tokens") is None and usage.get("totalTokenCount") is None:
            continue
        if n[key] is not None:
            event.payload[key] = n[key]
    return event


def make_turn_completed(
    *,
    turn_id: str,
    session_id: str,
    stop_reason: str = "end_turn",
    seq: int = 0,
) -> ModelEvent:
    return ModelEvent(
        type="model_turn_completed",
        turn_id=turn_id,
        session_id=session_id,
        seq=seq,
        payload={"stopReason": str(stop_reason or "end_turn")},
    )


def make_error(
    *,
    turn_id: str,
    session_id: str,
    message: str,
    code: str | None = None,
    status_code: int | None = None,
    seq: int = 0,
) -> ModelEvent:
    category = classify_runtime_error(message, code=code, status_code=status_code)
    return ModelEvent(
        type="model_error",
        turn_id=turn_id,
        session_id=session_id,
        seq=seq,
        payload={"errorCategory": category, "message": str(message or "")},
    )


def make_cancelled(
    *,
    turn_id: str,
    session_id: str,
    reason: str = "user_cancelled",
    seq: int = 0,
) -> ModelEvent:
    return ModelEvent(
        type="model_cancelled",
        turn_id=turn_id,
        session_id=session_id,
        seq=seq,
        payload={"errorCategory": "CANCELLED", "reason": str(reason or "user_cancelled")},
    )
