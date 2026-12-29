"""Batch 3.4 A1 & Phase 2 B-02 Telemetry: timing unions, milestones, and field-level usage tracking."""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any


_SAFE_MILESTONE_KINDS: frozenset[str] = frozenset({"text", "diff", "preview", "error"})
_R1_STAGE_KEYS: tuple[str, ...] = (
    "adapterInitMs",
    "processSpawnMs",
    "sessionResumeMs",
    "connectionAcquireMs",
    "promptBuildMs",
    "promptSerializeMs",
    "firstTransportEventMs",
    "ttftMs",
    "firstUsefulEventMs",
    "firstToolCallMs",
    "toolRoundTripMs",
    "modelTotalMs",
    "hostOverheadMs",
    "totalTurnMs",
    "cancelToStoppedMs",
)
_R1_STAGE_KEY_SET: frozenset[str] = frozenset(_R1_STAGE_KEYS)
_SAFE_EVENT_NAMES: frozenset[str] = frozenset(
    {
        "requestAccepted",
        "scopeReady",
        "contextReady",
        "sendStart",
        "firstTransportChunk",
        "firstModelText",
        "decisionParsed",
        "firstToolResult",
        "previewServerReady",
        "isolatedRenderVerified",
        "frameVisible",
        "interactionObserved",
        "goalVerified",
        "delivered",
    }
)


def _merge_interval_union_ms(intervals: list[tuple[float, float]]) -> float:
    """Return the merged union length of (start, end) intervals in milliseconds."""
    valid = sorted((s, e) for s, e in intervals if e > s)
    if not valid:
        return 0.0
    merged_start, merged_end = valid[0]
    union_span = 0.0
    for s, e in valid[1:]:
        if s <= merged_end:
            if e > merged_end:
                merged_end = e
        else:
            union_span += merged_end - merged_start
            merged_start, merged_end = s, e
    union_span += merged_end - merged_start
    return round(max(0.0, union_span * 1000.0), 2)


def _nonneg_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = int(val)
    except (TypeError, ValueError):
        return None
    return max(0, num)


def _field_status(values: list[int | None]) -> str:
    if not values:
        return "unknown"
    known_count = sum(1 for v in values if v is not None)
    if known_count == 0:
        return "unknown"
    if known_count == len(values):
        return "known"
    return "partial"


@dataclass
class ToolSpan:
    tool: str
    effect: str
    started_at: float
    ended_at: float = 0.0
    ok: bool = True
    batch_id: str = ""
    cache_hit: bool = False
    call_id: str = ""
    invalidated_reason: str = ""

    @property
    def duration_ms(self) -> float:
        if self.ended_at <= 0:
            return 0.0
        return round(max(0.0, (self.ended_at - self.started_at) * 1000.0), 2)


@dataclass
class ProviderSpan:
    provider: str
    model: str
    started_at: float
    ended_at: float = 0.0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cached_tokens: int | None = None
    cache_write_tokens: int | None = None
    invisible_tokens: int | None = None
    tool_bytes: int | None = None
    image_bytes: int | None = None
    usage_source: str = ""
    provider_reported: bool = False
    attempt_id: str = ""
    decision_step: int | None = None
    ok: bool = True
    spawn_ms: float | None = None
    first_transport_ms: float | None = None
    ttft_ms: float | None = None
    stream_tail_ms: float | None = None

    @property
    def usage_known(self) -> bool:
        return any(
            v is not None
            for v in (
                self.prompt_tokens,
                self.completion_tokens,
                self.cached_tokens,
                self.cache_write_tokens,
                self.invisible_tokens,
            )
        )

    @property
    def usage_field_status(self) -> dict[str, str]:
        return {
            "promptTokens": "known" if self.prompt_tokens is not None else "unknown",
            "completionTokens": "known" if self.completion_tokens is not None else "unknown",
            "cachedTokens": "known" if self.cached_tokens is not None else "unknown",
            "cacheWriteTokens": "known" if self.cache_write_tokens is not None else "unknown",
            "invisibleTokens": "known" if self.invisible_tokens is not None else "unknown",
            "toolBytes": "known" if self.tool_bytes is not None else "unknown",
            "imageBytes": "known" if self.image_bytes is not None else "unknown",
        }

    @property
    def latency_ms(self) -> float:
        if self.ended_at <= 0:
            return 0.0
        return round(max(0.0, (self.ended_at - self.started_at) * 1000.0), 2)


class TurnTelemetry:
    """Per-turn telemetry collector distinguishing first useful result, first user-visible milestone,
    interval unions, completion, invisible cost, and field-level usage certainty.

    Never stores raw prompts, source files, thinking text, API credentials, image bytes, or undoTokens.
    """

    def __init__(
        self,
        *,
        turn_id: str,
        project_id: str = "",
        request_id: str = "",
        run_id: str = "",
        enabled: bool = True,
        started_at: float | None = None,
    ) -> None:
        self.turn_id = str(turn_id or "")
        self.project_id = str(project_id or "")
        self.request_id = str(request_id or "")
        self.run_id = str(run_id or turn_id or "")
        self.enabled = bool(enabled)
        self.started_at = float(time.perf_counter() if started_at is None else started_at)
        self.first_useful_at: float | None = None
        self.first_user_visible_at: float | None = None
        self.milestone_kind: str = ""
        self.first_write_at: float | None = None
        self.first_build_at: float | None = None
        self.first_render_at: float | None = None
        self.first_interaction_verified_at: float | None = None
        self.first_playable_at: float | None = None
        self.completed_at: float | None = None
        self.tool_spans: list[ToolSpan] = []
        self.provider_spans: list[ProviderSpan] = []
        self.events_at: dict[str, float] = {"requestAccepted": self.started_at}
        self.cache_stats: dict[str, int] = {"hits": 0, "misses": 0, "revalidated": 0, "invalidated": 0}
        self.max_no_new_info_streak: int = 0
        self.post_reject_model_wait_ms: float | None = None
        self.post_reject_decisions: int = 0
        self.post_reject_tool_calls: int = 0
        self.post_reject_known_tokens: int | None = None
        self.obs_duplicate_calls: int = 0
        self.obs_covered_calls: int = 0
        self.obs_batch_has_new_info: bool | None = None
        self.obs_summary_enabled: bool = False
        self.last_segment_metrics: dict[str, Any] | None = None
        # R1 unified model binding & stage timing fields (additive; preserves all legacy summary keys).
        self.protocol: str | None = None
        self.effort: str | None = None
        self.effort_source: str | None = None
        self.tool_mode: str | None = None
        self.session_reused: bool | None = None
        self.extra_model_round_trips: int = 0
        self.error_category: str | None = None
        self.stage_ms: dict[str, float | None] = {k: None for k in _R1_STAGE_KEYS}
        # W2 Web verification telemetry fields
        self.verification_attempted: bool = False
        self.verification_id: str | None = None
        self.verification_result: str | None = None
        self.verification_error_code: str | None = None
        self.browser_exit_code: int | None = None
        self.cleanup_status: str | None = None
        self.browser_spawn_sec: float | None = None
        self.cdp_discover_sec: float | None = None
        self.micro_compacted_results: int = 0
        self.micro_compacted_saved_chars: int = 0
        self.truncated_tool_results: int = 0
        self.truncated_omitted_chars: int = 0

    def record_token_savings(
        self,
        *,
        micro_compacted_results: int = 0,
        micro_compacted_saved_chars: int = 0,
        truncated_tool_results: int = 0,
        truncated_omitted_chars: int = 0,
    ) -> None:
        if not self.enabled:
            return
        self.micro_compacted_results += max(0, int(micro_compacted_results or 0))
        self.micro_compacted_saved_chars += max(0, int(micro_compacted_saved_chars or 0))
        self.truncated_tool_results += max(0, int(truncated_tool_results or 0))
        self.truncated_omitted_chars += max(0, int(truncated_omitted_chars or 0))

    def record_web_verification(
        self,
        *,
        verification_id: str | None = None,
        result: str | None = None,
        error_code: str | None = None,
        browser_exit_code: int | None = None,
        cleanup_status: str | None = None,
        browser_spawn_sec: float | None = None,
        cdp_discover_sec: float | None = None,
        ok: bool = False,
    ) -> None:
        if not self.enabled:
            return
        self.verification_attempted = True
        if verification_id:
            self.verification_id = str(verification_id)[:64]
        if result:
            self.verification_result = str(result)[:64]
        self.verification_error_code = None if ok else (str(error_code)[:64] if error_code else None)
        if isinstance(browser_exit_code, int) and not isinstance(browser_exit_code, bool):
            self.browser_exit_code = browser_exit_code
        if cleanup_status:
            self.cleanup_status = str(cleanup_status)[:32]
        if isinstance(browser_spawn_sec, (int, float)) and not isinstance(browser_spawn_sec, bool):
            self.browser_spawn_sec = round(max(0.0, float(browser_spawn_sec)), 4)
        if isinstance(cdp_discover_sec, (int, float)) and not isinstance(cdp_discover_sec, bool):
            self.cdp_discover_sec = round(max(0.0, float(cdp_discover_sec)), 4)

    def record_model_binding(
        self,
        binding: Any = None,
        caps: Any = None,
        *,
        session_reused: bool | None = None,
        extra_model_round_trips: int | None = None,
    ) -> None:
        """Record sanitized R1 model binding metadata without storing secrets or prompts."""
        if not self.enabled:
            return

        def _get(obj: Any, *keys: str) -> Any:
            if obj is None:
                return None
            if isinstance(obj, dict):
                for k in keys:
                    if k in obj and obj[k] is not None:
                        return obj[k]
                return None
            for k in keys:
                val = getattr(obj, k, None)
                if val is not None:
                    return val
            return None

        proto = _get(binding, "protocol")
        if proto is not None:
            self.protocol = str(proto)[:64]
        eff = _get(binding, "effort")
        if eff is not None:
            self.effort = str(eff)[:32]
        eff_src = _get(binding, "effort_source", "effortSource")
        if eff_src is not None:
            self.effort_source = str(eff_src)[:32]
        tm = _get(binding, "tool_mode", "toolMode")
        if tm is not None:
            self.tool_mode = str(tm)[:32]
        elif caps is not None:
            native = _get(caps, "native_tool_calls", "nativeToolCalls")
            if isinstance(native, bool) and self.tool_mode is None:
                self.tool_mode = "native" if native else "compat_json"
        if isinstance(session_reused, bool):
            self.session_reused = session_reused
        if isinstance(extra_model_round_trips, int) and not isinstance(extra_model_round_trips, bool):
            self.extra_model_round_trips = max(0, extra_model_round_trips)

    def record_stage_ms(self, name: str, ms: float | int) -> None:
        """Record a non-negative R1 stage duration in milliseconds."""
        if not self.enabled or name not in _R1_STAGE_KEY_SET:
            return
        if isinstance(ms, bool) or not isinstance(ms, (int, float)):
            return
        val = float(ms)
        if val < 0.0:
            val = 0.0
        self.stage_ms[name] = round(val, 2)

    def record_error_category(self, cat: str | None) -> None:
        """Record a sanitized R1 error category code."""
        if not self.enabled:
            return
        text = str(cat or "").strip()[:64]
        self.error_category = text or None

    def to_dict(self) -> dict[str, Any]:
        return self.summary()

    def record_observation_metrics(
        self,
        *,
        duplicate_calls: int = 0,
        covered_calls: int = 0,
        batch_has_new_info: bool | None = None,
        enabled: bool = False,
    ) -> None:
        if not self.enabled:
            return
        self.obs_duplicate_calls = max(0, int(duplicate_calls or 0))
        self.obs_covered_calls = max(0, int(covered_calls or 0))
        self.obs_batch_has_new_info = batch_has_new_info if isinstance(batch_has_new_info, bool) else None
        self.obs_summary_enabled = bool(enabled)

    def record_payload_segments(self, segments: dict[str, Any] | None) -> None:
        """Store sanitized segment char/byte counts and stablePrefixRatio (never raw text)."""
        if not self.enabled or not isinstance(segments, dict):
            return
        raw_segs = segments.get("segments")
        safe_segs: dict[str, dict[str, int]] = {}
        if isinstance(raw_segs, dict):
            for name, stats in raw_segs.items():
                if isinstance(stats, dict):
                    safe_segs[str(name)[:32]] = {
                        "chars": max(0, int(stats.get("chars") or 0)),
                        "utf8Bytes": max(0, int(stats.get("utf8Bytes") or 0)),
                    }
        spr = segments.get("stablePrefixRatio")
        self.last_segment_metrics = {
            "isEstimated": True,
            "segments": safe_segs,
            "stablePrefixRatio": round(float(spr), 4) if isinstance(spr, (int, float)) and not isinstance(spr, bool) else None,
        }

    def record_loop_metrics(
        self,
        *,
        max_no_new_info_streak: int = 0,
        post_reject_model_wait_ms: float | None = None,
        post_reject_decisions: int = 0,
        post_reject_tool_calls: int = 0,
        post_reject_known_tokens: int | None = None,
    ) -> None:
        if not self.enabled:
            return
        self.max_no_new_info_streak = max(0, int(max_no_new_info_streak or 0))
        self.post_reject_model_wait_ms = (
            round(max(0.0, float(post_reject_model_wait_ms)), 2)
            if isinstance(post_reject_model_wait_ms, (int, float)) and not isinstance(post_reject_model_wait_ms, bool)
            else None
        )
        self.post_reject_decisions = max(0, int(post_reject_decisions or 0))
        self.post_reject_tool_calls = max(0, int(post_reject_tool_calls or 0))
        self.post_reject_known_tokens = _nonneg_int(post_reject_known_tokens)

    def mark_event(self, name: str, *, at: float | None = None) -> None:
        if not self.enabled or name not in _SAFE_EVENT_NAMES:
            return
        if name not in self.events_at:
            self.events_at[name] = float(time.perf_counter() if at is None else at)

    def mark_first_useful(self, *, at: float | None = None) -> None:
        if self.enabled and self.first_useful_at is None:
            self.first_useful_at = float(time.perf_counter() if at is None else at)

    def mark_first_user_visible(self, kind: str, *, at: float | None = None) -> None:
        """Record the first genuinely user-visible milestone (never read/cache hits)."""
        if not self.enabled or self.first_user_visible_at is not None:
            return
        norm_kind = str(kind or "").strip().lower()
        if norm_kind not in _SAFE_MILESTONE_KINDS:
            return
        self.first_user_visible_at = float(time.perf_counter() if at is None else at)
        self.milestone_kind = norm_kind

    def mark_milestone(self, name: str, *, at: float | None = None) -> None:
        if not self.enabled:
            return
        ts = float(time.perf_counter() if at is None else at)
        attr = {
            "write": "first_write_at",
            "build": "first_build_at",
            "render": "first_render_at",
            "interaction_verified": "first_interaction_verified_at",
            "playable": "first_playable_at",
        }.get(name)
        if attr and getattr(self, attr) is None:
            setattr(self, attr, ts)
        ev_map = {
            "render": "frameVisible",
            "interaction_verified": "interactionObserved",
        }
        if name in ev_map:
            self.mark_event(ev_map[name], at=ts)

    def record_cache_stats(self, *, hits: int = 0, misses: int = 0, revalidated: int = 0, invalidated: int = 0) -> None:
        if not self.enabled:
            return
        self.cache_stats["misses"] += max(0, int(misses))
        self.cache_stats["hits"] += max(0, int(hits))
        self.cache_stats["revalidated"] += max(0, int(revalidated))
        self.cache_stats["invalidated"] += max(0, int(invalidated))

    def mark_completed(self, *, at: float | None = None) -> None:
        if self.enabled:
            ts = float(time.perf_counter() if at is None else at)
            self.completed_at = ts
            self.mark_event("delivered", at=ts)

    def record_tool(
        self,
        *,
        tool: str,
        effect: str,
        started_at: float,
        ended_at: float,
        ok: bool,
        batch_id: str = "",
        cache_hit: bool = False,
        call_id: str = "",
        invalidated_reason: str = "",
    ) -> None:
        if not self.enabled:
            return
        if not cache_hit:
            self.mark_event("firstToolResult", at=ended_at)
        self.tool_spans.append(
            ToolSpan(
                tool=str(tool),
                effect=str(effect),
                started_at=float(started_at),
                ended_at=float(ended_at),
                ok=bool(ok),
                batch_id=str(batch_id or ""),
                cache_hit=bool(cache_hit),
                call_id=str(call_id or ""),
                invalidated_reason=str(invalidated_reason or "")[:64],
            )
        )

    def record_provider(
        self,
        *,
        provider: str,
        model: str,
        started_at: float,
        ended_at: float,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        cached_tokens: int | None = None,
        cache_write_tokens: int | None = None,
        invisible_tokens: int | None = None,
        tool_bytes: int | None = None,
        image_bytes: int | None = None,
        usage_source: str = "",
        provider_reported: bool | None = None,
        attempt_id: str = "",
        decision_step: int | None = None,
        ok: bool = True,
        spawn_ms: float | None = None,
        first_transport_ms: float | None = None,
        ttft_ms: float | None = None,
        stream_tail_ms: float | None = None,
    ) -> None:
        if not self.enabled:
            return
        pt = _nonneg_int(prompt_tokens)
        ct = _nonneg_int(completion_tokens)
        cat = _nonneg_int(cached_tokens)
        cwt = _nonneg_int(cache_write_tokens)
        it = _nonneg_int(invisible_tokens)
        tb = _nonneg_int(tool_bytes)
        ib = _nonneg_int(image_bytes)
        any_tok = any(v is not None for v in (pt, ct, cat, cwt, it))
        reported = bool(any_tok if provider_reported is None else provider_reported)
        src = str(usage_source or ("provider_reported" if reported else "unknown"))[:48]
        def _nonneg_float(val: Any) -> float | None:
            if val is None or isinstance(val, bool):
                return None
            try:
                return round(max(0.0, float(val)), 2)
            except (TypeError, ValueError):
                return None
        self.provider_spans.append(
            ProviderSpan(
                provider=str(provider),
                model=str(model),
                started_at=float(started_at),
                ended_at=float(ended_at),
                prompt_tokens=pt,
                completion_tokens=ct,
                cached_tokens=cat,
                cache_write_tokens=cwt,
                invisible_tokens=it,
                tool_bytes=tb,
                image_bytes=ib,
                usage_source=src,
                provider_reported=reported,
                attempt_id=str(attempt_id or ""),
                decision_step=decision_step if isinstance(decision_step, int) else None,
                ok=bool(ok),
                spawn_ms=_nonneg_float(spawn_ms),
                first_transport_ms=_nonneg_float(first_transport_ms),
                ttft_ms=_nonneg_float(ttft_ms),
                stream_tail_ms=_nonneg_float(stream_tail_ms),
            )
        )

    def _compute_overlap_ms(self) -> float:
        if len(self.tool_spans) < 2:
            return 0.0
        intervals = [(s.started_at, s.ended_at) for s in self.tool_spans if s.ended_at > s.started_at]
        if not intervals:
            return 0.0
        total_span = sum(e - s for s, e in intervals) * 1000.0
        union_ms = _merge_interval_union_ms(intervals)
        return round(max(0.0, total_span - union_ms), 2)

    def summary(self) -> dict[str, Any]:
        end_ts = self.completed_at if self.completed_at is not None else time.perf_counter()

        def _rel_ms(ts: float | None) -> float | None:
            return round(max(0.0, (ts - self.started_at) * 1000.0), 2) if ts is not None else None

        def _sum_optional(attr: str) -> int | None:
            vals = [getattr(p, attr) for p in self.provider_spans if getattr(p, attr) is not None]
            return sum(vals) if vals else None

        tool_intervals = [(s.started_at, s.ended_at) for s in self.tool_spans if s.ended_at > s.started_at]
        model_intervals = [(p.started_at, p.ended_at) for p in self.provider_spans if p.ended_at > p.started_at]
        tool_union_ms = _merge_interval_union_ms(tool_intervals)
        model_union_ms = _merge_interval_union_ms(model_intervals)
        external_union_ms = _merge_interval_union_ms(tool_intervals + model_intervals)
        completion_ms = round(max(0.0, (end_ts - self.started_at) * 1000.0), 2)
        host_remainder_ms = round(max(0.0, completion_ms - external_union_ms), 2)

        tool_sum_ms = round(sum(s.duration_ms for s in self.tool_spans), 2)
        known_calls = sum(1 for p in self.provider_spans if p.usage_known)
        unknown_calls = len(self.provider_spans) - known_calls

        usage_field_status = {
            "promptTokens": _field_status([p.prompt_tokens for p in self.provider_spans]),
            "completionTokens": _field_status([p.completion_tokens for p in self.provider_spans]),
            "cachedTokens": _field_status([p.cached_tokens for p in self.provider_spans]),
            "cacheWriteTokens": _field_status([p.cache_write_tokens for p in self.provider_spans]),
            "invisibleTokens": _field_status([p.invisible_tokens for p in self.provider_spans]),
            "toolBytes": _field_status([p.tool_bytes for p in self.provider_spans]),
            "imageBytes": _field_status([p.image_bytes for p in self.provider_spans]),
        }
        sources = sorted({p.usage_source for p in self.provider_spans if p.usage_source})
        usage_details = {
            "source": sources[0] if len(sources) == 1 else ("mixed" if sources else "unknown"),
            "sources": sources,
            "providerReported": any(p.provider_reported for p in self.provider_spans),
            "toolBytes": _sum_optional("tool_bytes"),
            "imageBytes": _sum_optional("image_bytes"),
        }

        events_ms = {name: _rel_ms(ts) for name, ts in self.events_at.items()}

        def _sum_float(attr: str) -> float | None:
            vals = [getattr(p, attr) for p in self.provider_spans if getattr(p, attr) is not None]
            return round(sum(vals), 2) if vals else None

        def _first_float(attr: str) -> float | None:
            for p in self.provider_spans:
                # A discarded reply never reached the planner. Its duration
                # still contributes to total wait and remains on its span.
                if attr == "ttft_ms" and not p.ok:
                    continue
                v = getattr(p, attr)
                if v is not None:
                    return round(float(v), 2)
            return None

        channel_timing = {
            "cliSpawnTotalMs": _sum_float("spawn_ms"),
            "firstTransportMs": _first_float("first_transport_ms"),
            "firstModelTextMs": _first_float("ttft_ms"),
            "ttftTotalMs": _sum_float("ttft_ms"),
            "streamTailTotalMs": _sum_float("stream_tail_ms"),
            "providerLatencyMs": round(sum(p.latency_ms for p in self.provider_spans), 2),
        }

        effective_stage_ms = dict(self.stage_ms)
        first_tool_start = (
            min((s.started_at for s in self.tool_spans), default=None) if self.tool_spans else None
        )
        stage_backfills: dict[str, float | None] = {
            "ttftMs": channel_timing["firstModelTextMs"],
            "firstTransportEventMs": (
                events_ms.get("firstTransportChunk")
                if events_ms.get("firstTransportChunk") is not None
                else channel_timing["firstTransportMs"]
            ),
            "firstUsefulEventMs": _rel_ms(self.first_useful_at),
            "firstToolCallMs": _rel_ms(first_tool_start),
            "toolRoundTripMs": tool_union_ms if self.tool_spans else None,
            "modelTotalMs": model_union_ms if self.provider_spans else None,
            "hostOverheadMs": host_remainder_ms,
            "totalTurnMs": completion_ms,
            "processSpawnMs": channel_timing["cliSpawnTotalMs"],
        }
        for stage_key, stage_val in stage_backfills.items():
            if effective_stage_ms.get(stage_key) is None and stage_val is not None:
                effective_stage_ms[stage_key] = round(max(0.0, float(stage_val)), 2)

        return {
            "turnId": self.turn_id,
            "projectId": self.project_id,
            "enabled": self.enabled,
            "correlation": {
                "requestId": self.request_id,
                "runId": self.run_id,
                "turnId": self.turn_id,
                "projectId": self.project_id,
            },
            "firstUsefulMs": _rel_ms(self.first_useful_at),
            "firstUserVisibleMs": _rel_ms(self.first_user_visible_at),
            "milestoneKind": self.milestone_kind or None,
            "firstWriteMs": _rel_ms(self.first_write_at),
            "firstBuildMs": _rel_ms(self.first_build_at),
            "firstRenderMs": _rel_ms(self.first_render_at),
            "firstInteractionVerifiedMs": _rel_ms(self.first_interaction_verified_at),
            "firstPlayableMs": _rel_ms(self.first_playable_at),
            "completionMs": completion_ms,
            "toolCount": len(self.tool_spans),
            "toolCacheHits": sum(1 for s in self.tool_spans if s.cache_hit),
            "toolTotalMs": tool_sum_ms,
            "toolSumMs": tool_sum_ms,
            "toolUnionMs": tool_union_ms,
            "modelUnionMs": model_union_ms,
            "externalUnionMs": external_union_ms,
            "hostRemainderMs": host_remainder_ms,
            "concurrencyOverlapMs": self._compute_overlap_ms(),
            "providerCalls": len(self.provider_spans),
            "providerLatencyMs": round(sum(p.latency_ms for p in self.provider_spans), 2),
            "channelTiming": channel_timing,
            "usageKnown": bool(self.provider_spans) and unknown_calls == 0,
            "usageUnknownCalls": unknown_calls,
            "usageFieldStatus": usage_field_status,
            "cacheFieldStatus": usage_field_status["cachedTokens"],
            "cacheReadStatus": usage_field_status["cachedTokens"],
            "usageDetails": usage_details,
            "usage": {
                "promptTokens": _sum_optional("prompt_tokens"),
                "completionTokens": _sum_optional("completion_tokens"),
                "cachedTokens": _sum_optional("cached_tokens"),
                "cacheWriteTokens": _sum_optional("cache_write_tokens"),
                "invisibleTokens": _sum_optional("invisible_tokens"),
            },
            "tokenSavings": {
                "microCompactedResults": self.micro_compacted_results,
                "microCompactedSavedChars": self.micro_compacted_saved_chars,
                "truncatedToolResults": self.truncated_tool_results,
                "truncatedOmittedChars": self.truncated_omitted_chars,
            },
            "maxNoNewInfoStreak": self.max_no_new_info_streak,
            "postRejectModelWaitMs": self.post_reject_model_wait_ms,
            "postRejectDecisions": self.post_reject_decisions,
            "postRejectToolCalls": self.post_reject_tool_calls,
            "postRejectKnownTokens": self.post_reject_known_tokens,
            "duplicateCalls": self.obs_duplicate_calls,
            "coveredCalls": self.obs_covered_calls,
            "batchHasNewInfo": self.obs_batch_has_new_info,
            "observationSummaryEnabled": self.obs_summary_enabled,
            "payloadSegments": self.last_segment_metrics,
            "eventsMs": events_ms,
            "cacheStats": dict(self.cache_stats),
            "protocol": self.protocol,
            "effort": self.effort,
            "effortSource": self.effort_source,
            "toolMode": self.tool_mode,
            "sessionReused": self.session_reused,
            # Legacy sessionReused is a host handle hit, not a provider cache hit.
            "hostHandleHit": self.session_reused,
            "transportReused": None,
            "providerResumeAttempted": False if self.protocol == "cli_session" else None,
            "providerResumeConfirmed": None,
            "cacheReadTokens": _sum_optional("cached_tokens"),
            "firstTextEmittedMs": events_ms.get("firstModelText"),
            "extraModelRoundTrips": self.extra_model_round_trips,
            "errorCategory": self.error_category,
            "verificationAttempted": self.verification_attempted,
            "verificationId": self.verification_id,
            "verificationResult": self.verification_result,
            "verificationErrorCode": self.verification_error_code,
            "browserExitCode": self.browser_exit_code,
            "cleanupStatus": self.cleanup_status,
            "browserSpawnSec": self.browser_spawn_sec,
            "cdpDiscoverSec": self.cdp_discover_sec,
            "stageMs": effective_stage_ms,
            **effective_stage_ms,
        }
