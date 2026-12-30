"""Native provider ReAct loop with scoped tools and streaming events."""

import asyncio
import hashlib
import inspect
from pathlib import Path
import time
from contextlib import aclosing
from itertools import count
from ..models import TOOL_ARG_PARSE_ERROR_KEY
from . import authz, commentary, delivery, intake, native_tool_schema, provider_events as pe_mod, read_freshness, tools
from .adapters.request_state import input_allowance
from .continuity import ProgressWatch
from .contracts import (
    _clean_qcard_text,
    digest,
    infer_operation_effect,
    infer_operation_target,
    infer_write_intent_digest,
    normalize_question_card,
    uid,
)
from .provider_adapter import ModelSessionHandle
from .provider_contracts import (
    ModelBinding,
    ModelRequest,
    ToolCallEnvelope,
    ToolResultEnvelope,
    classify_runtime_error,
    strip_sensitive_payload,
)
from .result_projector import _canonical_obs_fingerprint, extract_diff_stats
from .telemetry import TurnTelemetry
from .readonly_worker import run_read_batch
from .tool_bridge import ToolBridge, _read_error, _STALE_OR_CONFLICT_CODES, _envelope_error
from .turn_lifecycle import _MODEL_IDLE_SEC, _NO_PROGRESS, _cas_retry_digest, _reconcile_recovered_write_failures


def _collect_native_attachments(ctx: dict) -> list[dict]:
    """Consume only scoped host evidence and intake-validated reference images."""
    pending = ctx.pop("_pendingVisualAttachments", None) or []
    refs = [] if ctx.get("_nativeRefsConsumed") else (ctx.get("images") or [])
    ctx["_nativeRefsConsumed"] = True
    if not refs and not pending:
        return []
    caps = ctx.get("providerCapabilities") or {}
    if caps.get("visionInput", caps.get("vision_input")) is False:
        ctx.update(visualInputUnsupported=True, visualUnsupportedCode="image_unavailable")
        ctx["_nativeVisualUnavailable"] = True
        return []
    seen = ctx.setdefault("_consumedVisualAttachments", set())
    remaining = 20 * 1024 * 1024
    images = []
    for is_evidence, items in ((False, refs), (True, pending)):
        for item in items[:16]:
            if len(images) >= 4:
                break
            spec = item if isinstance(item, dict) else {"path": item}
            try:
                path = Path(spec["path"]).resolve(strict=True)
                if is_evidence and not path.is_relative_to((Path(ctx["dataDir"]) / "evidence").resolve()):
                    continue
                if not path.is_file() or not 0 < path.stat().st_size <= min(remaining, 10 * 1024 * 1024):
                    continue
                with path.open("rb") as f:
                    raw = f.read(min(remaining, 10 * 1024 * 1024) + 1)
            except (OSError, ValueError, TypeError, RuntimeError, KeyError):
                continue
            if not 0 < len(raw) <= min(remaining, 10 * 1024 * 1024):
                continue
            sha = hashlib.sha256(raw).hexdigest()
            if sha in seen or (spec.get("sha256") and str(spec["sha256"]).lower() != sha):
                continue
            mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                    ".webp": "image/webp", ".gif": "image/gif"}.get(path.suffix.lower())
            if not mime:
                continue
            seen.add(sha)
            remaining -= len(raw)
            images.append(dict(path=str(path), bytes_data=raw, bytes=len(raw), sha256=sha,
                               evidenceId=spec.get("evidenceId"), mimeType=mime))
    return images


def _record_native_images(agent, ctx, request, attempt, provider_ok):
    from .turn_context import _visual_state

    metrics = request.wire_metrics
    images = request.attachments
    unavailable = ctx.pop("_nativeVisualUnavailable", False)
    if not images and not unavailable:
        return None
    submitted = bool(images and metrics.get("imageSubmitted") and metrics.get("imageBytes"))
    received = submitted and provider_ok
    metrics.update(imageSubmitted=submitted, imageResponseReceived=received,
                   imageBytes=metrics["imageBytes"] if submitted else 0)
    vs = _visual_state(ctx)
    vs.update(imagePrepared=bool(images), imageSubmitted=submitted, imageResponseReceived=received,
              visualReviewed=False, visualAssessment=None, latestSubmittedEvidenceIds=[])
    if not submitted:
        if metrics.get("visualStatus") == "prepared":
            metrics["visualStatus"] = "attempted_failed"
            vs["reviewStatus"] = "attempted_failed"
            agent.journal.event(request.turn_id, "model.visual_rejected", {"attempt": attempt})
            return 0
        metrics["visualStatus"] = vs["reviewStatus"] = "image_unavailable"
        ctx.update(visualInputUnsupported=True, visualUnsupportedCode="image_unavailable")
        agent.journal.event(request.turn_id, "model.visual_unsupported", {
            "attempt": attempt, "code": "image_unavailable",
        })
        return 0
    records = [{k: a.get(k) for k in ("evidenceId", "bytes", "sha256", "mimeType")} for a in images]
    vs.update(reviewStatus="pending" if received else "attempted_failed",
              latestSubmittedEvidenceIds=[a["evidenceId"] for a in records if a["evidenceId"]])
    agent.journal.event(request.turn_id, "model.visual_submitted", {"attempt": attempt, "images": records})
    if received:
        ctx.setdefault("providerReceivedImages", []).extend(records)
    return metrics["imageBytes"]


def _recovery_projection(projection, events, loaded):
    # Keep current scope, edits and user input intact. Avoid replaying tool calls.
    history = projection["recentHistory"]
    projection["recentHistory"] = [
        {"role": m.get("role"), "text": str(m.get("text") or "")[:320]} for m in history[-2:]
    ]
    dynamic = projection["dynamic"]
    dynamic.pop("resumeContext", None)
    projection.pop("memorySummary", None)
    dynamic["recovery"] = strip_sensitive_payload({
        "omittedMessages": max(0, projection["historyCount"] - 2),
        "loadedTools": sorted(loaded)[:80],
        "recentOperations": [
            {k: str(e.get(k) or "")[:160] for k in ("tool", "target", "summary")}
            | {k: bool(e.get(k)) for k in ("ok", "verified", "mutated")}
            for e in events[-8:]
        ],
    })


def _accepts_kwarg(fn, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return name in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


def _record_token_savings_safe(turn_tel: TurnTelemetry, **kwargs) -> None:
    fn = getattr(turn_tel, "record_token_savings", None)
    if not callable(fn):
        return
    try:
        sig = inspect.signature(fn)
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
            fn(**kwargs)
        else:
            filtered = {k: v for k, v in kwargs.items() if k in sig.parameters}
            if filtered:
                fn(**filtered)
    except (TypeError, ValueError):
        return


def _env_to_cache_dict(env: ToolResultEnvelope) -> dict:
    return {
        "ok": env.ok,
        "verified": env.verified,
        "mutated": env.mutated,
        "status": env.status,
        "summary": env.summary,
        "data": env.data if isinstance(env.data, dict) else {},
        "errorCode": env.error_code,
        "operationId": env.operation_id,
        "undoable": env.undoable,
        "receipt": env.receipt,
    }


def _cache_dict_to_env(call: ToolCallEnvelope, raw: dict) -> ToolResultEnvelope:
    return ToolResultEnvelope(
        call_id=call.call_id,
        ok=bool(raw.get("ok")),
        verified=bool(raw.get("verified")),
        mutated=False,
        status=str(raw.get("status") or ("completed" if raw.get("ok") else "rejected")),
        summary=str(raw.get("summary") or ""),
        data=raw.get("data") if isinstance(raw.get("data"), dict) else {},
        error_code=raw.get("errorCode"),
        operation_id=raw.get("operationId"),
        undoable=bool(raw.get("undoable")),
        receipt=raw.get("receipt") if isinstance(raw.get("receipt"), dict) else None,
    )


def _can_use_read_cache(ce: ToolCallEnvelope, ctx: dict, bridge: ToolBridge, cancel_event) -> bool:
    if ce.name not in tools.READS or ce.name in read_freshness.NON_CACHEABLE_READ_TOOLS:
        return False
    if cancel_event is not None and cancel_event.is_set():
        return False
    expected_pid = str(ctx.get("projectId") or "").strip()
    expected_sid = str(ctx.get("sessionId") or "").strip()
    expected_epoch = str(ctx.get("scopeEpoch") or "").strip()
    if not expected_pid or str(ce.project_id or "").strip() != expected_pid:
        return False
    if not expected_sid or str(ce.session_id or "").strip() != expected_sid:
        return False
    if str(ce.scope_epoch or "").strip() != expected_epoch:
        return False
    context_ok = ctx.get("context_ok")
    if callable(context_ok) and not context_ok():
        return False
    if ce.call_id in bridge._seen_call_ids:
        return False
    if not isinstance(ce.arguments, dict):
        return False
    reg = tools.registry(ctx)
    if ce.name not in reg:
        return False
    verdict = authz.authorize_operation(ctx, ce.name, ce.arguments)
    return bool(verdict.get("allowed"))


async def _execute_native_batch_with_cache(
    bridge: ToolBridge,
    read_cache: dict,
    agent,
    ctx: dict,
    calls: list[ToolCallEnvelope],
    *,
    step: int,
    cancel_event,
    turn_tel: TurnTelemetry,
) -> tuple[list[ToolResultEnvelope], list[bool], list[tuple[float, float]]]:
    """Execute native tool calls through ToolBridge with safe per-turn read caching."""
    if not calls:
        return [], [], []
    n = len(calls)
    results: list[ToolResultEnvelope | None] = [None] * n
    cache_hits: list[bool] = [False] * n
    spans: list[tuple[float, float]] = [(0.0, 0.0)] * n
    initial_epoch = str(ctx.get("scopeEpoch") or "").strip()
    stop_remaining = False
    stop_reason = ""
    stop_code = "TOOL_SCOPE_DENIED"
    stop_status = "stale_target"
    broker = getattr(agent, "steer_broker", None)
    sid = ctx.get("sessionId")
    idx = 0

    while idx < n:
        if cancel_event is not None and cancel_event.is_set():
            stop_remaining = True
            stop_code = "CANCELLED"
            stop_status = "cancelled"
            stop_reason = "任务已取消，后续调用未执行。"
        elif not stop_remaining and str(ctx.get("scopeEpoch") or "").strip() != initial_epoch:
            stop_remaining = True
            stop_reason = "作用域代次已变化，后续调用已停止。"
        elif not stop_remaining and sid and broker is not None and broker.has_pending(sid):
            stop_remaining = True
            stop_code = "USER_STEER_PENDING"
            stop_reason = "用户已追加指令，后续调用未执行。"

        if stop_remaining:
            now_p = time.perf_counter()
            for rest in range(idx, n):
                results[rest] = _envelope_error(
                    calls[rest],
                    error_code=stop_code,
                    status=stop_status,
                    summary=stop_reason,
                )
                spans[rest] = (now_p, now_p)
            break

        if calls[idx].name in tools.BATCH_READS:
            end = idx
            while end < n and calls[end].name in tools.BATCH_READS:
                end += 1
            read_slice = calls[idx:end]
            slice_seen: set[str] = set()
            eligible_flags: list[bool] = []
            for env in read_slice:
                dup = env.call_id in slice_seen
                slice_seen.add(env.call_id)
                eligible_flags.append(
                    (not dup) and _can_use_read_cache(env, ctx, bridge, cancel_event)
                )

            async def _run_read(i, read_ctx):
                env, cache_eligible = read_slice[i], eligible_flags[i]
                t_s = time.perf_counter()
                if not cache_eligible:
                    out_env = await bridge.execute(agent, read_ctx, env, step=step, cancel_event=cancel_event)
                    return out_env, False, {}, (t_s, time.perf_counter())
                captured_env: list[ToolResultEnvelope] = []
                cache_stats_local: dict[str, int] = {}

                async def _exec_via_bridge():
                    out_env = await bridge.execute(agent, read_ctx, env, step=step, cancel_event=cancel_event)
                    captured_env.append(out_env)
                    return _env_to_cache_dict(out_env)

                res_dict, hit, _dur, _inv = await read_freshness.lookup_or_execute(
                    read_cache,
                    tool=env.name,
                    args=env.arguments,
                    ctx=ctx,
                    reads_set=tools.READS,
                    read_only=bool(intake.read_only(ctx)),
                    execute_fn=_exec_via_bridge,
                    stats=cache_stats_local,
                )
                t_e = time.perf_counter()
                if hit:
                    bridge._seen_call_ids.add(env.call_id)
                    return _cache_dict_to_env(env, res_dict), True, cache_stats_local, (t_s, t_e)
                if captured_env:
                    return captured_env[0], False, cache_stats_local, (t_s, t_e)
                return _cache_dict_to_env(env, res_dict), False, cache_stats_local, (t_s, t_e)

            def read_error(i, code, start):
                return _read_error(read_slice[i], code), False, {}, (start, time.perf_counter())

            batch_res = await run_read_batch(
                agent, ctx, [(c.name, c.arguments) for c in read_slice], _run_read, read_error,
                max_workers=bridge.max_parallel_reads, cancel_event=cancel_event,
            )
            for offset, (env_res, hit, cstats, span) in enumerate(batch_res):
                results[idx + offset] = env_res
                cache_hits[idx + offset] = hit
                spans[idx + offset] = span
                if cstats:
                    turn_tel.record_cache_stats(
                        hits=cstats.get("cacheHit", 0),
                        misses=cstats.get("cacheMiss", 0),
                        revalidated=cstats.get("revalidated", 0),
                        invalidated=cstats.get("invalidated", 0),
                    )
                if read_slice[offset].name in ("playtest.control", "operation.undo"):
                    read_cache.clear()
            idx = end
            continue

        t_s = time.perf_counter()
        res = await bridge.execute(agent, ctx, calls[idx], step=step, cancel_event=cancel_event)
        t_e = time.perf_counter()
        read_cache.clear()
        results[idx] = res
        spans[idx] = (t_s, t_e)

        raw_data_code = str((res.data or {}).get("code") or (res.data or {}).get("errorCode") or "").upper()
        if res.status == "awaiting_approval":
            stop_remaining = True
            stop_code, stop_status, stop_reason = "APPROVAL_REQUIRED", "skipped", "等待审批，后续调用未执行。"
        elif res.error_code == "CANCELLED" or res.status == "cancelled":
            stop_remaining = True
            stop_code = "CANCELLED"
            stop_status = "cancelled"
            stop_reason = "任务已取消，后续调用已停止。"
        elif res.status in ("unknown", "partial") or (res.mutated and not res.verified):
            stop_remaining = True
            stop_code = "PRIOR_WRITE_UNVERIFIED"
            stop_status = "rejected"
            stop_reason = "前置写入结果未确认，后续调用未执行。请先回读状态。"
        elif not res.ok and (
            res.status == "stale_target"
            or res.error_code == "TOOL_VERSION_CONFLICT"
            or raw_data_code in _STALE_OR_CONFLICT_CODES
        ):
            stop_remaining = True
            stop_code = res.error_code or "TOOL_VERSION_CONFLICT"
            stop_status = res.status if res.status in ("stale_target", "conflict") else "stale_target"
            stop_reason = f"前置写入发生状态冲突或过期（{raw_data_code or res.error_code}），后续写调用已停止。"
        idx += 1

    final_envs = [
        r if r is not None else _envelope_error(
            calls[i],
            error_code="TOOL_EXECUTION_FAILED",
            status="rejected",
            summary="未执行工具调用。",
        )
        for i, r in enumerate(results)
    ]
    return final_envs, cache_hits, spans


class _CompatSessionOpener:
    """Minimal ProviderAdapter opener used by ModelSessionManager on the compat JSON/CLI path."""

    async def open_session(self, binding: ModelBinding) -> ModelSessionHandle:
        return ModelSessionHandle(
            handle_id=uid("msess"),
            binding=binding,
            project_id="",
            gamecraft_session_id="",
            engine_kind="",
        )

    async def close(self, session: ModelSessionHandle) -> None:
        session.closed = True


def _binding_from_ctx(ctx: dict, fallback_binding) -> ModelBinding:
    raw = ctx.get("modelBinding")
    if isinstance(raw, dict):
        proto = str(raw.get("protocol") or "json_compat")
        tm = str(raw.get("toolMode") or raw.get("tool_mode") or "compat_json")
        return ModelBinding(
            provider_id=str(raw.get("providerId") or raw.get("provider_id") or fallback_binding.provider),
            model_id=str(raw.get("modelId") or raw.get("model_id") or fallback_binding.model),
            protocol=proto,
            account_scope=raw.get("accountScope") or raw.get("account_scope"),
            effort=raw.get("effort") or fallback_binding.effort,
            session_id=raw.get("sessionId") or raw.get("session_id") or ctx.get("sessionId"),
            capability_revision=str(raw.get("capabilityRevision") or raw.get("capability_revision") or "r1"),
            tool_mode=tm,
            speed=raw.get("speed"),
            effort_source=str(raw.get("effortSource") or raw.get("effort_source") or "default"),
        )
    from ..runtime_policy import resolve_protocol_for_provider

    proto = resolve_protocol_for_provider(str(fallback_binding.provider or ""), prefer_native=False)
    return ModelBinding(
        provider_id=str(fallback_binding.provider or ""),
        model_id=str(fallback_binding.model or ""),
        protocol=proto,
        effort=str(fallback_binding.effort or "medium"),
        session_id=ctx.get("sessionId"),
        tool_mode="compat_json",
    )


async def _native_stream(adapter, handle, request, idle_sec=_MODEL_IDLE_SEC):
    # Bound time spent waiting on the provider, not time spent committing a host write.
    async with aclosing(adapter.run_turn(handle, request)) as stream:
        while True:
            try:
                async with asyncio.timeout(idle_sec) as timer:
                    event = await anext(stream)
            except StopAsyncIteration:
                return
            if timer.expired():
                raise TimeoutError
            yield event


async def _run_native_adapter_loop(
    *,
    agent,
    ctx: dict,
    req: dict,
    adapter,
    model_binding: ModelBinding,
    session_handle: ModelSessionHandle,
    session_reused: bool,
    model_sessions,
    policy,
    turn_tel: TurnTelemetry,
    acc,
    emit,
    status,
    cancel_event,
    history: list[dict],
    base: dict,
    drain_steers,
    collect_studio,
    events: list[dict],
    verified_writes: list[dict],
    unresolved_failures: list[dict],
    start: float,
    idle_sec: float = _MODEL_IDLE_SEC,
) -> dict:
    """Provider-agnostic native tool-calling loop strictly gated through ToolBridge."""
    pid = str(ctx.get("projectId") or "")
    sid = str(ctx.get("sessionId") or "")
    rid = str(ctx.get("runId") or "")
    bridge = ToolBridge(max_parallel_reads=4)
    read_cache: dict = {}
    turn_tel.tool_mode = "native"
    accepts_cache_write = _accepts_kwarg(turn_tel.record_provider, "cache_write_tokens")
    ev_seq = 0
    model_total_sec = 0.0
    tool_total_sec = 0.0
    valid = 0
    exit_kind = "budget"
    state = ""
    reply = ""
    outcome = ""
    error_reason = ""
    first_text_emitted = False

    def _next_seq() -> int:
        nonlocal ev_seq
        ev_seq += 1
        return ev_seq

    async def _emit_me(ev) -> None:
        public = ev.to_dict()
        public["seq"] = _next_seq()
        if ev.type == "model_tool_call":
            public["payload"].pop("arguments", None)
            public["payload"]["name"] = reverse.get(ev.payload.get("name"), "")
        await emit(public)

    await _emit_me(
        pe_mod.make_session_started(
            turn_id=rid,
            session_id=sid,
            provider_id=model_binding.provider_id,
            model_id=model_binding.model_id,
            protocol=model_binding.protocol,
            reused=session_reused,
            seq=_next_seq(),
        )
    )
    await _emit_me(
        pe_mod.make_turn_started(
            turn_id=rid,
            session_id=sid,
            effort=model_binding.effort,
            tool_mode="native",
            seq=_next_seq(),
        )
    )

    from . import turn_context
    await collect_studio()
    layered = turn_context.enabled(ctx)
    tool_defs = native_tool_schema.build_catalog_tool_definitions(ctx)
    reverse = native_tool_schema.build_name_reverse_map(tool_defs)
    tool_catalog_ref = native_tool_schema.compute_tool_catalog_ref(tool_defs)
    index = turn_context.domain_index(tools.registry(ctx), native=True) if layered else ""
    watch = ProgressWatch()
    recovery = ctx["_nativeRecovery"] = {"compactionCount": 0, "sessionRebuildCount": 0}
    rebuilding = False
    suggested_engine = ""
    for attempt in count(1):
        step = attempt - recovery["sessionRebuildCount"]
        allowed, limit_msg = policy.check_turn_budget(step, int(acc.finalize().get("totalTokens") or 0))
        if not allowed:
            exit_kind, reply, error_reason = "budget", limit_msg, limit_msg
            break
        steer_seq = ctx.get("steeringSeq")
        new_notes = await drain_steers()
        await collect_studio()
        if not layered and step > 1:
            # The opt-out path preserves full live discovery, including Edit ↔ Play.
            tool_defs = native_tool_schema.build_catalog_tool_definitions(ctx)
            reverse = native_tool_schema.build_name_reverse_map(tool_defs)
            tool_catalog_ref = native_tool_schema.compute_tool_catalog_ref(tool_defs)
        if steer_seq != ctx.get("steeringSeq"):
            watch.reset()
        if watch.paused:
            exit_kind, reply, error_reason = "budget", _NO_PROGRESS, _NO_PROGRESS
            break
        if not ctx["context_ok"]():
            raise ValueError("当前工程或会话已改变，已停止。")
        if (step == 1 and ctx.get("_compaction")) or (events and events[-1].get("tool") in (
                "progress.plan", "progress.update", "operation.undo")):
            await asyncio.to_thread(turn_context.refresh_progress, ctx, base)
        tools.project_discovery(agent, ctx, tools.registry(ctx), base, events, native=True)
        loaded = ctx.get("_loadedNames", ())
        ctx_proj = turn_context.native_projection(ctx, history, base, tool_defs, index)
        if cancel_event is not None and cancel_event.is_set():
            cancel_started_at = time.perf_counter()
            try:
                await adapter.cancel(session_handle, "user_cancelled")
            except Exception:
                pass
            await _emit_me(pe_mod.make_cancelled(turn_id=rid, session_id=sid, seq=_next_seq()))
            turn_tel.record_stage_ms("cancelToStoppedMs", (time.perf_counter() - cancel_started_at) * 1000.0)
            turn_tel.record_error_category("CANCELLED")
            exit_kind, state, reply = "cancelled", "cancelled", "已停止后续操作。"
            break

        # Wire history can lose older call/result blocks during compaction.
        # Carry confirmed writes independently of the recent operations window.
        if verified_writes:
            ctx_proj["dynamic"]["verifiedWrites"] = strip_sensitive_payload([
                {"tool": w["tool"], "target": str(w.get("target") or "")[:160]} for w in verified_writes[-8:]
            ])
        if rebuilding:
            _recovery_projection(ctx_proj, events, loaded)
            recovery["compactionCount"] += 1
        attachments = _collect_native_attachments(ctx)
        model_req = ModelRequest(
            turn_id=rid,
            project_id=pid,
            session_id=sid,
            user_text=(str(req.get("user_text") or "") if step == 1 or rebuilding else
                       "\n".join(note["text"] for note in new_notes or [])),
            engine_kind=str(ctx.get("engineKind") or "roblox"),
            project_root=str(ctx.get("projectRoot") or ""),
            scope_epoch=str(ctx.get("scopeEpoch") or ""),
            source_revision=str(ctx.get("sourceRevision") or ""),
            context_projection=dict(ctx_proj),
            tool_catalog_ref=tool_catalog_ref,
            attachments=attachments,
            response_mode="native",
            effort=model_binding.effort,
            max_output_tokens=int(getattr(policy, "output_reserve_tokens", 8192) or 8192),
            continuation=step > 1 and not rebuilding,
            input_limit_tokens=input_allowance(policy, model_binding.model_id, model_binding.provider_id),
        )

        rebuilding = False
        proposed_engine = ""
        pending_calls: list[ToolCallEnvelope] = []
        text_chunks: list[str] = []
        turn_error: dict | None = None
        turn_cancelled = False
        cancel_started_at: float | None = None
        usage = {}
        first_delta_ms = None
        provider_ok = False
        m_start = time.perf_counter()
        m_mono = time.monotonic()
        try:
            async for ev in _native_stream(adapter, session_handle, model_req, idle_sec):
                if cancel_event is not None and cancel_event.is_set():
                    cancel_started_at = time.perf_counter()
                    turn_cancelled = True
                    try:
                        await adapter.cancel(session_handle, "user_cancelled")
                    except Exception:
                        pass
                    break
                # The orchestrator owns the turn lifecycle. A provider response
                # ending in a tool call must not mark the entire turn complete.
                if ev.type == "model_turn_completed":
                    proposed_engine = ev.payload.get("suggestedEngine")
                if ev.type in ("model_session_started", "model_turn_started", "model_turn_completed"):
                    continue
                if ev.type not in ("model_cancelled", "model_error"):
                    await _emit_me(ev)
                if ev.type == "model_text_delta":
                    chunk = str(ev.payload.get("text") or "")
                    if chunk:
                        turn_tel.mark_event("firstTransportChunk")
                        if chunk.strip() and first_delta_ms is None:
                            first_delta_ms = (time.perf_counter() - m_start) * 1000
                        text_chunks.append(chunk)
                        if chunk.strip() and not first_text_emitted:
                            first_text_emitted = True
                            turn_tel.mark_event("firstModelText")
                            turn_tel.mark_first_useful()
                            turn_tel.mark_first_user_visible("text")
                elif ev.type == "model_status":
                    lbl = str(ev.payload.get("message") or "").strip()
                    if lbl:
                        turn_tel.mark_event("firstTransportChunk")
                        await status(lbl)
                elif ev.type == "model_tool_call":
                    turn_tel.mark_event("firstTransportChunk")
                    call_id = str(ev.payload.get("callId") or ev.payload.get("call_id") or uid("call"))
                    t_name = str(ev.payload.get("name") or "").strip()
                    if t_name not in reverse:
                        raise ValueError("模型请求的工具未在本次目录中注册。")
                    t_name = reverse[t_name]
                    t_args = ev.payload.get("arguments")
                    # Abort before accepting the provider history or dispatching any
                    # sibling call. Never expose a malformed argument preview in the error.
                    if not isinstance(t_args, dict) or TOOL_ARG_PARSE_ERROR_KEY in t_args:
                        turn_error = {"errorCategory": "TOOL_ARGUMENT_INVALID",
                                      "message": "模型工具参数不是完整的 JSON 对象，本批调用未执行。"}
                        break
                    t_name, t_args = turn_context.decode_call(t_name, t_args, loaded)
                    if TOOL_ARG_PARSE_ERROR_KEY in t_args:
                        turn_error = {"errorCategory": "TOOL_ARGUMENT_INVALID",
                                      "message": "模型工具参数解析失败，本批调用未执行。"}
                        break
                    idem_key = f"{rid}:{call_id}:{t_name}"
                    pending_calls.append(
                        ToolCallEnvelope(
                            call_id=call_id,
                            provider_call_id=str(ev.payload.get("providerCallId") or call_id),
                            name=t_name,
                            arguments=t_args,
                            project_id=pid,
                            session_id=sid,
                            scope_epoch=str(ctx.get("scopeEpoch") or ""),
                            source_revision=str(ctx.get("sourceRevision") or ""),
                            idempotency_key=idem_key,
                            origin=str(ev.payload.get("origin") or "model_native"),
                        )
                    )
                elif ev.type == "model_usage":
                    # Streaming usage is cumulative. A final snapshot may omit
                    # fields already observed earlier in this same response.
                    for field, key in (
                        ("inputTokens", "prompt_tokens"), ("outputTokens", "completion_tokens"),
                        ("cacheReadTokens", "cached_tokens"), ("cacheWriteTokens", "cache_write_tokens"),
                        ("thinkingTokens", "thinking_tokens"), ("totalTokens", "total_tokens"),
                    ):
                        if ev.payload.get(field) is not None:
                            usage[key] = ev.payload[field]
                elif ev.type == "model_error":
                    turn_error = dict(ev.payload)
                    break
                elif ev.type == "model_cancelled":
                    if cancel_started_at is None:
                        cancel_started_at = time.perf_counter()
                    turn_cancelled = True
                    break
            provider_ok = not turn_error and not turn_cancelled and bool(text_chunks or pending_calls)
        except TimeoutError:
            raise
        except asyncio.CancelledError:
            if cancel_started_at is None:
                cancel_started_at = time.perf_counter()
            turn_cancelled = True
            try:
                await adapter.cancel(session_handle, "user_cancelled")
            except Exception:
                pass
        except BaseException as exc:
            err_cat = getattr(exc, "error_category", None) or classify_runtime_error(exc)
            err_msg = str(exc)[:400] or type(exc).__name__
            turn_error = {"errorCategory": err_cat, "message": err_msg}
        finally:
            model_total_sec += time.monotonic() - m_mono
            # Even timeouts and providers without usage metadata cost wall time.
            ctx["_nativeModelSec"] = model_total_sec
            image_bytes = _record_native_images(agent, ctx, model_req, attempt, provider_ok)
            if model_req.wire_metrics:
                wm = dict(model_req.wire_metrics)
                ctx["_wireBudget"] = wm
                if wm.get("outboundPrefixMatchRatio") is not None:
                    ctx.setdefault("_outboundRatios", []).append(wm["outboundPrefixMatchRatio"])
                req_bytes = wm.get("requestBytes")
                step_chars = (
                    int(req_bytes)
                    if isinstance(req_bytes, (int, float)) and not isinstance(req_bytes, bool) and req_bytes > 0
                    else 0
                )
                ctx["_nativePromptSteps"] = int(ctx.get("_nativePromptSteps") or 0) + 1
                ctx["_nativePromptSumChars"] = int(ctx.get("_nativePromptSumChars") or 0) + step_chars
                ctx["_nativePromptMaxChars"] = max(int(ctx.get("_nativePromptMaxChars") or 0), step_chars)
                ctx["_nativeLastWireBudget"] = wm
                mc_res = int(wm.get("microCompactedResults") or 0)
                mc_saved = int(wm.get("microCompactedSavedChars") or 0)
                if mc_res > 0 or mc_saved > 0:
                    _record_token_savings_safe(
                        turn_tel,
                        micro_compacted_results=mc_res,
                        micro_compacted_saved_chars=mc_saved,
                    )
            if provider_ok and first_delta_ms is not None:
                acc.record_ttft(first_delta_ms / 1000.0)
            acc.add_usage(usage or None, source="normalized", model=model_binding.model_id,
                          effective_effort=model_req.wire_metrics.get("effectiveEffort"),
                          responded=provider_ok, attempt_id=f"{rid}_s{attempt}")
            prov_kwargs = dict(
                provider=model_binding.provider_id, model=model_binding.model_id,
                started_at=m_start, ended_at=time.perf_counter(), ttft_ms=first_delta_ms,
                prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
                cached_tokens=usage.get("cached_tokens"), invisible_tokens=usage.get("thinking_tokens"),
                usage_source=model_binding.protocol, provider_reported=bool(usage),
                attempt_id=f"{rid}_s{attempt}", decision_step=step, ok=provider_ok,
            )
            if image_bytes is not None and _accepts_kwarg(turn_tel.record_provider, "image_bytes"):
                prov_kwargs["image_bytes"] = image_bytes
            if accepts_cache_write:
                prov_kwargs["cache_write_tokens"] = usage.get("cache_write_tokens")
            turn_tel.record_provider(**prov_kwargs)

        if model_sessions is not None and session_handle.native_session_id:
            model_sessions.record_native_session(session_handle, session_handle.native_session_id)

        if turn_cancelled:
            await _emit_me(pe_mod.make_cancelled(turn_id=rid, session_id=sid, seq=_next_seq()))
            if cancel_started_at is not None:
                turn_tel.record_stage_ms("cancelToStoppedMs", (time.perf_counter() - cancel_started_at) * 1000.0)
            turn_tel.record_error_category("CANCELLED")
            exit_kind, state, reply = "cancelled", "cancelled", "已停止后续操作。"
            break

        if turn_error is not None:
            err_cat = str(turn_error.get("errorCategory") or classify_runtime_error(str(turn_error.get("message") or "")))
            err_msg = str(turn_error.get("message") or "模型调用失败")[:450]
            if err_cat in ("PROVIDER_UNAVAILABLE", "TOOL_EXECUTION_FAILED"):
                classified = classify_runtime_error(err_msg)
                if classified in ("SESSION_INVALID", "CONTEXT_EXPIRED"):
                    err_cat = classified
                elif any(s in err_msg.lower() for s in ("context too long", "context window exceeded",
                                                        "prompt is too long", "上下文超长", "上下文长度超限")):
                    err_cat = "CONTEXT_EXPIRED"
            if (err_cat in ("SESSION_INVALID", "CONTEXT_EXPIRED")
                    and not recovery["sessionRebuildCount"]
                    and not (cancel_event and cancel_event.is_set()) and ctx["context_ok"]()
                    and not any(f.get("status") == "unknown" for f in unresolved_failures)
                    and policy.check_turn_budget(step, int(acc.finalize().get("totalTokens") or 0))[0]):
                if model_sessions is None:
                    await adapter.close(session_handle)
                    session_handle = await adapter.open_session(model_binding)
                else:
                    session_handle, _ = await model_sessions.acquire(
                        adapter, model_binding, project_id=pid, session_id=sid,
                        engine_kind=str(ctx.get("engineKind") or "roblox"),
                        scope_epoch=str(ctx.get("scopeEpoch") or ""), force_new=True,
                    )
                recovery["sessionRebuildCount"] += 1
                rebuilding = True
                agent.journal.event(rid, "model.session_rebuilt", {"reason": err_cat, "step": step})
                await emit({"type": "assistant_draft", "source": "model", "step": step, "text": ""})
                continue
            await _emit_me(pe_mod.make_error(turn_id=rid, session_id=sid, message=err_msg, code=err_cat))
            turn_tel.record_error_category(err_cat)
            if model_sessions is not None:
                if err_cat == "PROVIDER_AUTH":
                    model_sessions.handle_auth_failure(sid, err_msg, project_id=pid)
                elif err_cat in ("SESSION_INVALID", "CONTEXT_EXPIRED"):
                    model_sessions.invalidate(sid, err_msg, project_id=pid)
            exit_kind, state, reply, error_reason = "error", "blocked", err_msg, err_msg
            turn_tel.mark_first_user_visible("error")
            break

        valid += 1
        if agent.steer_broker.has_pending(sid):
            # Discard the old proposal before dispatch. The provider still needs
            # one matching non-success result per call to accept a continuation.
            for call in pending_calls:
                refused = ToolResultEnvelope(
                    call_id=call.call_id, ok=False, verified=False, mutated=False,
                    status="stale_target", error_code="USER_STEER_PENDING",
                    summary="用户已追加指令，旧调用未执行。请依据最新要求重新判断。")
                await adapter.submit_tool_result(session_handle, refused)
                await _emit_me(pe_mod.make_tool_result(
                    turn_id=rid, session_id=sid, call_id=call.call_id, ok=False,
                    status=refused.status, summary=refused.summary, error_code=refused.error_code,
                    operation_id=None, undoable=False, seq=_next_seq()))
            agent.journal.event(rid, "model.superseded", {"step":step, "calls":len(pending_calls)})
            await emit({"type":"assistant_draft", "source":"model", "step":step, "text":""})
            continue
        if pending_calls:
            has_user_ask = any(ce.name == turn_context.USER_ASK_TOOL for ce in pending_calls)
            if has_user_ask:
                if len(pending_calls) > 1:
                    has_non_read = any(
                        c.name not in tools.READS and c.name != turn_context.USER_ASK_TOOL
                        for c in pending_calls
                    )
                    if has_non_read:
                        refusal_msg = "user.ask 不能与写入或非只读工具同一批调用，整批未执行。请决定先执行写入，或先单独调用 user.ask 向用户提问。"
                        t_perf = time.perf_counter()
                        for ce in pending_calls:
                            detail = "展示创意选项卡" if ce.name == turn_context.USER_ASK_TOOL else tools.LABELS.get(ce.name, ce.name)
                            await emit({"type": "tool_start", "id": f"{rid}_{step}_{ce.call_id}", "tool": ce.name, "detail": detail})
                            re_env = ToolResultEnvelope(
                                call_id=ce.call_id,
                                ok=False,
                                verified=False,
                                mutated=False,
                                status="rejected",
                                error_code="ASK_CANNOT_MIX_WITH_WRITES",
                                summary=refusal_msg,
                            )
                            eff = "read" if ce.name == turn_context.USER_ASK_TOOL else infer_operation_effect(ce.name, ce.arguments)
                            tgt = "" if ce.name == turn_context.USER_ASK_TOOL else infer_operation_target(ce.name, ce.arguments, {})
                            turn_tel.record_tool(
                                tool=ce.name,
                                effect=eff,
                                started_at=t_perf,
                                ended_at=time.perf_counter(),
                                ok=False,
                                call_id=ce.call_id,
                                cache_hit=False,
                            )
                            ev_item = dict(
                                tool=ce.name,
                                detail=detail,
                                ok=False,
                                summary=refusal_msg[:460],
                                verified=False,
                                mutated=False,
                                callId=ce.call_id,
                                target=tgt,
                                effect=eff,
                                errorCode="ASK_CANNOT_MIX_WITH_WRITES",
                            )
                            ev_item.update(extract_diff_stats(ce.name, ce.arguments, {"data": re_env.data}))
                            events.append(ev_item)
                            agent.journal.event(rid, "tool", ev_item)
                            await emit({"type": "tool_end", "id": f"{rid}_{step}_{ce.call_id}", **ev_item})
                            await _emit_me(
                                pe_mod.make_tool_result(
                                    turn_id=rid,
                                    session_id=sid,
                                    call_id=ce.call_id,
                                    ok=False,
                                    status=re_env.status,
                                    summary=re_env.summary,
                                    error_code=re_env.error_code,
                                    operation_id=None,
                                    undoable=False,
                                    seq=_next_seq(),
                                )
                            )
                            await adapter.submit_tool_result(session_handle, re_env)
                        watch.record([
                            _canonical_obs_fingerprint(c.name, c.arguments, {"ok": False, "errorCode": "ASK_CANNOT_MIX_WITH_WRITES"})
                            for c in pending_calls
                        ])
                        continue

                    # Mixed with read-only tools only: execute reads first and reject user.ask so model asks alone next turn.
                    read_calls = [c for c in pending_calls if c.name != turn_context.USER_ASK_TOOL]
                    if any(turn_context.wait_for_studio(ce.name, ce.arguments) for ce in read_calls):
                        await collect_studio(wait=True)
                    remaining_ok, limit_msg = policy.check_turn_budget(step, int(acc.finalize().get("totalTokens") or 0))
                    if not remaining_ok:
                        exit_kind, reply, error_reason = "budget", limit_msg, limit_msg
                        break
                    for ce in pending_calls:
                        detail = "展示创意选项卡" if ce.name == turn_context.USER_ASK_TOOL else tools.LABELS.get(ce.name, ce.name)
                        await emit({"type": "tool_start", "id": f"{rid}_{step}_{ce.call_id}", "tool": ce.name, "detail": detail})
                    t_mono = time.monotonic()
                    t_perf = time.perf_counter()
                    read_envs, read_hits, read_spans = await _execute_native_batch_with_cache(
                        bridge,
                        read_cache,
                        agent,
                        ctx,
                        read_calls,
                        step=step,
                        cancel_event=cancel_event,
                        turn_tel=turn_tel,
                    )
                    t_end_perf = time.perf_counter()
                    tool_total_sec += time.monotonic() - t_mono
                    ctx["_nativeToolSec"] = tool_total_sec
                    read_by_idx: dict[int, tuple[ToolResultEnvelope, bool, tuple[float, float]]] = {}
                    r_ptr = 0
                    for idx_c, ce in enumerate(pending_calls):
                        if ce.name != turn_context.USER_ASK_TOOL:
                            read_by_idx[idx_c] = (read_envs[r_ptr], read_hits[r_ptr], read_spans[r_ptr])
                            r_ptr += 1
                    mixed_fps = []
                    for idx_c, ce in enumerate(pending_calls):
                        if ce.name == turn_context.USER_ASK_TOOL:
                            ask_err = "user.ask 必须单独调用，已先执行本批只读工具。请基于读取结果在下一轮单独调用 user.ask。"
                            re_env = ToolResultEnvelope(
                                call_id=ce.call_id,
                                ok=False,
                                verified=False,
                                mutated=False,
                                status="rejected",
                                error_code="ASK_MUST_BE_ALONE",
                                summary=ask_err,
                            )
                            is_cache_hit = False
                            sp_start, sp_end = t_perf, t_end_perf
                            detail = "展示创意选项卡"
                            eff = "read"
                            tgt = ""
                        else:
                            re_env, is_cache_hit, (sp_start, sp_end) = read_by_idx[idx_c]
                            detail = tools.LABELS.get(ce.name, ce.name)
                            eff = infer_operation_effect(ce.name, ce.arguments)
                            tgt = infer_operation_target(ce.name, ce.arguments, re_env.data)
                        mixed_fps.append(_canonical_obs_fingerprint(
                            ce.name,
                            ce.arguments,
                            {"ok": re_env.ok, "data": re_env.data, "errorCode": re_env.error_code, "summary": re_env.summary},
                        ))
                        turn_tel.record_tool(
                            tool=ce.name,
                            effect=eff,
                            started_at=sp_start or t_perf,
                            ended_at=sp_end or t_end_perf,
                            ok=re_env.ok,
                            call_id=ce.call_id,
                            cache_hit=is_cache_hit,
                        )
                        ev_item = dict(
                            tool=ce.name,
                            detail=detail,
                            ok=re_env.ok,
                            summary=re_env.summary[:460],
                            verified=re_env.verified,
                            mutated=re_env.mutated,
                            callId=ce.call_id,
                            target=tgt,
                            effect=eff,
                            **({"errorCode": re_env.error_code} if re_env.error_code else {}),
                        )
                        ev_item.update(extract_diff_stats(ce.name, ce.arguments, {"data": re_env.data}))
                        events.append(ev_item)
                        agent.journal.event(rid, "tool", ev_item)
                        await emit({"type": "tool_end", "id": f"{rid}_{step}_{ce.call_id}", **ev_item})
                        await _emit_me(
                            pe_mod.make_tool_result(
                                turn_id=rid,
                                session_id=sid,
                                call_id=ce.call_id,
                                ok=re_env.ok,
                                status=re_env.status,
                                summary=re_env.summary,
                                error_code=re_env.error_code,
                                operation_id=re_env.operation_id,
                                undoable=re_env.undoable,
                                seq=_next_seq(),
                            )
                        )
                        if ce.name != turn_context.USER_ASK_TOOL and not re_env.ok:
                            unresolved_failures.append(
                                dict(
                                    tool=ce.name,
                                    target=tgt,
                                    writeIntentDigest="",
                                    errorCode=re_env.error_code or "TOOL_EXECUTION_FAILED",
                                    effect=eff,
                                    status=re_env.status,
                                    mutated=re_env.mutated,
                                    projectId=pid,
                                    sessionId=sid,
                                    studioId=str(ctx.get("studioId") or ""),
                                    summary=re_env.summary,
                                    reason=re_env.summary,
                                    callId=ce.call_id,
                                    runId=rid,
                                )
                            )
                        if ce.name == "tools.describe" and re_env.ok:
                            tools.discovery_view(agent, ctx, tools.registry(ctx), data=re_env.data)
                        elif re_env.ok and ce.name not in turn_context.core_names(ctx):
                            tools.discovery_view(agent, ctx, tools.registry(ctx), used=ce.name)
                        await adapter.submit_tool_result(session_handle, re_env)
                    watch.record(mixed_fps)
                    continue

                # Standalone user.ask call
                ce = pending_calls[0]
                t_perf = time.perf_counter()
                raw_text = "".join(text_chunks).strip()
                card, qc_err = normalize_question_card(
                    ce.arguments,
                    fallback_question=raw_text,
                    card_id=f"qcard_{rid}_{step}",
                )
                await emit({"type": "tool_start", "id": f"{rid}_{step}_{ce.call_id}", "tool": ce.name, "detail": "展示创意选项卡"})
                if qc_err or card is None:
                    err_summary = f"选项卡格式无效：{qc_err}"
                    re_env = ToolResultEnvelope(
                        call_id=ce.call_id,
                        ok=False,
                        verified=False,
                        mutated=False,
                        status="rejected",
                        error_code="INVALID_QUESTION_CARD",
                        summary=err_summary,
                    )
                    turn_tel.record_tool(
                        tool=ce.name,
                        effect="read",
                        started_at=t_perf,
                        ended_at=time.perf_counter(),
                        ok=False,
                        call_id=ce.call_id,
                        cache_hit=False,
                    )
                    ev_item = dict(
                        tool=ce.name,
                        detail="展示创意选项卡",
                        ok=False,
                        summary=err_summary[:460],
                        verified=False,
                        mutated=False,
                        callId=ce.call_id,
                        target="",
                        effect="read",
                        errorCode="INVALID_QUESTION_CARD",
                    )
                    ev_item.update(extract_diff_stats(ce.name, ce.arguments, {"data": re_env.data}))
                    events.append(ev_item)
                    agent.journal.event(rid, "tool", ev_item)
                    await emit({"type": "tool_end", "id": f"{rid}_{step}_{ce.call_id}", **ev_item})
                    await _emit_me(
                        pe_mod.make_tool_result(
                            turn_id=rid,
                            session_id=sid,
                            call_id=ce.call_id,
                            ok=False,
                            status=re_env.status,
                            summary=re_env.summary,
                            error_code=re_env.error_code,
                            operation_id=None,
                            undoable=False,
                            seq=_next_seq(),
                        )
                    )
                    await adapter.submit_tool_result(session_handle, re_env)
                    watch.record([_canonical_obs_fingerprint(ce.name, ce.arguments, {"ok": False, "errorCode": "INVALID_QUESTION_CARD"})])
                    continue

                # Valid standalone user.ask: clean prior format errors, pair tool_result, emit question_card & pause.
                unresolved_failures[:] = [
                    f for f in unresolved_failures
                    if f.get("errorCode") != "INVALID_QUESTION_CARD"
                ]
                ctx["questionCard"] = card
                ok_summary = "已向用户展示选项卡片，等待用户选择。"
                re_env = ToolResultEnvelope(
                    call_id=ce.call_id,
                    ok=True,
                    verified=True,
                    mutated=False,
                    status="waiting_user",
                    summary=ok_summary,
                    data={"questionCard": card},
                )
                turn_tel.record_tool(
                    tool=ce.name,
                    effect="read",
                    started_at=t_perf,
                    ended_at=time.perf_counter(),
                    ok=True,
                    call_id=ce.call_id,
                    cache_hit=False,
                )
                ev_item = dict(
                    tool=ce.name,
                    detail="展示创意选项卡",
                    ok=True,
                    summary=ok_summary,
                    verified=True,
                    mutated=False,
                    callId=ce.call_id,
                    target="",
                    effect="read",
                )
                ev_item.update(extract_diff_stats(ce.name, ce.arguments, {"data": re_env.data}))
                events.append(ev_item)
                agent.journal.event(rid, "tool", ev_item)
                await emit({"type": "tool_end", "id": f"{rid}_{step}_{ce.call_id}", **ev_item})
                await adapter.submit_tool_result(session_handle, re_env)
                await _emit_me(
                    pe_mod.make_tool_result(
                        turn_id=rid,
                        session_id=sid,
                        call_id=ce.call_id,
                        ok=True,
                        status=re_env.status,
                        summary=re_env.summary,
                        error_code=None,
                        operation_id=None,
                        undoable=False,
                        seq=_next_seq(),
                    )
                )
                await emit({
                    "type": "question_card",
                    "sessionId": sid,
                    "runId": rid,
                    "questionCard": card,
                })
                clean_reply = _clean_qcard_text(raw_text, 2000, multiline=True)
                reply = clean_reply or (
                    (card["recap"] + "\n\n" if card["recap"] else "") + card["question"]
                )
                if not first_text_emitted and reply:
                    await _emit_me(pe_mod.make_text_delta(turn_id=rid, session_id=sid, text=reply, seq=_next_seq()))
                    first_text_emitted = True
                turn_tel.mark_first_user_visible("text")
                await _emit_me(pe_mod.make_turn_completed(turn_id=rid, session_id=sid, seq=_next_seq()))
                suggested_engine = ce.arguments.get("suggestedEngine")
                exit_kind = "propose"
                outcome = None
                break

            await commentary.publish(ctx, emit, turn_tel, step, "".join(text_chunks), len(events), promote=True)
            if any(turn_context.wait_for_studio(ce.name, ce.arguments) for ce in pending_calls):
                await collect_studio(wait=True)
            remaining_ok, limit_msg = policy.check_turn_budget(step, int(acc.finalize().get("totalTokens") or 0))
            if not remaining_ok:
                exit_kind, reply, error_reason = "budget", limit_msg, limit_msg
                break
            for ce in pending_calls:
                await emit({"type": "tool_start", "id": f"{rid}_{step}_{ce.call_id}", "tool": ce.name, "detail": tools.LABELS.get(ce.name, ce.name)})
            t_mono = time.monotonic()
            t_perf = time.perf_counter()
            res_envs, cache_hits_flags, tool_spans = await _execute_native_batch_with_cache(
                bridge,
                read_cache,
                agent,
                ctx,
                pending_calls,
                step=step,
                cancel_event=cancel_event,
                turn_tel=turn_tel,
            )
            t_end_perf = time.perf_counter()
            tool_total_sec += time.monotonic() - t_mono
            ctx["_nativeToolSec"] = tool_total_sec
            watch.record([_canonical_obs_fingerprint(c.name,c.arguments,{"ok":r.ok,"data":r.data,
                            "errorCode":r.error_code, "summary":r.summary}) for c,r in zip(pending_calls,res_envs)]
                         if not any(r.mutated for r in res_envs) else [])
            for ce, re_env, is_cache_hit, (sp_start, sp_end) in zip(pending_calls, res_envs, cache_hits_flags, tool_spans):
                eff = ("read" if authz.operation_effect(ce.name) == "read"
                       else infer_operation_effect(ce.name, ce.arguments))
                if re_env.ok and re_env.verified and re_env.mutated:
                    eff = delivery.confirmed_effect(ce.name, eff, re_env.data)
                tgt = infer_operation_target(ce.name, ce.arguments, re_env.data)
                turn_tel.record_tool(
                    tool=ce.name,
                    effect=eff,
                    started_at=sp_start or t_perf,
                    ended_at=sp_end or t_end_perf,
                    ok=re_env.ok,
                    call_id=ce.call_id,
                    cache_hit=is_cache_hit,
                )
                ev_item = dict(
                    tool=ce.name,
                    detail=tools.LABELS.get(ce.name, ce.name),
                    ok=re_env.ok,
                    summary=re_env.summary[:460],
                    verified=re_env.verified,
                    mutated=re_env.mutated,
                    callId=ce.call_id,
                    target=tgt,
                    effect=eff,
                )
                if re_env.mutated and re_env.verified:
                    ev_item.update(extract_diff_stats(ce.name, ce.arguments, {"data": re_env.data}))
                if re_env.status in ("awaiting_approval", "skipped"):
                    ev_item["status"] = re_env.status
                events.append(ev_item)
                agent.journal.event(rid, "tool", ev_item)
                await emit({"type": "tool_end", "id": f"{rid}_{step}_{ce.call_id}", **ev_item})
                await _emit_me(
                    pe_mod.make_tool_result(
                        turn_id=rid,
                        session_id=sid,
                        call_id=ce.call_id,
                        ok=re_env.ok,
                        status=re_env.status,
                        summary=re_env.summary,
                        error_code=re_env.error_code,
                        operation_id=re_env.operation_id,
                        undoable=re_env.undoable,
                        seq=_next_seq(),
                    )
                )
                # Only a verified retry of the same scoped read can resolve
                # that failure. Never clear writes or unrelated observations.
                query_key = digest([pid, sid, ctx.get("scopeEpoch"), ctx.get("studioId"),
                                    ce.name, ce.arguments]) if eff == "read" and ce.name in tools.BATCH_READS else ""
                if query_key and re_env.ok and re_env.verified and not re_env.mutated:
                    unresolved_failures[:] = [
                        f for f in unresolved_failures
                        if not (f.get("queryKey") == query_key and f.get("effect") == "read"
                                and f.get("mutated") is False and f.get("runId") == rid)
                    ]
                if re_env.status == "awaiting_approval":
                    exit_kind = state = "awaiting_approval"
                    reply = re_env.summary
                elif re_env.status == "skipped":
                    pass
                elif re_env.mutated and re_env.verified:
                    re_data = re_env.data if isinstance(re_env.data, dict) else {}
                    write_intent = infer_write_intent_digest(ce.name, ce.arguments)
                    verified_writes.append(
                        dict(
                            id=re_env.operation_id or ce.call_id,
                            callId=re_env.operation_id or ce.call_id,
                            projectId=pid,
                            tool=ce.name,
                            target=tgt,
                            effect=eff,
                            undoToken="host_managed" if re_env.undoable else None,
                            runId=rid,
                        )
                    )
                    kept_failures, _ = _reconcile_recovered_write_failures(
                        unresolved_failures,
                        tool_name=ce.name,
                        op_target=tgt,
                        data=re_data,
                        write_intent_digest=write_intent,
                        project_id=pid,
                        studio_id=str(ctx.get("studioId") or ""),
                        call_id=re_env.operation_id or ce.call_id,
                        write_ok=re_env.ok,
                        write_mutated=re_env.mutated,
                        write_verified=re_env.verified,
                        session_id=sid,
                        run_id=rid,
                        args=ce.arguments,
                    )
                    unresolved_failures[:] = kept_failures
                    turn_tel.mark_milestone("write")
                    if "_nativeFirstWriteSec" not in ctx:
                        ctx["_nativeFirstWriteSec"] = round(time.monotonic() - start, 3)
                elif not re_env.ok:
                    re_fail_data = re_env.data if isinstance(re_env.data, dict) else {}
                    fail_cand = str(
                        re_fail_data.get("candidateId")
                        or re_fail_data.get("recoveredFromCandidateId")
                        or (ce.arguments.get("candidateId") if isinstance(ce.arguments, dict) else "")
                        or ""
                    ).strip()
                    fail_title = (
                        str(ce.arguments.get("title") or ce.arguments.get("name") or "").strip()[:80]
                        if isinstance(ce.arguments, dict)
                        else ""
                    )
                    unresolved_failures.append(
                        dict(
                            tool=ce.name,
                            target=tgt,
                            queryKey=query_key,
                            writeIntentDigest=infer_write_intent_digest(ce.name, ce.arguments) if eff != "read" else "",
                            casRetryDigest=_cas_retry_digest(ce.name, ce.arguments),
                            errorCode=(re_fail_data.get("code") if ce.name == "operation.undo" else None)
                            or re_env.error_code or "TOOL_EXECUTION_FAILED",
                            effect=eff,
                            status=re_env.status,
                            mutated=re_env.mutated,
                            projectId=pid,
                            sessionId=sid,
                            studioId=str(ctx.get("studioId") or ""),
                            candidateId=fail_cand,
                            assetTitle=fail_title,
                            summary=re_env.summary,
                            reason=re_env.summary,
                            callId=ce.call_id,
                            runId=rid,
                        )
                    )
                if re_env.ok and ce.name == "web.build":
                    turn_tel.mark_milestone("build")
                    if "_nativeFirstBuildSec" not in ctx:
                        ctx["_nativeFirstBuildSec"] = round(time.monotonic() - start, 3)
                elif re_env.ok and ce.name == "web.verify":
                    turn_tel.mark_milestone("interaction_verified")
                    if "_nativeFirstVerifySec" not in ctx:
                        ctx["_nativeFirstVerifySec"] = round(time.monotonic() - start, 3)
                if ce.name == "tools.describe" and re_env.ok:
                    tools.discovery_view(agent, ctx, tools.registry(ctx), data=re_env.data)
                elif re_env.ok and (re_env.mutated or ce.name not in turn_context.core_names(ctx)):
                    tools.discovery_view(agent, ctx, tools.registry(ctx), used=ce.name)
                await adapter.submit_tool_result(session_handle, re_env)
            if cancel_event is not None and cancel_event.is_set():
                post_cancel_at = time.perf_counter()
                await _emit_me(pe_mod.make_cancelled(turn_id=rid, session_id=sid, seq=_next_seq()))
                turn_tel.record_stage_ms("cancelToStoppedMs", (time.perf_counter() - post_cancel_at) * 1000.0)
                turn_tel.record_error_category("CANCELLED")
                exit_kind, state, reply = "cancelled", "cancelled", "已停止后续操作。"
                break
            if exit_kind == "awaiting_approval":
                break
            continue

        suggested_engine = proposed_engine
        reply = "".join(text_chunks).strip()
        if not reply and not verified_writes:
            raise ValueError("模型没有返回正文或可验证的操作。")
        await _emit_me(pe_mod.make_turn_completed(turn_id=rid, session_id=sid))
        exit_kind = "finish"
        outcome = "completed" if verified_writes else "answer"
        break
    budget_report = None
    if exit_kind == "budget":
        tokens = int(acc.finalize().get("totalTokens") or 0)
        limit = getattr(policy, "max_tokens_per_turn", 0)
        if error_reason == _NO_PROGRESS:
            budget_report = {"stopReason": "NO_PROGRESS", "stepsUsed": valid, "tokensUsed": tokens}
        else:
            budget_report, reply = turn_context._build_budget_report(
                stop_reason="token_budget" if limit and tokens >= limit else "step_budget",
                step=valid, policy=policy, tokens_used=tokens, elapsed_sec=time.monotonic() - start,
                events=events, unresolved_failures=unresolved_failures, goals=(base.get("task") or {}).get("goals") or [],
                verified_writes=verified_writes,
            )
            error_reason = reply
    return {
        "budget_report": budget_report,
        "suggested_engine": suggested_engine,
        "approval_context": bridge.pending_approval,
        "exit_kind": exit_kind,
        "state": state,
        "reply": reply,
        "outcome": outcome,
        "error_reason": error_reason,
        "valid": valid,
        "model_total_sec": model_total_sec,
        "tool_total_sec": tool_total_sec,
    }
