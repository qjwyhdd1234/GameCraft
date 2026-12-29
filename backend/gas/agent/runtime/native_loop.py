"""Native provider ReAct loop with scoped tools and streaming events."""

import asyncio
import time
from contextlib import aclosing
from itertools import count
from . import commentary, delivery, native_tool_schema, provider_events as pe_mod, tools
from .adapters.request_state import input_allowance
from .continuity import ProgressWatch
from .contracts import infer_operation_effect, infer_operation_target, infer_write_intent_digest, uid
from .provider_adapter import ModelSessionHandle
from .provider_contracts import (
    ModelBinding,
    ModelRequest,
    ToolCallEnvelope,
    ToolResultEnvelope,
    classify_runtime_error,
)
from .result_projector import _canonical_obs_fingerprint
from .telemetry import TurnTelemetry
from .tool_bridge import ToolBridge
from .turn_lifecycle import _MODEL_IDLE_SEC, _NO_PROGRESS, _reconcile_recovered_write_failures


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
    loaded = set()
    watch = ProgressWatch()
    for step in count(1):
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
        ctx_proj = turn_context.native_projection(ctx, history, base, tool_defs, index)
        if cancel_event is not None and cancel_event.is_set():
            try:
                await adapter.cancel(session_handle, "user_cancelled")
            except Exception:
                pass
            await _emit_me(pe_mod.make_cancelled(turn_id=rid, session_id=sid, seq=_next_seq()))
            turn_tel.record_error_category("CANCELLED")
            exit_kind, state, reply = "cancelled", "cancelled", "已停止后续操作。"
            break

        model_req = ModelRequest(
            turn_id=rid,
            project_id=pid,
            session_id=sid,
            user_text=(str(req.get("user_text") or "") if step == 1 else
                       "\n".join(note["text"] for note in new_notes or [])),
            engine_kind=str(ctx.get("engineKind") or "roblox"),
            project_root=str(ctx.get("projectRoot") or ""),
            scope_epoch=str(ctx.get("scopeEpoch") or ""),
            source_revision=str(ctx.get("sourceRevision") or ""),
            context_projection=dict(ctx_proj),
            tool_catalog_ref=tool_catalog_ref,
            attachments=[],
            response_mode="native",
            effort=model_binding.effort,
            max_output_tokens=int(getattr(policy, "output_reserve_tokens", 8192) or 8192),
            continuation=step > 1,
            input_limit_tokens=input_allowance(policy, model_binding.model_id, model_binding.provider_id),
        )

        pending_calls: list[ToolCallEnvelope] = []
        text_chunks: list[str] = []
        turn_error: dict | None = None
        turn_cancelled = False
        usage = {}
        first_delta_ms = None
        provider_ok = False
        m_start = time.perf_counter()
        m_mono = time.monotonic()
        try:
            async for ev in _native_stream(adapter, session_handle, model_req, idle_sec):
                if cancel_event is not None and cancel_event.is_set():
                    turn_cancelled = True
                    try:
                        await adapter.cancel(session_handle, "user_cancelled")
                    except Exception:
                        pass
                    break
                # The orchestrator owns the turn lifecycle. A provider response
                # ending in a tool call must not mark the entire turn complete.
                if ev.type in ("model_session_started", "model_turn_started", "model_turn_completed"):
                    continue
                if ev.type != "model_cancelled":
                    await _emit_me(ev)
                if ev.type == "model_text_delta":
                    chunk = str(ev.payload.get("text") or "")
                    if chunk:
                        if first_delta_ms is None:
                            first_delta_ms = (time.perf_counter() - m_start) * 1000
                        text_chunks.append(chunk)
                        if not first_text_emitted:
                            first_text_emitted = True
                            turn_tel.mark_event("firstModelText")
                            turn_tel.mark_first_useful()
                            turn_tel.mark_first_user_visible("text")
                elif ev.type == "model_status":
                    lbl = str(ev.payload.get("message") or "").strip()
                    if lbl:
                        await status(lbl)
                elif ev.type == "model_tool_call":
                    call_id = str(ev.payload.get("callId") or ev.payload.get("call_id") or uid("call"))
                    t_name = str(ev.payload.get("name") or "").strip()
                    if t_name not in reverse:
                        raise ValueError("模型请求的工具未在本次目录中注册。")
                    t_name = reverse[t_name]
                    t_args = ev.payload.get("arguments")
                    t_name, t_args = turn_context.decode_call(t_name, t_args or {}, loaded)
                    idem_key = f"{rid}:{call_id}:{t_name}"
                    pending_calls.append(
                        ToolCallEnvelope(
                            call_id=call_id,
                            provider_call_id=str(ev.payload.get("providerCallId") or call_id),
                            name=t_name,
                            arguments=t_args if isinstance(t_args, dict) else {},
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
                    turn_cancelled = True
                    break
            provider_ok = not turn_error and not turn_cancelled and bool(text_chunks or pending_calls)
        except TimeoutError:
            raise
        except asyncio.CancelledError:
            turn_cancelled = True
            try:
                await adapter.cancel(session_handle, "user_cancelled")
            except Exception:
                pass
        except BaseException as exc:
            err_cat = getattr(exc, "error_category", None) or classify_runtime_error(exc)
            err_msg = str(exc)[:400] or type(exc).__name__
            turn_error = {"errorCategory": err_cat, "message": err_msg}
            await _emit_me(
                pe_mod.make_error(turn_id=rid, session_id=sid, message=err_msg, code=err_cat, seq=_next_seq())
            )
        finally:
            model_total_sec += time.monotonic() - m_mono
            # Even timeouts and providers without usage metadata cost wall time.
            ctx["_nativeModelSec"] = model_total_sec
            if model_req.wire_metrics:
                ctx["_wireBudget"] = dict(model_req.wire_metrics)
            acc.add_usage(usage or None, source="normalized", model=model_binding.model_id,
                          responded=provider_ok, attempt_id=f"{rid}_s{step}")
            turn_tel.record_provider(
                provider=model_binding.provider_id, model=model_binding.model_id,
                started_at=m_start, ended_at=time.perf_counter(), ttft_ms=first_delta_ms,
                prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
                cached_tokens=usage.get("cached_tokens"), invisible_tokens=usage.get("thinking_tokens"),
                usage_source=model_binding.protocol, provider_reported=bool(usage),
                attempt_id=f"{rid}_s{step}", decision_step=step, ok=provider_ok,
            )

        if model_sessions is not None and session_handle.native_session_id:
            model_sessions.record_native_session(session_handle, session_handle.native_session_id)

        if turn_cancelled:
            await _emit_me(pe_mod.make_cancelled(turn_id=rid, session_id=sid, seq=_next_seq()))
            turn_tel.record_error_category("CANCELLED")
            exit_kind, state, reply = "cancelled", "cancelled", "已停止后续操作。"
            break

        if turn_error is not None:
            err_cat = str(turn_error.get("errorCategory") or classify_runtime_error(str(turn_error.get("message") or "")))
            err_msg = str(turn_error.get("message") or "模型调用失败")[:450]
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
            res_envs = await bridge.execute_batch(
                agent,
                ctx,
                pending_calls,
                step=step,
                cancel_event=cancel_event,
            )
            t_end_perf = time.perf_counter()
            tool_total_sec += time.monotonic() - t_mono
            ctx["_nativeToolSec"] = tool_total_sec
            watch.record([_canonical_obs_fingerprint(c.name,c.arguments,{"ok":r.ok,"data":r.data,
                            "errorCode":r.error_code, "summary":r.summary}) for c,r in zip(pending_calls,res_envs)]
                         if not any(r.mutated for r in res_envs) else [])
            for ce, re_env in zip(pending_calls, res_envs):
                eff = infer_operation_effect(ce.name, ce.arguments)
                if re_env.ok and re_env.verified and re_env.mutated:
                    eff = delivery.confirmed_effect(ce.name, eff, re_env.data)
                tgt = infer_operation_target(ce.name, ce.arguments, re_env.data)
                turn_tel.record_tool(
                    tool=ce.name,
                    effect=eff,
                    started_at=t_perf,
                    ended_at=t_end_perf,
                    ok=re_env.ok,
                    call_id=ce.call_id,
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
                if re_env.mutated and re_env.verified:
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
                            writeIntentDigest=infer_write_intent_digest(ce.name, ce.arguments) if eff != "read" else "",
                            errorCode=re_env.error_code or "TOOL_EXECUTION_FAILED",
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
                if ce.name == "tools.describe" and re_env.ok:
                    data = re_env.data
                    for entry in data.get("tools") or [data.get("tool")]:
                        if isinstance(entry, dict) and entry.get("available"):
                            loaded.add(entry["name"])
                await adapter.submit_tool_result(session_handle, re_env)
            if cancel_event is not None and cancel_event.is_set():
                await _emit_me(pe_mod.make_cancelled(turn_id=rid, session_id=sid, seq=_next_seq()))
                turn_tel.record_error_category("CANCELLED")
                exit_kind, state, reply = "cancelled", "cancelled", "已停止后续操作。"
                break
            continue

        reply = "".join(text_chunks).strip()
        if not reply and not verified_writes:
            raise ValueError("模型没有返回正文或可验证的操作。")
        await _emit_me(pe_mod.make_turn_completed(turn_id=rid, session_id=sid))
        exit_kind = "finish"
        outcome = "completed" if verified_writes else "answer"
        break
    return {
        "exit_kind": exit_kind,
        "state": state,
        "reply": reply,
        "outcome": outcome,
        "error_reason": error_reason,
        "valid": valid,
        "model_total_sec": model_total_sec,
        "tool_total_sec": tool_total_sec,
    }
