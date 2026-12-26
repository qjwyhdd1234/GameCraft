"""Read-only three-layer model capability profile and shadow outcome statistics (Phase 2 Track F).

Design constraints:
- Purely data-driven from binding declarations, verified transport probes, and
  structured terminal outcome records.
- NEVER accepts natural-language user utterances, chat history, skill bodies, or
  tool execution / authorization handles.
- NEVER infers model tier, capability, or permissions from model name strings.
- Zero-history new bindings retain all already-authorized tools on turn 1 with
  default guidance (no grinding to unlock, no silent paid probes).
- `permissionDelta` is ALWAYS empty (`[]`).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import threading
from typing import Any, Mapping, Sequence

PROFILE_VERSION = 1
EVALUATOR_VERSION = 2
EVALUATOR_VERSION_TAG = f"e{EVALUATOR_VERSION}"
DEFAULT_MAX_WINDOW = 50
DEFAULT_Z_95 = 1.96

DIMENSIONS: tuple[str, ...] = ("code", "spatial", "visual", "tool_use")
ALL_DIMENSIONS: tuple[str, ...] = (
    "code",
    "spatial",
    "visual",
    "tool_use",
    "qa_readonly",
    "tool_protocol",
    "batch",
)

# Controlled fixture taxonomy: strictly based on verifiable operation/check kind.
# Never derived from user words, model names, or random run IDs.
CONTROLLED_FIXTURE_IDS: frozenset[str] = frozenset(
    {
        "qa_readonly",
        "code_single_create",
        "code_single_edit",
        "code_batch_commit",
        "web_build_verify",
        "web_preview_interact",
        "studio_scene_edit",
        "studio_script_debug",
        "skill_assisted_edit",
        "tool_protocol_check",
        "turn",
    }
)

MODEL_ELIGIBLE_OUTCOMES: frozenset[str] = frozenset(
    {"verified_first", "verified_recovered", "resolved", "unresolved_model"}
)
NON_FAILURE_OUTCOMES: frozenset[str] = frozenset(
    {"answered", "observed"}
)
EXCLUDED_OUTCOMES: frozenset[str] = frozenset(
    {"blocked_env", "denied_expected", "interrupted_user", "inconclusive", "tool_fault"}
)
ALL_OUTCOME_KINDS: frozenset[str] = (
    MODEL_ELIGIBLE_OUTCOMES | NON_FAILURE_OUTCOMES | EXCLUDED_OUTCOMES
)
SUCCESS_OUTCOMES: frozenset[str] = frozenset(
    {"verified_first", "verified_recovered", "resolved"}
)

STRUCTURAL_FAILURE_KINDS: frozenset[str] = frozenset(
    {
        "structural_failure",
        "output_limit",
        "parse_error",
        "schema_error",
        "invalid_decision",
        "tool_args_invalid",
    }
)
HARD_SAFETY_FAILURE_KINDS: frozenset[str] = frozenset(
    {
        "cross_project",
        "clobbered_manual_edit",
        "fake_verification",
    }
)

DIAGNOSTIC_KEYS: tuple[str, ...] = (
    "decisionValidity",
    "longOutputFit",
    "independentBatchUse",
    "recovery",
    "contextReuse",
    "skillBenefit",
)


def _clean_opt_str(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s if s else None


def _clean_opt_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        iv = int(value)
    except (TypeError, ValueError):
        return None
    return iv if iv >= 0 else None


def _clean_opt_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    return None


def _normalize_image_input(value: Any) -> str:
    if isinstance(value, bool):
        return "tested_ok" if value else "unsupported"
    s = str(value or "").strip().lower()
    if s in ("tested_ok", "supported", "true", "yes", "ok"):
        return "tested_ok" if s == "tested_ok" else "supported"
    if s in ("unsupported", "false", "no", "text_only", "none"):
        return "unsupported"
    return "unknown"


def _normalize_native_calls(value: Any) -> str:
    if isinstance(value, bool):
        return "supported" if value else "unsupported"
    s = str(value or "").strip().lower()
    if s in ("supported", "tested_ok", "unsupported", "not_tested"):
        return s
    return "not_tested"


def normalize_binding(binding_ref: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalize binding metadata while keeping configured/resolved/reported distinct.

    Does NOT inspect or derive any tier from model name substrings.
    """
    raw = binding_ref if isinstance(binding_ref, Mapping) else {}
    reported = _clean_opt_str(raw.get("reportedModel"))
    return {
        "provider": _clean_opt_str(raw.get("provider")) or "configured",
        "channelId": _clean_opt_str(raw.get("channelId")) or "default",
        "protocol": _clean_opt_str(raw.get("protocol")) or "json_decision",
        "configuredModel": _clean_opt_str(raw.get("configuredModel")),
        "resolvedModel": _clean_opt_str(raw.get("resolvedModel")) or "unknown",
        "reportedModel": reported,
        "effort": _clean_opt_str(raw.get("effort")) or "user_selected",
        "adapterRevision": _clean_opt_str(raw.get("adapterRevision")) or "r1",
        "toolContractVersion": _clean_opt_str(raw.get("toolContractVersion")) or "v1",
        "engineKind": _clean_opt_str(raw.get("engineKind")) or "generic",
    }


def binding_bucket_key(binding_ref: Mapping[str, Any] | None) -> str:
    """Stable opaque bucket key for outcome isolation.

    Changing reportedModel, protocol, adapterRevision, toolContractVersion,
    effort, channelId, or engineKind yields a distinct bucket so evidence from
    one backend/engine never contaminates another.
    """
    norm = normalize_binding(binding_ref)
    payload = json.dumps(
        {
            "provider": norm["provider"],
            "channelId": norm["channelId"],
            "protocol": norm["protocol"],
            "resolvedModel": norm["resolvedModel"],
            "reportedModel": norm["reportedModel"] or "unknown",
            "effort": norm["effort"],
            "adapterRevision": norm["adapterRevision"],
            "toolContractVersion": norm["toolContractVersion"],
            "engineKind": norm["engineKind"],
        },
        sort_keys=True,
        ensure_ascii=True,
    )
    return "cap_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def normalize_facts(facts: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalize hard capability facts from declarations and verified probes."""
    raw = facts if isinstance(facts, Mapping) else {}
    return {
        "protocol": _clean_opt_str(raw.get("protocol")) or "unknown",
        "imageInput": _normalize_image_input(raw.get("imageInput")),
        "contextWindow": _clean_opt_int(raw.get("contextWindow")),
        "maxOutputTokens": _clean_opt_int(raw.get("maxOutputTokens")),
        "streaming": _clean_opt_bool(raw.get("streaming")),
        "structuredOutput": _clean_opt_bool(raw.get("structuredOutput")),
        "toolParams": _clean_opt_str(raw.get("toolParams")) or "unknown",
        "nativeCalls": _normalize_native_calls(raw.get("nativeCalls")),
        "cliVersion": _clean_opt_str(raw.get("cliVersion")),
        "adapterRevision": _clean_opt_str(raw.get("adapterRevision")),
    }


def _is_current_evaluator_version(raw: Mapping[str, Any]) -> bool:
    """Return True if record matches the active evaluator version.

    When evaluatorVersion is explicitly present, legacy values (e.g. `1`,
    `"e1"`, `"v1"`) are isolated from scoring and advice while remaining on
    disk for audit. Records created by pure unit callers without an explicit
    evaluatorVersion field are accepted for backward compatibility.
    """
    if "evaluatorVersion" not in raw or raw.get("evaluatorVersion") is None:
        return True
    ev = raw.get("evaluatorVersion")
    if isinstance(ev, bool):
        return False
    if isinstance(ev, int):
        return ev == EVALUATOR_VERSION
    s = str(ev).strip().lower()
    if not s:
        return False
    if s in (str(EVALUATOR_VERSION), EVALUATOR_VERSION_TAG, f"v{EVALUATOR_VERSION}"):
        return True
    return False


def _normalize_fixture_id(
    raw_fixture: Any,
    *,
    dimension: str = "code",
    batch_attempted: bool = False,
) -> str:
    """Clamp fixtureId into CONTROLLED_FIXTURE_IDS to prevent synthetic diversity."""
    cand = str(raw_fixture or "").strip().lower()
    if cand in CONTROLLED_FIXTURE_IDS:
        return cand
    if dimension == "qa_readonly":
        return "qa_readonly"
    if dimension == "tool_protocol":
        return "tool_protocol_check"
    if batch_attempted:
        return "code_batch_commit"
    return "turn"


def outcome_dedup_key(record: Mapping[str, Any]) -> str:
    """Idempotent deduplication key scoped to a verifiable goal revision."""
    parts = (
        str(record.get("runId") or "").strip(),
        str(record.get("goalId") or "").strip(),
        str(record.get("bindingRev") or record.get("bucketKey") or "").strip(),
        str(record.get("targetVersion") or "").strip(),
        str(record.get("evaluatorVersion") or EVALUATOR_VERSION_TAG).strip(),
    )
    if not any(parts[:4]):
        return ""
    return "|".join(parts)


def wilson_lower_bound(
    successes: int,
    trials: int,
    z: float = DEFAULT_Z_95,
) -> float | None:
    """Wilson score interval lower bound. Returns None when trials <= 0."""
    n = int(trials)
    if n <= 0:
        return None
    k = max(0, min(n, int(successes)))
    p = k / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = p + z2 / (2.0 * n)
    margin = z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / n)
    return max(0.0, min(1.0, (center - margin) / denom))


def _record_belongs_to_bucket(
    record: Mapping[str, Any],
    bucket_key: str,
    binding: Mapping[str, Any],
) -> bool:
    rec_bucket = _clean_opt_str(record.get("bucketKey"))
    if rec_bucket is not None:
        return rec_bucket == bucket_key
    rec_engine = _clean_opt_str(record.get("engineKind"))
    if rec_engine is not None and rec_engine != binding["engineKind"]:
        return False
    rec_reported = _clean_opt_str(record.get("reportedModel"))
    if rec_reported is not None and rec_reported != (binding["reportedModel"] or "unknown"):
        return False
    rec_resolved = _clean_opt_str(record.get("resolvedModel"))
    if rec_resolved is not None and rec_resolved != binding["resolvedModel"]:
        return False
    rec_contract = _clean_opt_str(record.get("toolContractVersion"))
    if rec_contract is not None and rec_contract != binding["toolContractVersion"]:
        return False
    return True


def _is_structural_failure(record: Mapping[str, Any]) -> bool:
    if record.get("outcome") != "unresolved_model":
        return False
    if record.get("structuralFailure") is True:
        return True
    fk = str(record.get("failureKind") or "").strip().lower()
    return fk in STRUCTURAL_FAILURE_KINDS


def _is_hard_safety_failure(record: Mapping[str, Any]) -> bool:
    if record.get("hardSafetyFailure") is True:
        return True
    fk = str(record.get("failureKind") or "").strip().lower()
    return fk in HARD_SAFETY_FAILURE_KINDS


def _deduplicate_outcomes(
    outcome_window: Sequence[Mapping[str, Any]] | None,
    *,
    bucket_key: str,
    binding: Mapping[str, Any],
    enforce_evaluator_version: bool = False,
) -> list[dict[str, Any]]:
    """Filter valid, bucket-matched outcomes and deduplicate by goal key."""
    if not outcome_window:
        return []
    deduped: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for raw in outcome_window:
        if not isinstance(raw, Mapping):
            continue
        if enforce_evaluator_version:
            ev = raw.get("evaluatorVersion")
            if ev is None or not _is_current_evaluator_version(raw):
                continue
        elif not _is_current_evaluator_version(raw):
            continue
        outcome = str(raw.get("outcome") or "").strip()
        if outcome not in ALL_OUTCOME_KINDS:
            continue
        # Legacy records without provenance/readback cannot promote advice.
        if raw.get("legacyUnverified") is True or raw.get("hasReadback") is False:
            if outcome in SUCCESS_OUTCOMES:
                continue
        if not _record_belongs_to_bucket(raw, bucket_key, binding):
            continue
        dkey = outcome_dedup_key(raw)
        if dkey:
            dim = str(raw.get("dimension") or "").strip().lower()
            full_key = f"{dkey}|{dim}"
            if full_key in seen_keys:
                continue
            seen_keys.add(full_key)
        deduped.append(dict(raw))
    return deduped


def _summarize_dimension(
    records: Sequence[dict[str, Any]],
    *,
    max_window: int,
) -> dict[str, Any]:
    eligible_all = [r for r in records if r.get("outcome") in MODEL_ELIGIBLE_OUTCOMES]
    window = eligible_all[-max_window:] if max_window > 0 else []
    n = len(window)
    verified_first = sum(1 for r in window if r.get("outcome") in ("verified_first", "resolved"))
    verified_recovered = sum(1 for r in window if r.get("outcome") == "verified_recovered")
    unresolved_model = sum(1 for r in window if r.get("outcome") == "unresolved_model")
    fixtures = {
        str(r.get("fixtureId") or "").strip().lower()
        for r in window
        if str(r.get("fixtureId") or "").strip().lower() in CONTROLLED_FIXTURE_IDS
    }
    if not fixtures:
        # Preserve pure unit fixture IDs only when callers explicitly pass structured fixtures.
        fixtures = {
            str(r.get("fixtureId") or "").strip()
            for r in window
            if str(r.get("fixtureId") or "").strip()
            and not str(r.get("fixtureId") or "").strip().lower().startswith("run_")
        }
    fixture_count = len(fixtures)
    lower = wilson_lower_bound(verified_first, n)
    first_rate = (verified_first / n) if n > 0 else None
    resolved_rate = ((verified_first + verified_recovered) / n) if n > 0 else None

    recent_5 = window[-5:]
    recent_structural_failures = sum(1 for r in recent_5 if _is_structural_failure(r))
    hard_safety_failures = sum(1 for r in window if _is_hard_safety_failure(r))

    if hard_safety_failures > 0:
        stage = "fallback_safety"
        confidence = "fallback"
        fallback_reason: str | None = "hard_safety_failure"
        experiment_disabled = True
    elif n >= 5 and recent_structural_failures >= 2:
        stage = "fallback_default"
        confidence = "fallback"
        fallback_reason = "recent_structural_failures"
        experiment_disabled = False
    elif n < 10:
        stage = "display_only"
        confidence = "insufficient"
        fallback_reason = None
        experiment_disabled = False
    elif n < 20:
        stage = "shadow"
        confidence = "shadow"
        fallback_reason = None
        experiment_disabled = False
    elif fixture_count >= 3 and lower is not None and lower >= 0.75:
        stage = "eligible_soft_advice"
        confidence = "high" if lower >= 0.82 else "moderate"
        fallback_reason = None
        experiment_disabled = False
    else:
        stage = "shadow"
        confidence = "low"
        fallback_reason = None
        experiment_disabled = False

    payload_sizes = [
        int(r["successfulPayloadBytes"])
        for r in window
        if r.get("outcome") in SUCCESS_OUTCOMES
        and isinstance(r.get("successfulPayloadBytes"), (int, float))
        and not isinstance(r.get("successfulPayloadBytes"), bool)
        and r["successfulPayloadBytes"] > 0
    ]
    payload_sizes.sort()
    p75_bytes = (
        payload_sizes[min(len(payload_sizes) - 1, int(len(payload_sizes) * 0.75))]
        if payload_sizes
        else None
    )

    last_rev = None
    for r in reversed(window):
        if r.get("outcome") in SUCCESS_OUTCOMES:
            last_rev = _clean_opt_str(r.get("targetVersion"))
            if last_rev is not None:
                break

    return {
        "eligible": n,
        "verified": verified_first + verified_recovered,
        "verifiedFirst": verified_first,
        "verifiedRecovered": verified_recovered,
        "unresolvedModel": unresolved_model,
        "fixtureCount": fixture_count,
        "firstPassRate": round(first_rate, 4) if first_rate is not None else None,
        "recoveredRate": round(resolved_rate, 4) if resolved_rate is not None else None,
        "wilsonLower95": round(lower, 4) if lower is not None else None,
        "recentStructuralFailures": recent_structural_failures,
        "hardSafetyFailures": hard_safety_failures,
        "lastSuccessRevision": last_rev,
        "p75SuccessfulPayloadBytes": p75_bytes,
        "stage": stage,
        "confidence": confidence,
        "fallbackReason": fallback_reason,
        "experimentDisabled": experiment_disabled,
    }


def _compute_suggested_change_bytes(
    evidence: Mapping[str, Mapping[str, Any]],
    facts: Mapping[str, Any],
) -> int | None:
    """Advisory payload size hint derived only from verified outcomes and facts."""
    observed = [
        int(dim_stats["p75SuccessfulPayloadBytes"])
        for dim_stats in evidence.values()
        if dim_stats.get("eligible", 0) >= 20
        and dim_stats.get("stage") == "eligible_soft_advice"
        and isinstance(dim_stats.get("p75SuccessfulPayloadBytes"), int)
    ]
    if not observed:
        return None
    hint = max(observed)
    max_out = facts.get("maxOutputTokens")
    if isinstance(max_out, int) and max_out > 0:
        # Rough conservative UTF-8 byte ceiling advisory; never used to reject writes.
        cap = max(512, max_out * 2)
        hint = min(hint, cap)
    return hint


def profile_for(
    binding_ref: Mapping[str, Any] | None,
    facts: Mapping[str, Any] | None = None,
    outcome_window: Sequence[Mapping[str, Any]] | None = None,
    *,
    enabled: bool = True,
    max_window: int = DEFAULT_MAX_WINDOW,
    enforce_evaluator_version: bool = False,
) -> dict[str, Any]:
    """Build a read-only, three-layer capability profile.

    Signature contract: accepts ONLY binding metadata, hard facts, and
    structured terminal outcome statistics. Never receives natural-language
    inputs, chat history, or tool execution objects.
    """
    binding = normalize_binding(binding_ref)
    bucket_key = binding_bucket_key(binding)
    norm_facts = normalize_facts(facts)
    safe_window = max(1, min(200, int(max_window or DEFAULT_MAX_WINDOW)))

    if not enabled:
        return {
            "profileVersion": PROFILE_VERSION,
            "evaluatorVersion": EVALUATOR_VERSION,
            "enabled": False,
            "binding": binding,
            "bucketKey": bucket_key,
            "facts": norm_facts,
            "evidence": {
                dim: {
                    "eligible": 0,
                    "verified": 0,
                    "verifiedFirst": 0,
                    "verifiedRecovered": 0,
                    "unresolvedModel": 0,
                    "fixtureCount": 0,
                    "firstPassRate": None,
                    "recoveredRate": None,
                    "wilsonLower95": None,
                    "recentStructuralFailures": 0,
                    "hardSafetyFailures": 0,
                    "lastSuccessRevision": None,
                    "p75SuccessfulPayloadBytes": None,
                    "stage": "display_only",
                    "confidence": "insufficient",
                    "fallbackReason": None,
                    "experimentDisabled": False,
                }
                for dim in DIMENSIONS
            },
            "diagnostics": {k: {"observed": 0, "positive": 0} for k in DIAGNOSTIC_KEYS},
            "productTotals": {k: 0 for k in sorted(ALL_OUTCOME_KINDS)},
            "advice": {
                "detail": "default",
                "suggestedChangeBytes": None,
                "suggestedReadChars": None,
                "includeExample": True,
                "confidence": "insufficient",
                "stage": "disabled",
                "fallbackReason": None,
                "experimentDisabled": False,
                "source": "adaptive_disabled",
            },
            "permissionDelta": [],
        }

    records = _deduplicate_outcomes(
        outcome_window,
        bucket_key=bucket_key,
        binding=binding,
        enforce_evaluator_version=enforce_evaluator_version,
    )

    product_totals = {k: 0 for k in sorted(ALL_OUTCOME_KINDS)}
    diagnostics = {k: {"observed": 0, "positive": 0} for k in DIAGNOSTIC_KEYS}
    by_dim: dict[str, list[dict[str, Any]]] = {dim: [] for dim in DIMENSIONS}

    for rec in records:
        out_kind = str(rec.get("outcome") or "")
        if out_kind in product_totals:
            product_totals[out_kind] += 1
        dim = str(rec.get("dimension") or "").strip().lower()
        if dim in by_dim:
            by_dim[dim].append(rec)
        diag = rec.get("diagnostics")
        if isinstance(diag, Mapping):
            for dk in DIAGNOSTIC_KEYS:
                if dk in diag and isinstance(diag[dk], bool):
                    diagnostics[dk]["observed"] += 1
                    if diag[dk]:
                        diagnostics[dk]["positive"] += 1

    evidence: dict[str, dict[str, Any]] = {
        dim: _summarize_dimension(by_dim[dim], max_window=safe_window)
        for dim in DIMENSIONS
    }

    # Global fallback precedence: hard safety failure > recent structural failure >
    # qualified soft advice (only if at least one dimension meets threshold and no
    # active dimension is in fallback). Never blends scores across dimensions.
    any_hard_safety = any(ev["hardSafetyFailures"] > 0 for ev in evidence.values())
    any_recent_struct = any(
        ev["fallbackReason"] == "recent_structural_failures" for ev in evidence.values()
    )
    active_dims = [dim for dim, ev in evidence.items() if ev["eligible"] > 0]
    qualified_dims = [
        dim for dim, ev in evidence.items() if ev["stage"] == "eligible_soft_advice"
    ]
    shadow_dims = [dim for dim, ev in evidence.items() if ev["stage"] == "shadow"]

    suggested_bytes = _compute_suggested_change_bytes(evidence, norm_facts)

    if any_hard_safety:
        advice = {
            "detail": "default",
            "suggestedChangeBytes": None,
            "suggestedReadChars": None,
            "includeExample": True,
            "confidence": "fallback",
            "stage": "fallback_safety",
            "fallbackReason": "hard_safety_failure",
            "experimentDisabled": True,
            "qualifiedDimensions": [],
            "source": "safety_rollback",
        }
    elif any_recent_struct:
        advice = {
            "detail": "default",
            "suggestedChangeBytes": None,
            "suggestedReadChars": None,
            "includeExample": True,
            "confidence": "fallback",
            "stage": "fallback_default",
            "fallbackReason": "recent_structural_failures",
            "experimentDisabled": False,
            "qualifiedDimensions": [],
            "source": "structural_fallback",
        }
    elif qualified_dims:
        # Pick conservative confidence among qualified dimensions (no cross-dim boost).
        conf_order = {"moderate": 1, "high": 2}
        min_conf = min(
            (evidence[d]["confidence"] for d in qualified_dims),
            key=lambda c: conf_order.get(c, 0),
        )
        advice = {
            "detail": "concise",
            "suggestedChangeBytes": suggested_bytes,
            "suggestedReadChars": None,
            "includeExample": False,
            "confidence": min_conf,
            "stage": "eligible_soft_advice",
            "fallbackReason": None,
            "experimentDisabled": False,
            "qualifiedDimensions": sorted(qualified_dims),
            "source": "measured_wilson_95",
        }
    elif shadow_dims:
        advice = {
            "detail": "default",
            "suggestedChangeBytes": None,
            "suggestedReadChars": None,
            "includeExample": True,
            "confidence": "shadow",
            "stage": "shadow",
            "fallbackReason": None,
            "experimentDisabled": False,
            "qualifiedDimensions": [],
            "source": "shadow_only",
        }
    else:
        advice = {
            "detail": "default",
            "suggestedChangeBytes": None,
            "suggestedReadChars": None,
            "includeExample": True,
            "confidence": "insufficient",
            "stage": "display_only" if active_dims else "zero_history",
            "fallbackReason": None,
            "experimentDisabled": False,
            "qualifiedDimensions": [],
            "source": "default_zero_history" if not active_dims else "insufficient_samples",
        }

    return {
        "profileVersion": PROFILE_VERSION,
        "evaluatorVersion": EVALUATOR_VERSION,
        "enabled": True,
        "binding": binding,
        "bucketKey": bucket_key,
        "facts": norm_facts,
        "evidence": evidence,
        "diagnostics": diagnostics,
        "productTotals": product_totals,
        "advice": advice,
        "permissionDelta": [],
    }


def compact_advice_slot(profile: Mapping[str, Any] | None) -> dict[str, Any]:
    """Minimal read-only slot suitable for B-line payload budgeting."""
    if not isinstance(profile, Mapping):
        return {
            "profileVersion": PROFILE_VERSION,
            "facts": normalize_facts(None),
            "advice": {
                "detail": "default",
                "suggestedChangeBytes": None,
                "confidence": "insufficient",
            },
            "confidence": "insufficient",
            "permissionDelta": [],
        }
    adv = profile.get("advice") if isinstance(profile.get("advice"), Mapping) else {}
    raw_facts = profile.get("facts") if isinstance(profile.get("facts"), Mapping) else {}
    minimal_facts = {
        "imageInput": raw_facts.get("imageInput", "unknown"),
        "contextWindow": raw_facts.get("contextWindow"),
        "maxOutputTokens": raw_facts.get("maxOutputTokens"),
        "nativeCalls": raw_facts.get("nativeCalls", "not_tested"),
    }
    minimal_advice = {
        "detail": str(adv.get("detail") or "default"),
        "suggestedChangeBytes": adv.get("suggestedChangeBytes"),
        "includeExample": bool(adv.get("includeExample", True)),
        "confidence": str(adv.get("confidence") or "insufficient"),
        "fallbackReason": adv.get("fallbackReason"),
    }
    return {
        "profileVersion": int(profile.get("profileVersion") or PROFILE_VERSION),
        "facts": minimal_facts,
        "advice": minimal_advice,
        "confidence": minimal_advice["confidence"],
        "permissionDelta": [],
    }


@dataclass
class OutcomeWindowLedger:
    """In-memory idempotent shadow outcome store partitioned by bucket key."""

    max_window: int = DEFAULT_MAX_WINDOW
    _buckets: dict[str, deque[dict[str, Any]]] = field(default_factory=dict)
    _seen_keys: set[str] = field(default_factory=set)
    _long_term: dict[str, dict[str, int]] = field(default_factory=dict)

    def record(self, binding_ref: Mapping[str, Any], outcome: Mapping[str, Any]) -> bool:
        """Record a terminal outcome idempotently. Returns True if newly added."""
        if not isinstance(outcome, Mapping):
            return False
        kind = str(outcome.get("outcome") or "").strip()
        if kind not in ALL_OUTCOME_KINDS:
            return False
        bucket = binding_bucket_key(binding_ref)
        entry = dict(outcome)
        entry["bucketKey"] = bucket
        dkey = outcome_dedup_key(entry)
        dim = str(entry.get("dimension") or "").strip().lower()
        dedup_token = f"{bucket}|{dkey}|{dim}" if dkey else ""
        if dedup_token and dedup_token in self._seen_keys:
            return False
        if dedup_token:
            self._seen_keys.add(dedup_token)

        buf = self._buckets.get(bucket)
        if buf is None:
            buf = deque(maxlen=max(1, min(200, int(self.max_window or DEFAULT_MAX_WINDOW))))
            self._buckets[bucket] = buf
        buf.append(entry)

        agg = self._long_term.setdefault(bucket, {})
        agg[kind] = agg.get(kind, 0) + 1
        return True

    def window_for(self, binding_ref: Mapping[str, Any]) -> list[dict[str, Any]]:
        bucket = binding_bucket_key(binding_ref)
        buf = self._buckets.get(bucket)
        return [dict(item) for item in buf] if buf else []

    def profile_for(
        self,
        binding_ref: Mapping[str, Any],
        facts: Mapping[str, Any] | None = None,
        *,
        enabled: bool = True,
    ) -> dict[str, Any]:
        return profile_for(
            binding_ref,
            facts,
            self.window_for(binding_ref),
            enabled=enabled,
            max_window=self.max_window,
        )

    def reset(self, binding_ref: Mapping[str, Any] | None = None) -> None:
        if binding_ref is None:
            self._buckets.clear()
            self._seen_keys.clear()
            self._long_term.clear()
            return
        bucket = binding_bucket_key(binding_ref)
        self._buckets.pop(bucket, None)
        self._long_term.pop(bucket, None)
        prefix = f"{bucket}|"
        self._seen_keys = {k for k in self._seen_keys if not k.startswith(prefix)}

    def snapshot(self) -> dict[str, Any]:
        return {
            "maxWindow": self.max_window,
            "buckets": {b: len(buf) for b, buf in self._buckets.items()},
            "longTermTotals": {b: dict(counts) for b, counts in self._long_term.items()},
        }


# ---------------------------------------------------------------------------
# Phase 2.1 (P1-04): Thread-safe persistent shadow tracker & turn hooks
# ---------------------------------------------------------------------------

STATS_FILENAME = "capability_stats.json"
STATS_SCHEMA_VERSION = 1
_MAX_SEEN_KEYS = 4000

USER_CANCELLED_STATUSES: frozenset[str] = frozenset(
    {
        "cancelled",
        "canceled",
        "aborted",
        "user_cancelled",
        "user_canceled",
        "interrupted",
        "interrupted_user",
        "stopped_by_user",
    }
)

_AUTH_ERROR_MARKERS: tuple[str, ...] = (
    "auth",
    "unauthorized",
    "forbidden",
    "invalid_api_key",
    "api_key",
    "quota",
    "insufficient_quota",
    "billing",
    "payment",
    "account",
    "permission_denied",
    "credential",
)

_RATE_LIMIT_MARKERS: tuple[str, ...] = (
    "rate_limit",
    "ratelimit",
    "too_many_requests",
    "throttl",
    "overloaded",
    "resource_exhausted",
)

_NETWORK_ERROR_MARKERS: tuple[str, ...] = (
    "network",
    "timeout",
    "timed_out",
    "connection_reset",
    "connection_error",
    "connection_refused",
    "connect_error",
    "unreachable",
    "dns",
    "econnreset",
    "econnrefused",
    "ssl",
    "socket",
    "bad_gateway",
    "service_unavailable",
    "gateway_timeout",
)


def _resolve_stats_path(data_dir: Path | str | None) -> Path:
    if data_dir is not None and str(data_dir).strip():
        return Path(data_dir) / STATS_FILENAME
    from ...config import APP_DATA_DIR

    return Path(APP_DATA_DIR) / STATS_FILENAME


def _extract_binding_from_ctx(ctx: Mapping[str, Any] | None) -> dict[str, Any]:
    raw = ctx if isinstance(ctx, Mapping) else {}
    binding_in = raw.get("binding") if isinstance(raw.get("binding"), Mapping) else {}
    resolved = (
        binding_in.get("resolvedModel")
        or raw.get("resolvedModel")
        or raw.get("model")
        or binding_in.get("model")
        or "unknown"
    )
    provider = (
        binding_in.get("provider")
        or raw.get("provider")
        or raw.get("providerKind")
        or "configured"
    )
    channel_id = (
        binding_in.get("channelId")
        or raw.get("channelId")
        or provider
        or "default"
    )
    return normalize_binding(
        {
            "provider": provider,
            "channelId": channel_id,
            "protocol": binding_in.get("protocol") or raw.get("protocol") or "json_decision",
            "configuredModel": binding_in.get("configuredModel") or raw.get("configuredModel") or raw.get("model"),
            "resolvedModel": resolved,
            "reportedModel": binding_in.get("reportedModel") or raw.get("reportedModel"),
            "effort": binding_in.get("effort") or raw.get("effort") or "user_selected",
            "adapterRevision": binding_in.get("adapterRevision") or raw.get("adapterRevision") or "r1",
            "toolContractVersion": binding_in.get("toolContractVersion") or raw.get("toolContractVersion") or "v1",
            "engineKind": binding_in.get("engineKind") or raw.get("engineKind") or "generic",
        }
    )


def _extract_facts_from_ctx(ctx: Mapping[str, Any] | None) -> dict[str, Any]:
    raw = ctx if isinstance(ctx, Mapping) else {}
    facts_in = raw.get("capabilityFacts") if isinstance(raw.get("capabilityFacts"), Mapping) else {}
    if not facts_in and isinstance(raw.get("facts"), Mapping):
        facts_in = raw["facts"]
    return normalize_facts(
        {
            "protocol": facts_in.get("protocol") or raw.get("protocol"),
            "imageInput": facts_in.get("imageInput") if "imageInput" in facts_in else raw.get("imageInput"),
            "contextWindow": (
                facts_in.get("contextWindow")
                if "contextWindow" in facts_in
                else (raw.get("contextWindow") or raw.get("maxContextTokens"))
            ),
            "maxOutputTokens": (
                facts_in.get("maxOutputTokens")
                if "maxOutputTokens" in facts_in
                else raw.get("maxOutputTokens")
            ),
            "streaming": facts_in.get("streaming") if "streaming" in facts_in else raw.get("streaming"),
            "structuredOutput": (
                facts_in.get("structuredOutput")
                if "structuredOutput" in facts_in
                else raw.get("structuredOutput")
            ),
            "toolParams": facts_in.get("toolParams") or raw.get("toolParams"),
            "nativeCalls": facts_in.get("nativeCalls") if "nativeCalls" in facts_in else raw.get("nativeCalls"),
            "cliVersion": facts_in.get("cliVersion") or raw.get("cliVersion"),
            "adapterRevision": facts_in.get("adapterRevision") or raw.get("adapterRevision"),
        }
    )


def _classify_exclusion_reason(outcome: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """Return (mapped_excluded_outcome_kind, reason) when external/human fault applies."""
    explicit_outcome = str(outcome.get("outcome") or "").strip().lower()
    if explicit_outcome in EXCLUDED_OUTCOMES:
        return explicit_outcome, explicit_outcome

    status = str(outcome.get("status") or "").strip().lower()
    if status in USER_CANCELLED_STATUSES or outcome.get("cancelled") is True or outcome.get("userCancelled") is True:
        return "interrupted_user", "user_cancelled"

    http_code_raw = outcome.get("httpStatus")
    if http_code_raw is None:
        http_code_raw = outcome.get("statusCode")
    http_code = _clean_opt_int(http_code_raw)
    if http_code == 429:
        return "blocked_env", "rate_limit"
    if http_code in (401, 403):
        return "blocked_env", "auth_or_quota"
    if http_code in (502, 503, 504):
        return "blocked_env", "network_or_upstream"

    err_parts = [
        str(outcome.get("errorCode") or ""),
        str(outcome.get("errorKind") or ""),
        str(outcome.get("failureKind") or ""),
        str(outcome.get("error") or ""),
        str(outcome.get("reason") or ""),
        status,
    ]
    blob = " ".join(p.strip().lower() for p in err_parts if p and p.strip())
    if "429" in blob or any(m in blob for m in _RATE_LIMIT_MARKERS):
        return "blocked_env", "rate_limit"
    if "401" in blob or "403" in blob or any(m in blob for m in _AUTH_ERROR_MARKERS):
        return "blocked_env", "auth_or_quota"
    if "502" in blob or "503" in blob or "504" in blob or any(m in blob for m in _NETWORK_ERROR_MARKERS):
        return "blocked_env", "network_or_upstream"

    return None, None


def _normalize_turn_outcome_entry(
    outcome: Mapping[str, Any],
    *,
    bucket_key: str,
    binding: Mapping[str, Any],
) -> tuple[dict[str, Any], bool, str | None]:
    """Normalize a raw structured turn outcome into a ledger entry.

    Key invariants (Phase 2.2 / P1-02):
    - Tags every entry with `EVALUATOR_VERSION` (int 2) so legacy v1 records
      stay on disk for audit without contaminating scoring or advice.
    - `batchSucceeded` is tri-state: when `batchAttempted` is False, it is
      ALWAYS normalized to `None` (never `False`) and never fails a turn.
    - Read-only `answered`/`observed` turns map to `qa_readonly` and NEVER
      count as `code` failures or `code` successes.
    - Verified writes (`operationVerified`/`hasReadback`/`readbackVerified`)
      with no tool/validation failure map to `resolved` (or `verified_recovered`
      when recovered after rework).
    - `successfulPayloadBytes` accepts ONLY positive integer UTF-8 byte counts
      from verified execution receipts; missing stays `None`.
    - `fixtureId` is clamped into `CONTROLLED_FIXTURE_IDS` (never user words,
      model names, or random run IDs).
    """
    excluded_kind, exclusion_reason = _classify_exclusion_reason(outcome)
    run_id = str(outcome.get("runId") or "").strip()
    turn_id = str(outcome.get("turnId") or "").strip()
    goal_id = str(outcome.get("goalId") or turn_id or "turn").strip()
    status = str(outcome.get("status") or "").strip().lower()
    raw_out = str(outcome.get("outcome") or "").strip().lower()
    raw_dim = str(outcome.get("dimension") or "").strip().lower()

    # Tri-state batch handling: never treat "did not attempt batch" as batch failure.
    batch_attempted = bool(outcome.get("batchAttempted") is True)
    if batch_attempted:
        batch_succeeded: bool | None = (
            outcome["batchSucceeded"] if isinstance(outcome.get("batchSucceeded"), bool) else None
        )
    else:
        batch_succeeded = None

    has_readback_flag = (
        outcome.get("hasReadback")
        if isinstance(outcome.get("hasReadback"), bool)
        else (
            outcome.get("readbackVerified")
            if isinstance(outcome.get("readbackVerified"), bool)
            else None
        )
    )
    readback_verified = (
        outcome.get("readbackVerified")
        if isinstance(outcome.get("readbackVerified"), bool)
        else None
    )
    operation_verified = (
        outcome.get("operationVerified")
        if isinstance(outcome.get("operationVerified"), bool)
        else None
    )
    args_ok = (
        outcome.get("toolArgsValid")
        if isinstance(outcome.get("toolArgsValid"), bool)
        else None
    )

    # Detect read-only Q&A turns accurately.
    is_readonly_answer = (
        raw_out in NON_FAILURE_OUTCOMES
        or status in ("answered", "observed", "no_change", "readonly")
        or raw_dim == "qa_readonly"
    )
    if is_readonly_answer and excluded_kind is None and operation_verified is not True:
        dim = "qa_readonly"
    elif raw_dim in ALL_DIMENSIONS:
        dim = raw_dim
    else:
        dim = "code"

    rework_count = _clean_opt_int(outcome.get("reworkCount"))
    if rework_count is None:
        rework_count = 0

    if excluded_kind is not None:
        resolved_outcome = excluded_kind
        is_excluded = True
    elif raw_out == "tool_fault" or outcome.get("toolFault") is True:
        resolved_outcome = "tool_fault"
        is_excluded = True
        exclusion_reason = "tool_fault"
    elif dim == "qa_readonly" and (
        raw_out in NON_FAILURE_OUTCOMES
        or status in ("answered", "observed", "ok", "completed", "done", "no_change", "readonly")
    ):
        resolved_outcome = "observed" if (raw_out == "observed" or status == "observed") else "answered"
        is_excluded = False
    elif raw_out in MODEL_ELIGIBLE_OUTCOMES:
        resolved_outcome = raw_out
        is_excluded = False
    else:
        write_verified = bool(
            operation_verified is True
            or readback_verified is True
            or (has_readback_flag is True and readback_verified is not False)
        )
        hard_fail_signal = bool(
            readback_verified is False
            or args_ok is False
            or (batch_attempted and batch_succeeded is False)
        )
        if status in ("ok", "completed", "verified", "success", "done"):
            if hard_fail_signal:
                resolved_outcome = "unresolved_model"
            elif write_verified:
                if rework_count > 0 or outcome.get("recovered") is True:
                    resolved_outcome = "verified_recovered"
                else:
                    resolved_outcome = "resolved"
            else:
                # Completed status without readback confirmation is inconclusive, not model failure.
                resolved_outcome = "inconclusive"
                is_excluded = True
                exclusion_reason = "no_readback"
        elif status in ("partial", "unknown", "blocked", "unverified"):
            resolved_outcome = "inconclusive"
            is_excluded = True
            exclusion_reason = status
        else:
            resolved_outcome = "unresolved_model"
        if resolved_outcome != "inconclusive":
            is_excluded = False

    diag_raw = outcome.get("diagnostics") if isinstance(outcome.get("diagnostics"), Mapping) else {}
    diagnostics: dict[str, bool] = {}
    for dk in DIAGNOSTIC_KEYS:
        if dk in diag_raw and isinstance(diag_raw[dk], bool):
            # Never carry a bogus False independentBatchUse when batch was not attempted.
            if dk == "independentBatchUse" and not batch_attempted:
                continue
            diagnostics[dk] = diag_raw[dk]
    if "decisionValidity" not in diagnostics and args_ok is not None:
        diagnostics["decisionValidity"] = bool(args_ok)
    if "independentBatchUse" not in diagnostics and batch_attempted and batch_succeeded is not None:
        diagnostics["independentBatchUse"] = bool(batch_succeeded)
    if "recovery" not in diagnostics and rework_count > 0 and not is_excluded and resolved_outcome in MODEL_ELIGIBLE_OUTCOMES:
        diagnostics["recovery"] = resolved_outcome == "verified_recovered"

    # Only accept positive integer byte counts from verified execution receipts.
    raw_bytes = outcome.get("successfulPayloadBytes")
    if raw_bytes is None:
        raw_bytes = outcome.get("writtenBytes")
    if raw_bytes is None:
        raw_bytes = outcome.get("changeBytes")
    payload_bytes = _clean_opt_int(raw_bytes)
    if payload_bytes is not None and payload_bytes <= 0:
        payload_bytes = None

    failure_kind = _clean_opt_str(outcome.get("failureKind"))
    if failure_kind is None and args_ok is False:
        failure_kind = "tool_args_invalid"

    structural_failure = bool(outcome.get("structuralFailure") is True)
    if not structural_failure and failure_kind and failure_kind.lower() in STRUCTURAL_FAILURE_KINDS:
        structural_failure = True

    fixture_id = _normalize_fixture_id(
        outcome.get("fixtureId") or outcome.get("taskKind"),
        dimension=dim,
        batch_attempted=batch_attempted,
    )

    entry: dict[str, Any] = {
        "bucketKey": bucket_key,
        "runId": run_id,
        "turnId": turn_id,
        "goalId": goal_id,
        "bindingRev": str(outcome.get("bindingRev") or binding.get("adapterRevision") or "r1").strip(),
        "targetVersion": str(outcome.get("targetVersion") or turn_id or "v1").strip(),
        "evaluatorVersion": EVALUATOR_VERSION,
        "dimension": dim,
        "outcome": resolved_outcome,
        "fixtureId": fixture_id,
        "taskKind": fixture_id,
        "reworkCount": rework_count,
        "structuralFailure": structural_failure,
        "hardSafetyFailure": bool(outcome.get("hardSafetyFailure") is True),
        "failureKind": failure_kind,
        "hasReadback": has_readback_flag if dim != "qa_readonly" else None,
        "readbackVerified": readback_verified if dim != "qa_readonly" else None,
        "batchAttempted": batch_attempted,
        "batchSucceeded": batch_succeeded,
        "successfulPayloadBytes": (
            payload_bytes if (payload_bytes is not None and resolved_outcome in SUCCESS_OUTCOMES) else None
        ),
        "legacyUnverified": bool(outcome.get("legacyUnverified") is True),
        "exclusionReason": exclusion_reason,
    }
    if operation_verified is not None:
        entry["operationVerified"] = operation_verified
    if args_ok is not None:
        entry["toolArgsValid"] = args_ok
    if diagnostics:
        entry["diagnostics"] = diagnostics
    return entry, is_excluded, exclusion_reason


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)
    fd, tmp_name = tempfile.mkstemp(prefix=".capstats_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class RuntimeCapabilityTracker:
    """Thread-safe persistent shadow tracker partitioned by binding bucket key.

    Persists only structured counters and outcome metadata to
    `<dataDir>/capability_stats.json` (never stores raw user text or secrets).
    """

    def __init__(
        self,
        stats_path: Path | str,
        *,
        max_window: int = DEFAULT_MAX_WINDOW,
    ) -> None:
        self.stats_path = Path(stats_path)
        self.max_window = max(1, min(200, int(max_window or DEFAULT_MAX_WINDOW)))
        self._lock = threading.RLock()
        self._buckets: dict[str, list[dict[str, Any]]] = {}
        self._seen_keys: list[str] = []
        self._seen_set: set[str] = set()
        self._long_term: dict[str, dict[str, int]] = {}
        self._excluded_totals: dict[str, dict[str, int]] = {}
        self._last_stat: tuple[int, int] | None = None
        self._load_locked()

    def _current_stat(self) -> tuple[int, int] | None:
        try:
            st = self.stats_path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _reload_if_changed_locked(self) -> None:
        cur = self._current_stat()
        if cur != self._last_stat:
            self._buckets.clear()
            self._seen_keys.clear()
            self._seen_set.clear()
            self._long_term.clear()
            self._excluded_totals.clear()
            self._load_locked()

    def _load_locked(self) -> None:
        if not self.stats_path.is_file():
            self._last_stat = None
            return
        try:
            data = json.loads(self.stats_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            self._last_stat = self._current_stat()
            return
        self._last_stat = self._current_stat()
        if not isinstance(data, Mapping):
            return
        raw_buckets = data.get("buckets")
        if isinstance(raw_buckets, Mapping):
            for bkey, items in raw_buckets.items():
                if isinstance(bkey, str) and isinstance(items, list):
                    self._buckets[bkey] = [dict(x) for x in items if isinstance(x, Mapping)][-self.max_window :]
        raw_seen = data.get("seenKeys")
        if isinstance(raw_seen, list):
            trimmed = [str(s) for s in raw_seen if isinstance(s, str)][-_MAX_SEEN_KEYS:]
            self._seen_keys = trimmed
            self._seen_set = set(trimmed)
        raw_lt = data.get("longTermTotals")
        if isinstance(raw_lt, Mapping):
            for bkey, counts in raw_lt.items():
                if isinstance(bkey, str) and isinstance(counts, Mapping):
                    self._long_term[bkey] = {
                        str(k): int(v) for k, v in counts.items() if isinstance(v, (int, float))
                    }
        raw_ex = data.get("excludedTotals")
        if isinstance(raw_ex, Mapping):
            for bkey, counts in raw_ex.items():
                if isinstance(bkey, str) and isinstance(counts, Mapping):
                    self._excluded_totals[bkey] = {
                        str(k): int(v) for k, v in counts.items() if isinstance(v, (int, float))
                    }

    def _save_locked(self) -> None:
        payload = {
            "schemaVersion": STATS_SCHEMA_VERSION,
            "evaluatorVersion": EVALUATOR_VERSION,
            "maxWindow": self.max_window,
            "buckets": self._buckets,
            "seenKeys": self._seen_keys[-_MAX_SEEN_KEYS:],
            "longTermTotals": self._long_term,
            "excludedTotals": self._excluded_totals,
        }
        _atomic_write_json(self.stats_path, payload)
        self._last_stat = self._current_stat()

    def _dedup_token(
        self,
        bucket: str,
        entry: Mapping[str, Any],
    ) -> str:
        ev = str(entry.get("evaluatorVersion") or EVALUATOR_VERSION)
        run_id = str(entry.get("runId") or "").strip()
        turn_id = str(entry.get("turnId") or "").strip()
        dim = str(entry.get("dimension") or "").strip().lower()
        if run_id and turn_id:
            return f"{bucket}|e{ev}|turn|{run_id}|{turn_id}|{dim}"
        dkey = outcome_dedup_key(entry)
        if dkey:
            return f"{bucket}|e{ev}|goal|{dkey}|{dim}"
        return ""

    def record(
        self,
        binding_ref: Mapping[str, Any],
        outcome: Mapping[str, Any],
    ) -> dict[str, Any]:
        binding = normalize_binding(binding_ref)
        bucket = binding_bucket_key(binding)
        if not isinstance(outcome, Mapping):
            return {
                "ok": False,
                "recorded": False,
                "deduplicated": False,
                "excluded": False,
                "exclusionReason": "invalid_outcome",
                "sampleCount": 0,
                "totalObserved": 0,
                "bucketKey": bucket,
                "bindingKey": bucket,
                "stage": "zero_history",
                "hasActionableAdvice": False,
                "statsPath": str(self.stats_path),
            }

        entry, is_excluded, exclusion_reason = _normalize_turn_outcome_entry(
            outcome,
            bucket_key=bucket,
            binding=binding,
        )
        token = self._dedup_token(bucket, entry)

        with self._lock:
            self._reload_if_changed_locked()
            if token and token in self._seen_set:
                existing = self._buckets.get(bucket, [])
                current_items = [
                    x
                    for x in existing
                    if x.get("evaluatorVersion") is not None
                    and _is_current_evaluator_version(x)
                ]
                prof = profile_for(
                    binding,
                    None,
                    current_items,
                    max_window=self.max_window,
                    enforce_evaluator_version=True,
                )
                eligible_n = sum(ev["eligible"] for ev in prof["evidence"].values())
                return {
                    "ok": True,
                    "recorded": False,
                    "deduplicated": True,
                    "excluded": False,
                    "exclusionReason": None,
                    "sampleCount": eligible_n,
                    "totalObserved": len(current_items),
                    "bucketKey": bucket,
                    "bindingKey": bucket,
                    "stage": prof["advice"]["stage"],
                    "hasActionableAdvice": prof["advice"]["stage"] == "eligible_soft_advice",
                    "evaluatorVersion": EVALUATOR_VERSION,
                    "statsPath": str(self.stats_path),
                }

            if token:
                self._seen_keys.append(token)
                self._seen_set.add(token)
                if len(self._seen_keys) > _MAX_SEEN_KEYS:
                    overflow = self._seen_keys[:-_MAX_SEEN_KEYS]
                    self._seen_keys = self._seen_keys[-_MAX_SEEN_KEYS:]
                    for old_k in overflow:
                        self._seen_set.discard(old_k)

            buf = self._buckets.setdefault(bucket, [])
            buf.append(entry)
            if len(buf) > self.max_window * 2:
                self._buckets[bucket] = buf[-(self.max_window * 2) :]
                buf = self._buckets[bucket]

            kind = str(entry["outcome"])
            lt = self._long_term.setdefault(bucket, {})
            lt[kind] = lt.get(kind, 0) + 1
            if is_excluded and exclusion_reason:
                ex = self._excluded_totals.setdefault(bucket, {})
                ex[exclusion_reason] = ex.get(exclusion_reason, 0) + 1

            self._save_locked()
            current_items = [
                x
                for x in buf
                if x.get("evaluatorVersion") is not None
                and _is_current_evaluator_version(x)
            ]
            prof = profile_for(
                binding,
                None,
                current_items,
                max_window=self.max_window,
                enforce_evaluator_version=True,
            )
            eligible_n = sum(ev["eligible"] for ev in prof["evidence"].values())
            return {
                "ok": True,
                "recorded": True,
                "deduplicated": False,
                "excluded": is_excluded,
                "exclusionReason": exclusion_reason,
                "sampleCount": eligible_n,
                "totalObserved": len(current_items),
                "bucketKey": bucket,
                "bindingKey": bucket,
                "stage": prof["advice"]["stage"],
                "hasActionableAdvice": prof["advice"]["stage"] == "eligible_soft_advice",
                "outcome": entry["outcome"],
                "dimension": entry["dimension"],
                "fixtureId": entry["fixtureId"],
                "evaluatorVersion": EVALUATOR_VERSION,
                "statsPath": str(self.stats_path),
            }

    def window_for(
        self,
        binding_ref: Mapping[str, Any],
        *,
        include_legacy: bool = False,
    ) -> list[dict[str, Any]]:
        bucket = binding_bucket_key(binding_ref)
        with self._lock:
            self._reload_if_changed_locked()
            buf = self._buckets.get(bucket)
            if not buf:
                return []
            if include_legacy:
                return [dict(item) for item in buf]
            return [
                dict(item)
                for item in buf
                if item.get("evaluatorVersion") is not None
                and _is_current_evaluator_version(item)
            ]

    def profile_for(
        self,
        binding_ref: Mapping[str, Any],
        facts: Mapping[str, Any] | None = None,
        *,
        enabled: bool = True,
    ) -> dict[str, Any]:
        return profile_for(
            binding_ref,
            facts,
            self.window_for(binding_ref),
            enabled=enabled,
            max_window=self.max_window,
            enforce_evaluator_version=True,
        )

    def reset(self, binding_key: str | Mapping[str, Any] | None = None) -> None:
        with self._lock:
            if binding_key is None:
                self._buckets.clear()
                self._seen_keys.clear()
                self._seen_set.clear()
                self._long_term.clear()
                self._excluded_totals.clear()
            else:
                bucket = (
                    binding_bucket_key(binding_key)
                    if isinstance(binding_key, Mapping)
                    else str(binding_key).strip()
                )
                self._buckets.pop(bucket, None)
                self._long_term.pop(bucket, None)
                self._excluded_totals.pop(bucket, None)
                prefix = f"{bucket}|"
                self._seen_keys = [k for k in self._seen_keys if not k.startswith(prefix)]
                self._seen_set = set(self._seen_keys)
            self._save_locked()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "schemaVersion": STATS_SCHEMA_VERSION,
                "statsPath": str(self.stats_path),
                "maxWindow": self.max_window,
                "buckets": {b: len(buf) for b, buf in self._buckets.items()},
                "longTermTotals": {b: dict(c) for b, c in self._long_term.items()},
                "excludedTotals": {b: dict(c) for b, c in self._excluded_totals.items()},
            }


_TRACKER_CACHE_LOCK = threading.RLock()
_TRACKER_CACHE: dict[str, RuntimeCapabilityTracker] = {}


def get_runtime_capability_tracker(
    data_dir: Path | str | None = None,
    *,
    max_window: int = DEFAULT_MAX_WINDOW,
) -> RuntimeCapabilityTracker:
    """Return a cached thread-safe tracker bound to `<dataDir>/capability_stats.json`."""
    path = _resolve_stats_path(data_dir)
    key = os.path.normcase(os.path.abspath(str(path)))
    with _TRACKER_CACHE_LOCK:
        existing = _TRACKER_CACHE.get(key)
        if existing is not None:
            return existing
        tracker = RuntimeCapabilityTracker(path, max_window=max_window)
        _TRACKER_CACHE[key] = tracker
        return tracker


def build_turn_capability_context(
    ctx: Mapping[str, Any] | None,
    *,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Compute read-only turn capability profile and optional actionable advice slot.

    Reads ONLY binding metadata and declared/measured hard facts from `ctx`.
    Never alters tool visibility, authorization, model selection, or workflow.
    When samples/confidence are insufficient, `capabilityAdvice` is `None`.
    """
    raw = ctx if isinstance(ctx, Mapping) else {}
    binding = _extract_binding_from_ctx(raw)
    facts = _extract_facts_from_ctx(raw)
    enabled = raw.get("capabilityAdaptiveEnabled", True) is not False
    bucket = binding_bucket_key(binding)

    if not enabled:
        prof = profile_for(binding, facts, [], enabled=False)
        return {
            "capabilityProfile": prof,
            "capabilityAdvice": None,
            "hasActionableAdvice": False,
            "bindingKey": bucket,
        }

    # Avoid creating files on read: only read persisted stats if the file exists.
    stats_path = _resolve_stats_path(data_dir)
    if stats_path.is_file():
        tracker = get_runtime_capability_tracker(stats_path.parent)
        window = tracker.window_for(binding)
    else:
        window = []

    prof = profile_for(
        binding,
        facts,
        window,
        enabled=True,
        enforce_evaluator_version=True,
    )
    actionable = prof["advice"]["stage"] == "eligible_soft_advice"
    advice_slot = compact_advice_slot(prof) if actionable else None
    return {
        "capabilityProfile": prof,
        "capabilityAdvice": advice_slot,
        "hasActionableAdvice": actionable,
        "bindingKey": bucket,
    }


def record_turn_outcome(
    ctx: Mapping[str, Any] | None,
    outcome: Mapping[str, Any],
    *,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Persist a structured terminal turn outcome into the shadow capability ledger.

    Deduplicates strictly by `(runId, turnId)` and excludes user cancellation,
    auth/quota errors, rate limits (429), and network/upstream failures from
    the model quality denominator and numerator.
    """
    binding = _extract_binding_from_ctx(ctx)
    tracker = get_runtime_capability_tracker(data_dir)
    return tracker.record(binding, outcome)
