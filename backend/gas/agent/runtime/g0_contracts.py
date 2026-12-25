"""Batch 3.4-4.0 G0 Common Contracts: Scope, Error Codes, Receipt Envelope, and Side-Effect Classification."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

ERROR_CODES: frozenset[str] = frozenset(
    {
        "SCOPE_CHANGED",
        "TARGET_UNAVAILABLE",
        "STALE_REVISION",
        "STAGING_CONFLICT",
        "UNSUPPORTED_PROFILE",
        "MISSING_DEPENDENCY",
        "BUILD_FAILED",
        "PREVIEW_LOST",
        "STALE_FRAME",
        "INPUT_TAKEN_OVER",
        "PROBE_FAILED",
        "OUTPUT_UNAVAILABLE",
        "UNVERIFIED",
        "PLATFORM_CONFIG_REQUIRED",
        "DEVICE_REQUIRED",
        "CAPABILITY_DENIED",
        "CANCELLED",
        "UNKNOWN_COMMIT",
    }
)

VALID_ENGINE_KINDS: frozenset[str] = frozenset({"roblox", "web", "mini_wx", "mini_tt"})
VALID_VERIFIED_LEVELS: frozenset[str] = frozenset(
    {"none", "static", "render_verified", "interaction_verified", "browser", "simulator", "device", "studio"}
)


@dataclass(frozen=True)
class ScopeRef:
    projectId: str
    engineKind: str = "roblox"
    target: str = ""
    sessionId: str = ""
    sourceRevision: str = ""
    scopeEpoch: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def make_receipt(
    *,
    operation_id: str,
    project_id: str,
    source_revision: str = "",
    target: str = "web",
    artifact_id: str = "",
    artifact_digest: str = "",
    source_saved: bool = False,
    build_passed: bool = False,
    verified_level: str = "none",
    simulator: str = "not_run",
    device: str = "not_run",
    published: bool = False,
    evidence_refs: list[str] | None = None,
    unresolved: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    level = verified_level if verified_level in VALID_VERIFIED_LEVELS else "none"
    return {
        "operationId": str(operation_id or ""),
        "projectId": str(project_id or ""),
        "sourceRevision": str(source_revision or ""),
        "target": str(target or ""),
        "artifactId": str(artifact_id or ""),
        "artifactDigest": str(artifact_digest or ""),
        "sourceSaved": bool(source_saved),
        "buildPassed": bool(build_passed),
        "verifiedLevel": level,
        "simulator": str(simulator or "not_run"),
        "device": str(device or "not_run"),
        "published": bool(published),
        "evidenceRefs": list(evidence_refs or []),
        "unresolved": list(unresolved or []),
    }


def make_error(
    code: str,
    stage: str,
    message: str,
    *,
    scope_ref: dict[str, Any] | ScopeRef | None = None,
    retryable: bool = False,
    mutated: bool = False,
    verified: bool = False,
    safe_details: dict[str, Any] | None = None,
    evidence_ref: str = "",
    next_available_actions: list[str] | None = None,
) -> dict[str, Any]:
    norm_code = code if code in ERROR_CODES else "UNVERIFIED"
    scope_dict = scope_ref.to_dict() if isinstance(scope_ref, ScopeRef) else (dict(scope_ref) if isinstance(scope_ref, dict) else {})
    return {
        "ok": False,
        "code": norm_code,
        "stage": str(stage or ""),
        "error": str(message or norm_code),
        "scopeRef": scope_dict,
        "retryable": bool(retryable),
        "mutated": bool(mutated),
        "verified": bool(verified),
        "safeDetails": dict(safe_details or {}),
        "evidenceRef": str(evidence_ref or ""),
        "nextAvailableActions": list(next_available_actions or []),
    }
