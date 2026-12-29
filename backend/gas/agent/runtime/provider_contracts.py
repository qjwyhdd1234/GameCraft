"""Provider-agnostic immutable contracts for GameCraft's native Agent runtime (Batch R1)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

VALID_PROTOCOLS: frozenset[str] = frozenset(
    {
        "openai_responses",
        "openai_chat",
        "anthropic_messages",
        "gemini_native",
        "cli_session",
        "json_compat",
    }
)

VALID_TOOL_MODES: frozenset[str] = frozenset({"native", "compat_json"})

VALID_CALL_ORIGINS: frozenset[str] = frozenset(
    {"model_native", "model_json", "host_recovery"}
)

ERROR_CATEGORIES: frozenset[str] = frozenset(
    {
        "PROVIDER_AUTH",
        "PROVIDER_QUOTA",
        "PROVIDER_RATE_LIMIT",
        "PROVIDER_TIMEOUT",
        "PROVIDER_UNAVAILABLE",
        "PROTOCOL_INVALID",
        "MODEL_OUTPUT_INVALID",
        "TOOL_ARGUMENT_INVALID",
        "TOOL_SCOPE_DENIED",
        "TOOL_VERSION_CONFLICT",
        "TOOL_EXECUTION_FAILED",
        "VERIFICATION_FAILED",
        "CANCELLED",
        "CONTEXT_EXPIRED",
        "SESSION_INVALID",
    }
)

# Fields that must never cross the boundary back into model-visible payloads.
_SENSITIVE_KEY_EXACT: frozenset[str] = frozenset(
    {
        "undotoken",
        "undo_token",
        "apikey",
        "api_key",
        "accesstoken",
        "access_token",
        "refreshtoken",
        "refresh_token",
        "secret",
        "secretkey",
        "secret_key",
        "password",
        "authorization",
        "authheader",
        "auth_header",
        "cookie",
        "set-cookie",
        "privatekey",
        "private_key",
        "token",
        "credential",
        "credentials",
        "x-api-key",
        "bearer",
    }
)
_SENSITIVE_KEY_SUBSTRINGS: tuple[str, ...] = (
    "undotoken",
    "undo_token",
    "api_key",
    "apikey",
    "secret",
    "password",
    "access_token",
    "refresh_token",
    "private_key",
    "authorization",
)
_SECRET_VALUE_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_\-]{16,}|AIza[0-9A-Za-z_\-]{20,}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9\-]{16,}|Bearer\s+[A-Za-z0-9\._\-]{16,})"
)


def _is_sensitive_key(key: Any) -> bool:
    norm = str(key or "").strip().lower()
    if not norm:
        return False
    if norm in _SENSITIVE_KEY_EXACT:
        return True
    return any(sub in norm for sub in _SENSITIVE_KEY_SUBSTRINGS)


def strip_sensitive_payload(value: Any, *, _depth: int = 0) -> Any:
    """Recursively strip undo tokens, credentials, and secret-like strings from model-facing data."""
    if _depth > 16:
        return None
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            if _is_sensitive_key(k):
                continue
            cleaned[str(k)] = strip_sensitive_payload(v, _depth=_depth + 1)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [strip_sensitive_payload(item, _depth=_depth + 1) for item in value]
    if isinstance(value, str):
        if _SECRET_VALUE_RE.search(value):
            return "[REDACTED]"
        if value.startswith(("meshundo:", "effectundo:", "spriteundo:", "progundo:", "sfxundo:", "undo:")):
            return "[REDACTED]"
        return value
    return value


@dataclass(frozen=True)
class ModelBinding:
    """Immutable binding describing which provider/model/protocol/effort owns a session."""

    provider_id: str
    model_id: str
    protocol: str
    account_scope: str | None = None
    effort: str | None = None
    session_id: str | None = None
    capability_revision: str = "r1"
    tool_mode: str = "compat_json"
    speed: str | None = None
    effort_source: str = "default"

    def __post_init__(self) -> None:
        if not str(self.provider_id or "").strip():
            raise ValueError("ModelBinding.provider_id must be non-empty")
        if not str(self.model_id or "").strip():
            raise ValueError("ModelBinding.model_id must be non-empty")
        if self.protocol not in VALID_PROTOCOLS:
            raise ValueError(
                f"Invalid ModelBinding.protocol '{self.protocol}'; expected one of {sorted(VALID_PROTOCOLS)}"
            )
        if self.tool_mode not in VALID_TOOL_MODES:
            raise ValueError(
                f"Invalid ModelBinding.tool_mode '{self.tool_mode}'; expected one of {sorted(VALID_TOOL_MODES)}"
            )

    def fingerprint(
        self,
        *,
        project_id: str,
        session_id: str,
        engine_kind: str,
    ) -> str:
        """Return SHA-256 hex digest covering all session-isolation binding fields."""
        payload = {
            "projectId": str(project_id or ""),
            "sessionId": str(session_id or ""),
            "providerId": str(self.provider_id),
            "modelId": str(self.model_id),
            "protocol": str(self.protocol),
            "effort": "" if self.effort is None else str(self.effort),
            "engineKind": str(engine_kind or ""),
            "accountScope": "" if self.account_scope is None else str(self.account_scope),
            "capabilityRevision": str(self.capability_revision or "r1"),
            "toolMode": str(self.tool_mode),
        }
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {
            "providerId": self.provider_id,
            "modelId": self.model_id,
            "protocol": self.protocol,
            "accountScope": self.account_scope,
            "effort": self.effort,
            "sessionId": self.session_id,
            "capabilityRevision": self.capability_revision,
            "toolMode": self.tool_mode,
            "speed": self.speed,
            "effortSource": self.effort_source,
        }


@dataclass
class ModelRequest:
    """Normalized turn request passed into any ProviderAdapter."""

    turn_id: str
    project_id: str
    session_id: str
    user_text: str
    engine_kind: str
    project_root: str | None = None
    scope_epoch: str = ""
    source_revision: str | None = None
    context_projection: dict[str, Any] = field(default_factory=dict)
    tool_catalog_ref: str = ""
    attachments: list[dict[str, Any]] = field(default_factory=list)
    response_mode: str = "compat_json"
    effort: str | None = None
    max_output_tokens: int | None = None
    continuation: bool = False
    input_limit_tokens: int | None = None
    wire_metrics: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.response_mode not in VALID_TOOL_MODES:
            raise ValueError(
                f"Invalid ModelRequest.response_mode '{self.response_mode}'; expected one of {sorted(VALID_TOOL_MODES)}"
            )


@dataclass
class ToolCallEnvelope:
    """Unified tool call envelope produced from either native tool calls or JSON fallback."""

    call_id: str
    provider_call_id: str | None
    name: str
    arguments: dict[str, Any]
    project_id: str
    session_id: str
    scope_epoch: str
    source_revision: str | None = None
    idempotency_key: str = ""
    origin: str = "model_json"

    def __post_init__(self) -> None:
        if self.origin not in VALID_CALL_ORIGINS:
            raise ValueError(
                f"Invalid ToolCallEnvelope.origin '{self.origin}'; expected one of {sorted(VALID_CALL_ORIGINS)}"
            )


@dataclass
class ToolResultEnvelope:
    """Unified tool result envelope; `to_model_payload()` always strips secrets and undo tokens."""

    call_id: str
    ok: bool
    verified: bool
    mutated: bool
    status: str
    summary: str
    data: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None
    operation_id: str | None = None
    undoable: bool = False
    receipt: dict[str, Any] | None = None

    def to_model_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "callId": self.call_id,
            "ok": bool(self.ok),
            "verified": bool(self.verified),
            "mutated": bool(self.mutated),
            "status": str(self.status),
            "summary": strip_sensitive_payload(str(self.summary or "")),
            "data": strip_sensitive_payload(self.data if isinstance(self.data, dict) else {}),
            "errorCode": self.error_code,
            "operationId": self.operation_id,
            "undoable": bool(self.undoable),
        }
        if isinstance(self.receipt, dict):
            payload["receipt"] = strip_sensitive_payload(self.receipt)
        return payload


_CODE_TO_CATEGORY: dict[str, str] = {
    "AUTH_ERROR": "PROVIDER_AUTH",
    "UNAUTHORIZED": "PROVIDER_AUTH",
    "INVALID_API_KEY": "PROVIDER_AUTH",
    "AUTHENTICATION_FAILED": "PROVIDER_AUTH",
    "QUOTA_EXCEEDED": "PROVIDER_QUOTA",
    "INSUFFICIENT_QUOTA": "PROVIDER_QUOTA",
    "BILLING_REQUIRED": "PROVIDER_QUOTA",
    "RATE_LIMIT": "PROVIDER_RATE_LIMIT",
    "RATE_LIMITED": "PROVIDER_RATE_LIMIT",
    "TOO_MANY_REQUESTS": "PROVIDER_RATE_LIMIT",
    "TIMEOUT": "PROVIDER_TIMEOUT",
    "TIMED_OUT": "PROVIDER_TIMEOUT",
    "DEADLINE_EXCEEDED": "PROVIDER_TIMEOUT",
    "UNAVAILABLE": "PROVIDER_UNAVAILABLE",
    "SERVICE_UNAVAILABLE": "PROVIDER_UNAVAILABLE",
    "CONNECTION_ERROR": "PROVIDER_UNAVAILABLE",
    "NETWORK_ERROR": "PROVIDER_UNAVAILABLE",
    "PROTOCOL_ERROR": "PROTOCOL_INVALID",
    "UNSUPPORTED_PROTOCOL": "PROTOCOL_INVALID",
    "UNREGISTERED_TOOL_BLOCK": "PROTOCOL_INVALID",
    "DECISION_JSON": "MODEL_OUTPUT_INVALID",
    "DECISION_FIELDS": "MODEL_OUTPUT_INVALID",
    "DECISION_DUPLICATE": "MODEL_OUTPUT_INVALID",
    "INVALID_JSON": "MODEL_OUTPUT_INVALID",
    "INVALID_ARGUMENT": "TOOL_ARGUMENT_INVALID",
    "INVALID_PAYLOAD": "TOOL_ARGUMENT_INVALID",
    "MISSING_ARGUMENT": "TOOL_ARGUMENT_INVALID",
    "SCHEMA_VALIDATION_FAILED": "TOOL_ARGUMENT_INVALID",
    "FORBIDDEN_ARGUMENT": "TOOL_ARGUMENT_INVALID",
    "SCOPE_CHANGED": "TOOL_SCOPE_DENIED",
    "WRONG_PROJECT": "TOOL_SCOPE_DENIED",
    "UNOWNED_DRAFT": "TOOL_SCOPE_DENIED",
    "UNOWNED_PRESET": "TOOL_SCOPE_DENIED",
    "SHARED_READONLY": "TOOL_SCOPE_DENIED",
    "CAPABILITY_DENIED": "TOOL_SCOPE_DENIED",
    "PATH_OUT_OF_SCOPE": "TOOL_SCOPE_DENIED",
    "PATH_OUTSIDE_PROJECT": "TOOL_SCOPE_DENIED",
    "PERMISSION_DENIED": "TOOL_SCOPE_DENIED",
    "STUDIO_DISABLED": "TOOL_SCOPE_DENIED",
    "VERSION_CONFLICT": "TOOL_VERSION_CONFLICT",
    "STALE_VERSION": "TOOL_VERSION_CONFLICT",
    "STALE_REVISION": "TOOL_VERSION_CONFLICT",
    "STALE_CURSOR": "TOOL_VERSION_CONFLICT",
    "STALE_FRAME": "TOOL_VERSION_CONFLICT",
    "MANUAL_EDIT_CONFLICT": "TOOL_VERSION_CONFLICT",
    "DRAFT_ID_CONFLICT": "TOOL_VERSION_CONFLICT",
    "VFX_ID_CONFLICT": "TOOL_VERSION_CONFLICT",
    "VERSION_LOCKED": "TOOL_VERSION_CONFLICT",
    "INDEX_NAME_MISMATCH": "TOOL_VERSION_CONFLICT",
    "VERIFICATION_FAILED": "VERIFICATION_FAILED",
    "QA_OR_PREFLIGHT_FAILED": "VERIFICATION_FAILED",
    "QA_REVALIDATION_REQUIRED": "VERIFICATION_FAILED",
    "EVIDENCE_MISMATCH": "VERIFICATION_FAILED",
    "STALE_GLB_ARTIFACT": "VERIFICATION_FAILED",
    "CANCELLED": "CANCELLED",
    "CANCELED": "CANCELLED",
    "ABORTED": "CANCELLED",
    "USER_CANCELLED": "CANCELLED",
    "CONTEXT_EXPIRED": "CONTEXT_EXPIRED",
    "CONTEXT_LENGTH_EXCEEDED": "CONTEXT_EXPIRED",
    "TOKEN_LIMIT_EXCEEDED": "CONTEXT_EXPIRED",
    "SESSION_INVALID": "SESSION_INVALID",
    "SESSION_NOT_FOUND": "SESSION_INVALID",
    "SESSION_EXPIRED": "SESSION_INVALID",
    "INVALID_SESSION": "SESSION_INVALID",
}


def classify_runtime_error(
    exc_or_msg: Any,
    *,
    code: str | None = None,
    status_code: int | None = None,
) -> str:
    """Map an exception, message, error code, or HTTP status into one of ERROR_CATEGORIES."""
    if code:
        norm_code = str(code).strip().upper()
        if norm_code in ERROR_CATEGORIES:
            return norm_code
        if norm_code in _CODE_TO_CATEGORY:
            return _CODE_TO_CATEGORY[norm_code]

    if isinstance(exc_or_msg, BaseException):
        if isinstance(exc_or_msg, TimeoutError) or type(exc_or_msg).__name__ in ("TimeoutException", "ReadTimeout", "ConnectTimeout"):
            return "PROVIDER_TIMEOUT"
        if type(exc_or_msg).__name__ in ("CancelledError", "KeyboardInterrupt"):
            return "CANCELLED"
        if isinstance(exc_or_msg, PermissionError):
            return "TOOL_SCOPE_DENIED"
        msg = f"{type(exc_or_msg).__name__}: {exc_or_msg}"
    else:
        msg = str(exc_or_msg or "")

    low = msg.lower()

    if status_code is not None:
        try:
            sc = int(status_code)
        except (TypeError, ValueError):
            sc = 0
        if sc in (401, 403):
            return "PROVIDER_AUTH"
        if sc == 402:
            return "PROVIDER_QUOTA"
        if sc == 429:
            return "PROVIDER_RATE_LIMIT"
        if sc == 408 or sc == 504:
            return "PROVIDER_TIMEOUT"
        if sc == 409 or sc == 412:
            return "TOOL_VERSION_CONFLICT"
        if sc in (500, 502, 503, 529):
            return "PROVIDER_UNAVAILABLE"

    if any(k in low for k in ("cancelled", "canceled", "user aborted", "aborted by user")):
        return "CANCELLED"
    if any(k in low for k in ("quota", "insufficient_quota", "billing", "credit balance", "exhausted quota")):
        return "PROVIDER_QUOTA"
    if any(k in low for k in ("rate limit", "rate_limit", "too many requests", "429", "throttl")):
        return "PROVIDER_RATE_LIMIT"
    if any(k in low for k in ("unauthorized", "invalid api key", "invalid_api_key", "authentication", "auth failed", "not logged in", "forbidden api")):
        return "PROVIDER_AUTH"
    if any(k in low for k in ("timeout", "timed out", "deadline exceeded", "gateway timeout")):
        return "PROVIDER_TIMEOUT"
    if any(k in low for k in ("context_length_exceeded", "context expired", "context length", "maximum context", "token limit")):
        return "CONTEXT_EXPIRED"
    if any(k in low for k in ("session not found", "session expired", "invalid session", "session_invalid", "conversation not found", "unknown session")):
        return "SESSION_INVALID"
    if any(k in low for k in ("version_conflict", "version conflict", "stale_version", "stale revision", "manual edit conflict")):
        return "TOOL_VERSION_CONFLICT"
    if any(k in low for k in ("wrong_project", "unowned_draft", "unowned_preset", "scope_changed", "capability_denied", "path_out_of_scope", "path_outside_project", "shared_readonly")):
        return "TOOL_SCOPE_DENIED"
    if any(k in low for k in ("verification failed", "readback mismatch", "evidence_mismatch", "qa_or_preflight_failed", "qa failed")):
        return "VERIFICATION_FAILED"
    if any(k in low for k in ("invalid json", "malformed json", "decision_json", "decision_fields", "decision_duplicate", "model output")):
        return "MODEL_OUTPUT_INVALID"
    if any(k in low for k in ("invalid_argument", "invalid argument", "missing required", "schema validation", "validation failed")):
        return "TOOL_ARGUMENT_INVALID"
    if any(k in low for k in ("protocol", "unsupported tool block", "unexpected content block", "malformed sse", "stream parse")):
        return "PROTOCOL_INVALID"
    if any(k in low for k in ("unavailable", "connection refused", "connection reset", "service overloaded", "bad gateway", "dns", "network error", "eof")):
        return "PROVIDER_UNAVAILABLE"

    return "TOOL_EXECUTION_FAILED"
