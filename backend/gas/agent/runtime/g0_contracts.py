"""Batch 3.4-4.0 G0 Common Contracts: Scope, Error Codes, Receipt Envelope, and Side-Effect Classification."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
import threading
import uuid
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

VALID_ENGINE_KINDS: frozenset[str] = frozenset({"roblox", "web", "mini_wx", "mini_tt", "godot"})
VALID_VERIFIED_LEVELS: frozenset[str] = frozenset(
    {"none", "static", "static_export", "render_verified", "interaction_verified", "browser", "simulator", "device", "studio"}
)


@dataclass(frozen=True)
class ScopeRef:
    projectId: str
    engineKind: str = "roblox"
    target: str = ""
    sessionId: str = ""
    sourceRevision: str = ""
    scopeEpoch: int = 0
    rootIdentity: str = ""
    bindingRev: int = 0
    controlEpoch: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_engine_kind(engine_kind: Any) -> str:
    raw = str(engine_kind or "").strip().lower()
    if not raw:
        return "roblox"
    if raw in VALID_ENGINE_KINDS:
        return raw
    return "unsupported"


def normalize_memory_mode(mode: Any, *, enabled: bool | None = None) -> tuple[bool, str]:
    """Normalize project memory (enabled, mode) strictly without cross-project bleed."""
    raw_mode = str(mode).strip().lower() if mode is not None and str(mode).strip() != "" else ""
    if enabled is False:
        return False, "off"
    if raw_mode:
        if raw_mode == "off":
            return False, "off"
        if raw_mode in ("on_demand", "auto"):
            return True, raw_mode
    if enabled is True:
        return True, "on_demand"
    return False, "off"


def resolve_engine_feature_flags(
    engine_kind: Any,
    cfg: dict[str, Any] | None = None,
    *,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Single source of truth for per-engine feature flags.

    Prevents global web/mini switches from leaking write/check tools into Roblox projects,
    and resolves project-scoped memory settings (enabled, mode) without A/B inheritance.
    """
    ek = normalize_engine_kind(engine_kind)
    raw = cfg if isinstance(cfg, dict) else {}
    is_web = ek == "web"
    is_mini = ek in ("mini_wx", "mini_tt")
    web_enabled = is_web or (is_mini and bool(raw.get("webEnabled")))
    mini_enabled = is_mini or (is_web and bool(raw.get("miniEnabled")))
    mini_export_enabled = is_mini or (is_web and mini_enabled and bool(raw.get("miniExportEnabled") is True))

    pid = str(project_id or raw.get("projectId") or "").strip()
    proj_mem_map = raw.get("projectMemorySettings")
    if pid and isinstance(proj_mem_map, dict) and isinstance(proj_mem_map.get(pid), dict):
        slot = proj_mem_map[pid]
        mem_enabled, mem_mode = normalize_memory_mode(
            slot.get("mode"),
            enabled=slot.get("enabled") if isinstance(slot.get("enabled"), bool) else None,
        )
    else:
        raw_enabled = bool(raw.get("memoryEnabled"))
        raw_mode = raw.get("memoryMode")
        if raw_mode is not None and str(raw_mode).strip().lower() in ("off", "on_demand", "auto"):
            mem_enabled, mem_mode = normalize_memory_mode(
                raw_mode,
                enabled=raw_enabled if isinstance(raw.get("memoryEnabled"), bool) else None,
            )
        else:
            mem_enabled, mem_mode = normalize_memory_mode(None, enabled=raw_enabled)

    return {
        "webEnabled": web_enabled,
        "miniEnabled": mini_enabled,
        "miniExportEnabled": mini_export_enabled,
        "memoryEnabled": mem_enabled,
        "memoryMode": mem_mode,
    }


def make_root_identity(root: Any) -> str:
    """Opaque normalized identity for a project root without exposing absolute paths."""
    raw = str(root or "").strip()
    if not raw:
        return ""
    norm = raw.replace("\\", "/").rstrip("/").lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _binding_digest(project: dict[str, Any] | None) -> str:
    if not isinstance(project, dict):
        return ""
    payload = json.dumps(project, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


class ScopeEpochTracker:
    """Monotonic scope epoch tracker.

    Switching A -> B -> A or changing a project's config binding strictly increments scopeEpoch.
    """

    def __init__(self, boot_id: str | None = None) -> None:
        self._lock = threading.Lock()
        self._boot_id = str(boot_id or uuid.uuid4().hex[:12])
        self._epoch = 0
        self._last_key: tuple[str, str, str, str, str] | None = None
        self._binding_revs: dict[str, int] = {}
        self._last_binding: dict[str, str] = {}

    @property
    def boot_id(self) -> str:
        return self._boot_id

    def observe(
        self,
        *,
        project_id: str,
        engine_kind: str = "roblox",
        root_identity: str = "",
        session_id: str = "",
        binding_digest: str = "",
        advance: bool = True,
    ) -> tuple[int, int]:
        pid = str(project_id or "").strip()
        ek = normalize_engine_kind(engine_kind)
        rid = str(root_identity or "").strip()
        sid = str(session_id or "").strip()
        bdeg = str(binding_digest or "").strip()
        key = (pid, ek, rid, sid, bdeg)
        with self._lock:
            if not advance:
                return self._epoch, self._binding_revs.get(pid, 0)
            prev_binding = self._last_binding.get(pid)
            if prev_binding is None or prev_binding != bdeg:
                self._binding_revs[pid] = self._binding_revs.get(pid, 0) + 1
                self._last_binding[pid] = bdeg
            if self._last_key != key:
                self._epoch += 1
                self._last_key = key
            return self._epoch, self._binding_revs.get(pid, 1)

    def current_epoch(self) -> int:
        with self._lock:
            return self._epoch


_DEFAULT_SCOPE_TRACKER = ScopeEpochTracker()


def observe_scope_epoch(
    *,
    project_id: str,
    engine_kind: str = "roblox",
    root_identity: str = "",
    session_id: str = "",
    project_binding: dict[str, Any] | None = None,
    tracker: ScopeEpochTracker | None = None,
    advance: bool = True,
) -> tuple[int, int]:
    t = tracker if tracker is not None else _DEFAULT_SCOPE_TRACKER
    return t.observe(
        project_id=project_id,
        engine_kind=engine_kind,
        root_identity=root_identity,
        session_id=session_id,
        binding_digest=_binding_digest(project_binding),
        advance=advance,
    )


def current_scope_epoch(tracker: ScopeEpochTracker | None = None) -> int:
    t = tracker if tracker is not None else _DEFAULT_SCOPE_TRACKER
    return t.current_epoch()


def current_scope_boot_id(tracker: ScopeEpochTracker | None = None) -> str:
    t = tracker if tracker is not None else _DEFAULT_SCOPE_TRACKER
    return t.boot_id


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
