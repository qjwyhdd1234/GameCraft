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
from typing import Any, Mapping, Sequence

PROFILE_VERSION = 1
DEFAULT_MAX_WINDOW = 50
DEFAULT_Z_95 = 1.96

DIMENSIONS: tuple[str, ...] = ("code", "spatial", "visual", "tool_use")

MODEL_ELIGIBLE_OUTCOMES: frozenset[str] = frozenset(
    {"verified_first", "verified_recovered", "unresolved_model"}
)
EXCLUDED_OUTCOMES: frozenset[str] = frozenset(
    {"blocked_env", "denied_expected", "interrupted_user", "inconclusive"}
)
ALL_OUTCOME_KINDS: frozenset[str] = MODEL_ELIGIBLE_OUTCOMES | EXCLUDED_OUTCOMES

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


def outcome_dedup_key(record: Mapping[str, Any]) -> str:
    """Idempotent deduplication key scoped to a verifiable goal revision."""
    parts = (
        str(record.get("runId") or "").strip(),
        str(record.get("goalId") or "").strip(),
        str(record.get("bindingRev") or record.get("bucketKey") or "").strip(),
        str(record.get("targetVersion") or "").strip(),
        str(record.get("evaluatorVersion") or "e1").strip(),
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
) -> list[dict[str, Any]]:
    """Filter valid, bucket-matched outcomes and deduplicate by goal key."""
    if not outcome_window:
        return []
    deduped: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for raw in outcome_window:
        if not isinstance(raw, Mapping):
            continue
        outcome = str(raw.get("outcome") or "").strip()
        if outcome not in ALL_OUTCOME_KINDS:
            continue
        # Legacy records without provenance/readback cannot promote advice.
        if raw.get("legacyUnverified") is True or raw.get("hasReadback") is False:
            if outcome in ("verified_first", "verified_recovered"):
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
    verified_first = sum(1 for r in window if r.get("outcome") == "verified_first")
    verified_recovered = sum(1 for r in window if r.get("outcome") == "verified_recovered")
    unresolved_model = sum(1 for r in window if r.get("outcome") == "unresolved_model")
    fixtures = {
        str(r.get("fixtureId") or "").strip()
        for r in window
        if str(r.get("fixtureId") or "").strip()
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
        if r.get("outcome") in ("verified_first", "verified_recovered")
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
        if r.get("outcome") in ("verified_first", "verified_recovered"):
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
