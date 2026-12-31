"""Observe, decide and verify. Public entry points shared by the desktop and agents."""

import asyncio
import json
import os
import time
from dataclasses import asdict
from datetime import datetime, timezone
from itertools import count
from pathlib import Path
from . import (
    adapters as adapters_mod,
    commentary,
    context_budget,
    delivery,
    intake,
    observation_summary,
    planner_pool,
    provider_events as pe_mod,
    playtest,
    providers as providers_mod,
    read_freshness,
    scene,
    session_compaction,
    tasks as tasks_mod,
    tools,
    transactions,
    turn_context,
    web as web_mod,
)
from .. import models as models_mod
from ..domain_workflows import build_model_decides_context
from ..telemetry import TurnMetricsAccumulator
from .adapters.request_state import input_allowance
from .continuity import ProgressWatch, resume_context, revalidate_reads
from .contracts import (
    Decision,
    INACTIVE_GOAL_STATUSES,
    digest,
    encode,
    infer_operation_effect,
    infer_operation_target,
    infer_read_query_key,
    infer_write_intent_digest,
    normalize_target,
    uid,
    validate_goal_binding,
)
from .native_loop import _CompatSessionOpener, _binding_from_ctx, _native_stream, _run_native_adapter_loop
from .provider_contracts import strip_sensitive_payload
from .result_projector import (
    _INTERNAL_RESULT_FIELDS,
    _OBS_VOLATILE_KEYS,
    _PRESERVED_SUMMARY_KEYS,
    _canonical_obs_fingerprint,
    extract_diff_stats,
    _compact_prompt_payload,
    _compact_result_entry,
    _compact_results_list,
    _fold_read_many_item,
    _slice_coverage_sig,
    _strip_internal_fields,
    _strip_obs_noise,
    summarize,
)
from .telemetry import TurnTelemetry
from .turn_context import (
    SYSTEM,
    _MAX_PROMPT_COMPLETED_OPS,
    _build_budget_report,
    _compact_arg_block,
    _find_balanced_brace_end,
    _safe_compact_prompt_tools,
    _task_prompt_view,
    _visual_state,
    project_prompt_budget,
    serialize_model_payload,
)
from .turn_ledger import TurnLedger, recent_turn_references
from .turn_lifecycle import (
    _EXPLORATORY_READ_TOOLS,
    _FATAL_CONVERGENCE_CODES,
    _MODEL_IDLE_SEC,
    _NON_CACHEABLE_READ_TOOLS,
    _NO_PROGRESS,
    _REQUIRED_VERIFICATION_READ_TOOLS,
    _cas_retry_digest,
    _check_web_delivery,
    _clear_resolved_read_failures,
    _export_stamp,
    _export_stat_sig,
    _failure_progress_signature,
    _is_explicit_cancel,
    _mark_superseded_read_failures,
    _merge_goals,
    _reconcile_recovered_write_failures,
    _record_user_preview,
    _stage_evidence,
    _timeout_delivery_state,
    _verified_write_targets,
    finish_turn,
    handle_interruption,
    steering_handlers,
)


def _decision_issue(exc):
    """Only publish host-controlled codes, safe hints and offsets. Never echo the model output."""
    if isinstance(exc, json.JSONDecodeError):
        return "DECISION_JSON", f"JSON 语法错误，行 {exc.lineno} 列 {exc.colno}。检查引号、换行转义和闭合。"
    # Static contract errors only. Unknown exceptions may contain arbitrary values.
    msg = str(exc)
    if msg == "questionCard 仅可用于 clarify 或 propose 决策。":
        return "DECISION_QCARD_KIND", msg
    if msg.startswith("questionCard 无效："):
        return "DECISION_QCARD_INVALID", msg
    return {
        "重复字段": ("DECISION_DUPLICATE", "同一个 JSON 对象中不能有重复字段。"),
        "未知的决策字段": ("DECISION_FIELDS", "只使用契约列出的顶层字段，工具参数应放入 args。"),
        "缺少工具名": ("DECISION_TOOL", "单项工具请求应指定 tool。"),
        "goals 条目缺少 id/target/effect": ("DECISION_GOALS", "每个目标都需要 id、target 和 effect。"),
        "observe 不能同时指定 tool/args 与 calls": ("DECISION_BATCH", "观察请求仅选用 calls 或 tool 与 args 其中一种形式。"),
    }.get(msg, ("DECISION_SCHEMA", "决策对象未通过结构校验，检查 kind 对应的字段和类型。"))


def _record_truncation_savings(turn_tel_ref, projected):
    if not (
        turn_tel_ref is not None
        and isinstance(projected, dict)
        and projected.get("truncated") is True
    ):
        return
    fn = getattr(turn_tel_ref, "record_token_savings", None)
    if not callable(fn):
        return
    omitted = projected.get("omittedChars")
    if not (isinstance(omitted, (int, float)) and not isinstance(omitted, bool) and omitted > 0):
        return
    try:
        import inspect

        kwargs = {"truncated_tool_results": 1, "truncated_omitted_chars": int(omitted)}
        sig = inspect.signature(fn)
        if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
            kwargs = {k: v for k, v in kwargs.items() if k in sig.parameters}
        if kwargs:
            fn(**kwargs)
    except (TypeError, ValueError):
        return


def _summarize_with_tel(res_obj, turn_tel_ref):
    projected = summarize(res_obj)
    _record_truncation_savings(turn_tel_ref, projected)
    return projected


def _client_supports_images(client) -> bool:
    fn = getattr(client, "supports_images", None)
    if callable(fn):
        try:
            return bool(fn())
        except Exception:
            return False
    return bool(fn)


def _extract_provider_usage_fields(usage_raw: dict, source: str) -> dict[str, int | None]:
    """Extract normalized optional token counts keeping explicit 0 distinct from unknown None.

    Delegates directly to `models.normalize_provider_usage` so models, agent telemetry,
    and runtime telemetry share a single non-double-counting normalization contract (B09).
    """
    norm = models_mod.normalize_provider_usage(usage_raw, source)
    return {
        "prompt_tokens": norm.get("prompt_tokens"),
        "completion_tokens": norm.get("completion_tokens"),
        "cached_tokens": norm.get("cached_tokens"),
        "invisible_tokens": norm.get("invisible_tokens"),
    }


def _record_provider_telemetry(
    turn_tel_ref: TurnTelemetry | None,
    *,
    client,
    result_or_info: dict | None,
    t_tel_start: float,
    t_tel_end: float,
    attempt_id: str,
    decision_step: int | None,
    default_ok: bool,
    prompt_breakdown: dict | None = None,
    image_bytes: int | None = None,
) -> None:
    """Record one or more provider attempts into TurnTelemetry, consistent with TurnMetricsAccumulator."""
    if turn_tel_ref is None:
        return
    provider = str(getattr(getattr(client, "binding", None), "provider", "") or "")
    binding_model = str(getattr(getattr(client, "binding", None), "model", "") or "")
    tool_bytes = prompt_breakdown.get("results") if isinstance(prompt_breakdown, dict) else None

    def _sec_to_ms(val) -> float | None:
        return round(float(val) * 1000.0, 2) if isinstance(val, (int, float)) and not isinstance(val, bool) else None

    if not isinstance(result_or_info, dict):
        turn_tel_ref.record_provider(
            provider=provider,
            model=binding_model,
            started_at=t_tel_start,
            ended_at=t_tel_end,
            tool_bytes=tool_bytes,
            image_bytes=image_bytes,
            usage_source="unknown",
            provider_reported=False,
            attempt_id=attempt_id,
            decision_step=decision_step,
            ok=bool(default_ok),
        )
        return

    raw_attempts = result_or_info.get("cli_attempts")
    attempts = [a for a in raw_attempts if isinstance(a, dict)] if isinstance(raw_attempts, list) else []
    u_source_base = str(result_or_info.get("usage_source") or provider or "")

    # duration_sec and TTFT start *after* launch. The turn clock also
    # includes CLI discovery, login checks, process creation and retries.
    clock = result_or_info.get("_cli_timing")

    def anchor(index, field, fallback):
        if isinstance(clock, (list, tuple)) and 0 <= index < len(clock):
            pair = clock[index]
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                value = pair[field]
                if type(value) in (int, float) and t_tel_start <= value <= t_tel_end:
                    return value
        return fallback

    if len(attempts) > 1:
        cursor = t_tel_start
        first_transport_at: float | None = None
        first_text_at: float | None = None
        for idx, att in enumerate(attempts):
            is_last = idx == len(attempts) - 1
            raw_dur = att.get("duration_sec")
            if is_last:
                span_end = max(cursor, t_tel_end)
            elif isinstance(raw_dur, (int, float)) and not isinstance(raw_dur, bool) and raw_dur >= 0:
                span_end = min(t_tel_end, cursor + float(raw_dur))
            else:
                span_end = cursor
            if not is_last:
                span_end = max(cursor, anchor(idx + 1, 0, span_end))
            stream_start = max(cursor, anchor(idx, 1, cursor))
            raw_first_tr = att.get("first_transport_sec")
            raw_ttft = att.get("ttft_sec")
            if first_transport_at is None and isinstance(raw_first_tr, (int, float)) and not isinstance(raw_first_tr, bool):
                first_transport_at = min(span_end, stream_start + max(0.0, float(raw_first_tr)))
            att_ok = bool(att.get("ok"))
            if first_text_at is None and default_ok and att_ok and isinstance(raw_ttft, (int, float)) and not isinstance(raw_ttft, bool):
                first_text_at = min(span_end, stream_start + max(0.0, float(raw_ttft)))
            u_raw = att.get("usage") if isinstance(att.get("usage"), dict) else {}
            extracted = _extract_provider_usage_fields(u_raw, u_source_base)
            has_reported = any(v is not None for v in extracted.values())
            turn_tel_ref.record_provider(
                provider=provider,
                model=str(att.get("reported_model") or att.get("resolved_model") or binding_model or ""),
                started_at=cursor,
                ended_at=span_end,
                prompt_tokens=extracted["prompt_tokens"],
                completion_tokens=extracted["completion_tokens"],
                cached_tokens=extracted["cached_tokens"],
                invisible_tokens=extracted["invisible_tokens"],
                tool_bytes=tool_bytes if is_last else None,
                image_bytes=image_bytes if is_last else None,
                usage_source=(u_source_base or "provider_reported") if has_reported else "unknown",
                provider_reported=has_reported,
                attempt_id=str(att.get("attemptId") or att.get("attempt_id") or f"{attempt_id}_{idx + 1}"),
                decision_step=decision_step,
                ok=att_ok,
                spawn_ms=_sec_to_ms(att.get("process_spawn_sec")),
                first_transport_ms=_sec_to_ms(raw_first_tr),
                ttft_ms=_sec_to_ms(raw_ttft),
                stream_tail_ms=_sec_to_ms(att.get("stream_tail_sec")),
            )
            cursor = span_end
        if first_transport_at is not None:
            turn_tel_ref.mark_event("firstTransportChunk", at=first_transport_at)
        if default_ok:
            turn_tel_ref.mark_event("firstModelText", at=first_text_at if first_text_at is not None else t_tel_end)
        return

    usage_raw = result_or_info.get("usage") if isinstance(result_or_info.get("usage"), dict) else {}
    extracted = _extract_provider_usage_fields(usage_raw, u_source_base)
    has_reported = any(v is not None for v in extracted.values())
    stream_start = anchor(0, 1, t_tel_start)
    raw_first_tr = result_or_info.get("first_transport_sec")
    raw_ttft = result_or_info.get("ttft_sec")
    if isinstance(raw_first_tr, (int, float)) and not isinstance(raw_first_tr, bool):
        turn_tel_ref.mark_event("firstTransportChunk", at=min(t_tel_end, stream_start + max(0.0, float(raw_first_tr))))
    if default_ok:
        if isinstance(raw_ttft, (int, float)) and not isinstance(raw_ttft, bool):
            turn_tel_ref.mark_event("firstModelText", at=min(t_tel_end, stream_start + max(0.0, float(raw_ttft))))
        else:
            turn_tel_ref.mark_event("firstModelText", at=t_tel_end)
    turn_tel_ref.record_provider(
        provider=provider,
        model=str(result_or_info.get("reported_model") or result_or_info.get("resolved_model") or binding_model or ""),
        started_at=t_tel_start,
        ended_at=t_tel_end,
        prompt_tokens=extracted["prompt_tokens"],
        completion_tokens=extracted["completion_tokens"],
        cached_tokens=extracted["cached_tokens"],
        invisible_tokens=extracted["invisible_tokens"],
        tool_bytes=tool_bytes,
        image_bytes=image_bytes,
        usage_source=(u_source_base or "provider_reported") if has_reported else "unknown",
        provider_reported=has_reported,
        attempt_id=attempt_id,
        decision_step=decision_step,
        ok=bool(default_ok),
        spawn_ms=_sec_to_ms(result_or_info.get("process_spawn_sec")),
        first_transport_ms=_sec_to_ms(raw_first_tr),
        ttft_ms=_sec_to_ms(raw_ttft),
        stream_tail_ms=_sec_to_ms(result_or_info.get("stream_tail_sec")),
    )


async def _decide_with_progress(request, status, step, started, verified_count, stage):
    """Report only measured wait and verified writes. Never echo unparsed CLI data."""
    async def heartbeat():
        while True:
            await asyncio.sleep(15)
            now = time.monotonic()
            await status(
                f"第 {step} 次决策 · {stage()} · 已用 {int(now - started)} 秒 · "
                f"已核验 {verified_count} 项写入 · 可停止"
            )

    ticker = asyncio.create_task(heartbeat())
    try:
        return await request
    finally:
        ticker.cancel()
        await asyncio.gather(ticker, return_exceptions=True)


async def decide(client, prompt, acc, ctx, agent):
    prompt_breakdown = ctx.pop("_currentPromptBreakdown", None)
    attempt = uid("attempt")
    vs = _visual_state(ctx)
    pending_visuals = list(ctx.pop("_pendingVisualAttachments", None) or ())
    base_images = list(ctx.get("images", ()) or ())
    image_specs: list[dict] = []
    evidence_ids: list[str | None] = []
    attached_visuals: list[dict] = []
    ctx["_lastVisualAttemptImages"] = []
    for base_img in base_images:
        if isinstance(base_img, dict):
            spec = dict(base_img)
            image_specs.append(spec)
            evidence_ids.append(spec.get("evidenceId"))
        else:
            image_specs.append({"path": str(base_img)})
            evidence_ids.append(None)
    if pending_visuals:
        if _client_supports_images(client):
            for vis in pending_visuals:
                vp_raw = str(vis.get("path") or "")
                vp = Path(vp_raw)
                if vp_raw and vp.is_file():
                    base_images.append(vp)
                    spec = {
                        "path": str(vp),
                        "evidenceId": vis.get("evidenceId"),
                        "sha256": vis.get("sha256"),
                        "bytes": vis.get("bytes"),
                        "mimeType": vis.get("mimeType") or "image/png",
                    }
                    if vis.get("bytes_data") is not None:
                        spec["bytes_data"] = vis["bytes_data"]
                    image_specs.append(spec)
                    evidence_ids.append(vis.get("evidenceId"))
                    attached_visuals.append(
                        {
                            "attempt": attempt,
                            "evidenceId": vis.get("evidenceId"),
                            "sha256": vis.get("sha256"),
                            "bytes": vis.get("bytes"),
                            "mimeType": vis.get("mimeType") or "image/png",
                        }
                    )
            if attached_visuals:
                vs["imagePrepared"] = True
                vs["imageSubmitted"] = True
                vs["visualAssessment"] = None
                vs["visualReviewed"] = False
                vs["reviewStatus"] = "pending"
                vs["latestSubmittedEvidenceIds"] = [
                    str(x.get("evidenceId") or "").strip()
                    for x in attached_visuals
                    if isinstance(x, dict) and x.get("evidenceId")
                ]
                agent.journal.event(ctx["runId"], "model.visual_submitted", {"attempt": attempt, "images": attached_visuals})
        else:
            ctx["visualInputUnsupported"] = True
            ctx["visualUnsupportedCode"] = "VISION_UNAVAILABLE"
            agent.journal.event(
                ctx["runId"],
                "model.visual_unsupported",
                {
                    "attempt": attempt,
                    "code": "VISION_UNAVAILABLE",
                    "reason": "provider_does_not_support_images",
                    "count": len(pending_visuals),
                },
            )
    req_meta = {"attempt": attempt, **asdict(client.binding)}
    if isinstance(prompt_breakdown, dict):
        req_meta["promptBreakdown"] = prompt_breakdown
    agent.journal.event(ctx["runId"], "model.request", req_meta)
    start = time.monotonic()
    ask_kwargs: dict = {}
    if image_specs or ctx.get("_cliConversationId") or ctx.get("_cancelEvent") is not None or callable(ctx.get("_cliEmitBridge")):
        try:
            import inspect

            sig_target = client.ask
            mock_se = getattr(client.ask, "side_effect", None)
            if callable(mock_se):
                sig_target = mock_se
            sig = inspect.signature(sig_target)
            accepts_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if image_specs:
                if accepts_var_kw or "image_specs" in sig.parameters:
                    ask_kwargs["image_specs"] = image_specs
                if accepts_var_kw or "attempt_id" in sig.parameters:
                    ask_kwargs["attempt_id"] = attempt
                if accepts_var_kw or "evidence_ids" in sig.parameters:
                    ask_kwargs["evidence_ids"] = evidence_ids
            cli_cid = str(ctx.get("_cliConversationId") or "").strip()
            if cli_cid and (accepts_var_kw or "cli_conversation_id" in sig.parameters):
                ask_kwargs["cli_conversation_id"] = cli_cid
            if ctx.get("_cancelEvent") is not None and (accepts_var_kw or "cancel_event" in sig.parameters):
                ask_kwargs["cancel_event"] = ctx["_cancelEvent"]
            if callable(ctx.get("_cliEmitBridge")) and (accepts_var_kw or "emit" in sig.parameters):
                ask_kwargs["emit"] = ctx["_cliEmitBridge"]
        except (TypeError, ValueError):
            pass
    t_tel_start = time.perf_counter()
    turn_tel_pre = ctx.get("_turnTelemetry")
    if turn_tel_pre is not None:
        turn_tel_pre.mark_event("sendStart", at=t_tel_start)
    try:
        result = await client.ask(SYSTEM, prompt, tuple(base_images), **ask_kwargs)
    except BaseException as exc:
        info = getattr(exc, "attempt", None)
        _record_provider_telemetry(
            ctx.get("_turnTelemetry"),
            client=client,
            result_or_info=info if isinstance(info, dict) else None,
            t_tel_start=t_tel_start,
            t_tel_end=time.perf_counter(),
            attempt_id=attempt,
            decision_step=ctx.get("_currentDecisionStep"),
            default_ok=False,
            prompt_breakdown=prompt_breakdown if isinstance(prompt_breakdown, dict) else None,
        )
        vis_rcpt = getattr(exc, "visual_receipt", None)
        if isinstance(vis_rcpt, dict):
            vstate = str(vis_rcpt.get("visualState") or "image_unavailable")
            if vstate in ("image_unavailable", "no_image"):
                vs["imageSubmitted"] = False
            vs["imageResponseReceived"] = False
            vs["visualReviewed"] = False
            vs["reviewStatus"] = vstate
            ctx["_lastVisualAttemptReceipt"] = dict(vis_rcpt)
            agent.journal.event(
                ctx["runId"],
                "model.visual_rejected",
                {"attempt": attempt, "visualReceipt": dict(vis_rcpt)},
            )
        if isinstance(info, dict):
            acc.add_cli_result(info)
        else:
            acc.add_usage(None, responded=False, attempt_id=attempt)
        fail_diag = getattr(exc, "diagnostic", None)
        if not isinstance(fail_diag, dict):
            fail_diag = providers_mod.classify_planning_failure(info if isinstance(info, dict) else None, str(exc))
        fail_meta = {
            "attempt": attempt,
            "reason": type(exc).__name__,
            "diagnostic": {
                "kind": fail_diag.get("kind"),
                "retryable": bool(fail_diag.get("retryable", False)),
                "sandboxViolated": bool(fail_diag.get("sandboxViolated", False)),
                "event": str(fail_diag.get("event") or ""),
            },
        }
        if isinstance(info, dict):
            for dk in (
                "outer_cli_calls",
                "planner_tool_retry_count",
                "planner_tool_retry_from_event",
                "usage_visible",
                "reported_model_present",
                "total_attempts_duration_sec",
                "cli_attempts",
            ):
                if info.get(dk) is not None:
                    fail_meta[dk] = info.get(dk)
        agent.journal.event(ctx["runId"], "model.failed", fail_meta)
        if isinstance(vis_rcpt, dict) and isinstance(exc, ValueError):
            from .providers import PlanningFailure

            pf = PlanningFailure(str(exc), {"ok": False, "error": str(exc), "visualReceipt": dict(vis_rcpt)})
            pf.visual_receipt = dict(vis_rcpt)
            raise pf from exc
        raise
    measurement = (result.get("requestMeasurement") or {}) if isinstance(result, dict) else {}
    if measurement.get("outboundPrefixMatchRatio") is not None:
        ctx.setdefault("_outboundRatios", []).append(measurement["outboundPrefixMatchRatio"])
    vis_receipt = result.get("visualReceipt") if isinstance(result, dict) else None
    if isinstance(vis_receipt, dict):
        ctx["_lastVisualAttemptReceipt"] = dict(vis_receipt)
        actual_imgs = vis_receipt.get("images") or vis_receipt.get("sentImages")
        if isinstance(actual_imgs, list) and actual_imgs:
            verified_sent = [
                {
                    "attempt": vis_receipt.get("attemptId") or attempt,
                    "evidenceId": item.get("evidenceId"),
                    "sha256": item.get("sha256"),
                    "bytes": item.get("bytes"),
                    "mimeType": item.get("mimeType") or "image/png",
                }
                for item in actual_imgs
                if isinstance(item, dict) and item.get("available", True) and item.get("sha256")
            ]
        elif vis_receipt.get("visualState") in ("image_unavailable", "attempted_failed", "no_image"):
            verified_sent = []
        else:
            verified_sent = list(attached_visuals)
    else:
        verified_sent = list(attached_visuals)
    if verified_sent:
        vs["imageResponseReceived"] = True
        ctx.setdefault("providerReceivedImages", []).extend(verified_sent)
        ctx["_lastVisualAttemptImages"] = list(verified_sent)
        agent.journal.event(ctx["runId"], "model.visual_input", {"attempt": attempt, "images": verified_sent})
    elif attached_visuals:
        vs["imageSubmitted"] = False
        vs["imageResponseReceived"] = False
        vs["visualReviewed"] = False
    if client.binding.provider.startswith("cli_"):
        acc.add_cli_result(result)
    else:
        acc.add_usage(
            result.get("usage"),
            source=result.get("usage_source") or client.binding.provider,
            model=client.binding.model,
            reported_model=result.get("reported_model"),
            attempt_id=attempt,
        )
    if isinstance(result, dict):
        new_cli_cid = str(result.get("cli_conversation_id") or "").strip()
        if new_cli_cid:
            ctx["_cliConversationId"] = new_cli_cid
            ms_mgr = ctx.get("_modelSessionManager")
            ms_handle = ctx.get("_modelSessionHandle")
            if ms_mgr is not None and ms_handle is not None:
                ms_mgr.record_native_session(ms_handle, new_cli_cid)
    agent.journal.event(
        ctx["runId"],
        "model.response",
        dict(
            attempt=attempt,
            elapsed=round(time.monotonic() - start, 3),
            requested_model=result.get("requested_model") or getattr(getattr(client, "binding", None), "model", None),
            usage_visible=result.get("usage_visible") if "usage_visible" in result else bool(result.get("usage")),
            reported_model_present=(
                result.get("reported_model_present")
                if "reported_model_present" in result
                else bool(result.get("reported_model"))
            ),
            **{
                k: result.get(k)
                for k in (
                    "resolved_model",
                    "reported_model",
                    "effective_effort",
                    "provider_request_id",
                    "cli_process_started",
                    "process_reused",
                    "http_client_reused",
                    "process_spawn_sec",
                    "first_transport_sec",
                    "ttft_sec",
                    "stream_tail_sec",
                    "outer_cli_calls",
                    "planner_tool_retry_count",
                    "planner_tool_retry_from_event",
                    "total_attempts_duration_sec",
                    "cli_attempts",
                )
            },
        ),
    )
    img_bytes_total = sum(int(x.get("bytes") or 0) for x in verified_sent if isinstance(x, dict)) if verified_sent else (0 if not image_specs else None)
    _record_provider_telemetry(
        ctx.get("_turnTelemetry"),
        client=client,
        result_or_info=result if isinstance(result, dict) else None,
        t_tel_start=t_tel_start,
        t_tel_end=time.perf_counter(),
        attempt_id=attempt,
        decision_step=ctx.get("_currentDecisionStep"),
        default_ok=True,
        prompt_breakdown=prompt_breakdown if isinstance(prompt_breakdown, dict) else None,
        image_bytes=img_bytes_total,
    )
    return result["text"]


async def run(agent, req):
    req = providers_mod.normalize_gemini_request(agent, req)
    ctx, client = intake.resolve(agent, req)
    try:
        return await _run_bound(agent, req, ctx, client)
    finally:
        # Only release a lease after finish_turn and the durable receipt have succeeded.
        if hasattr(client, "end_turn"):
            await client.end_turn()


def _history_stamp(rows):
    return digest([(m.get("id"), m.get("role"), m.get("content"),
                    (m.get("meta") or {}).get("runtimeRefs")) for m in rows])


def _keep_read_planner(tool, result):
    """A rejected local read changes neither the authorization nor the remote conversation."""
    return (tool in {"project.read", "project.read_range", "project.read_many", "project.search", "project.list"}
            and result.get("ok") is False and result.get("status") in (None, "rejected")
            and result.get("mutated") is False
            and result.get("errorCode") in {"NOT_FOUND", "UNSUPPORTED_FILE", "INVALID_ARGUMENT", "INVALID_JSON"}
            and not any(result.get(k) for k in ("requiresApproval", "mutated", "outcomeUnknown",
                                                "requiresReconcile", "stale", "cancelled"))
            and result.get("errorCode") not in _FATAL_CONVERGENCE_CODES)


def _budget_step_payload(base, payload, policy, binding, *, latest_batch_size):
    resolver = getattr(policy, "resolve_model_window_tokens", None)
    window_tokens = (resolver(binding.model, binding.provider) if resolver
                     else getattr(policy, "model_window_tokens", None))
    # This is a complete request, including any replayed results. Cumulative
    # provider usage belongs to check_turn_budget, not to this request's window.
    projection = None
    if binding.provider in ("cli_agy", "cli_codex") and payload.get("results"):
        payload = dict(payload, results=list(payload["results"]))
        projection = context_budget.bound_cli_replay(payload["results"], latest_batch_size)
    result = context_budget.enforce_context_budget(
        payload,
        window_tokens=window_tokens,
        remaining_tokens=window_tokens,
        system_text=SYSTEM,
        latest_batch_size=max(1, latest_batch_size),
        model_name=binding.model,
        provider=binding.provider,
        policy=policy,
        enabled=True,
    )
    if projection:
        result["budget"]["compactionActions"].insert(0, projection)
    if binding.provider == "cli_agy" and result["budget"]["compactionActions"]:
        # These fields are fixed for a resident planner. Carry only the shortened
        # projection forward on this turn's base, leaving the memory source intact.
        for key in ("memory", "memoryFragment"):
            if key in result["payload"] and result["payload"][key] != payload.get(key):
                base[key] = result["payload"][key]
    return result


def _sync_studio_catalog(window, ctx, previous):
    """A mode transition changes the tool boundary, unlike late discovery."""
    if not ctx.get("studioId"):
        return None
    current = (ctx["studioId"], ctx.get("studioMode"), ctx.get("studioEditBound"),
               bool(ctx.get("playtestCrossTurn")))
    if previous is not None and current != previous:
        # Rebuild from the live registry, keeping archived receipts intact.
        window.catalog = None
    return current


async def _run_bound(agent, req, ctx, client):
    sid, pid = ctx["sessionId"], ctx["projectId"]
    binding = client.binding
    studio = {}
    project = agent.config_store.get_project(pid)
    scope = dict(studio=studio, projectBinding=digest(project), worker=ctx["worker"], binding=asdict(binding))
    fingerprint = digest(
        [
            req.get(k)
            for k in (
                "user_text",
                "mode",
                "pick_ids",
                "focused_part_paths",
                "mentioned_files",
                "provider_override",
                "model_override",
                "effort_override",
                "speed",
                "tool_mode",
                "feature_build",
                "preview_only",
            )
        ]
    )
    rid, replay = agent.journal.accept(
        sid, pid, ctx["requestId"], fingerprint, scope, active_run=agent.running.get(sid)
    )
    ctx.update(runId=rid, turnId=rid, operationId=uid("op"))
    sink = req.get("emit")

    async def emit(ev):
        if sink:
            return await sink(dict(ev, request_id=ctx["requestId"], runId=rid))

    async def send_done(result):
        # The durable pendingApproval also backs replay of the public context.
        pending = result.get("pendingApproval")
        if isinstance(pending, dict) and pending.get("approvalContext"):
            result["approvalContext"] = pending["approvalContext"]
        await emit({"type": "done", "message": result["assistantMessage"], **result})
        return result

    if isinstance(replay, dict) and replay.get("_pending_result"):
        running = replay["running"]
        status = "already_running" if running else "unknown"
        summary = (
            "同一请求正在执行，未重复启动模型或写入工程。"
            if running else "上次执行结果未确认，未重复执行。请先核对工程和操作记录。"
        )
        # Both HTTP and WS must carry the same host status. This acknowledgement
        # is not a new operation and cannot confer an undo handle.
        return await send_done({
            "ok": False, "status": status, "assistantMessage": None,
            "code": "REQUEST_IN_FLIGHT" if running else "REQUEST_OUTCOME_UNKNOWN",
            "retryable": running, "runId": rid, "requestId": ctx["requestId"],
            "summary": summary,
            "operationReceipt": {
                "projectId": pid, "sessionId": sid, "turnId": rid, "operationId": rid,
                "status": status, "mutated": False, "undoable": False, "undoKind": "none",
                "mutationStatus": "unknown" if not running else "none", "hostSummary": summary,
            },
        })
    if replay:
        # Never auto-reopen an old canvas on retry, while preserving recoverable draft linkage unless undone.
        if replay.get("status") == "undone":
            replay.pop("deliverable", None)
            if isinstance(replay.get("assistantMessage"), dict):
                replay["assistantMessage"].get("meta", {}).pop("deliverable", None)
            if isinstance(replay.get("systemMessage"), dict):
                replay["systemMessage"].get("meta", {}).pop("deliverable", None)
        elif isinstance(replay.get("deliverable"), dict):
            replayed_deliv = {**replay["deliverable"], "replayed": True, "autoOpen": False}
            replay["deliverable"] = replayed_deliv
            if isinstance(replay.get("operationReceipt"), dict):
                replay["operationReceipt"]["deliverable"] = replayed_deliv
            for msg_key in ("assistantMessage", "systemMessage"):
                if isinstance(replay.get(msg_key), dict):
                    meta = replay[msg_key].get("meta")
                    if isinstance(meta, dict):
                        meta["deliverable"] = replayed_deliv
        return await send_done(replay)
    ctx["emit"] = emit
    if binding.provider != "cli_agy" or ctx["worker"] or ctx.get("approval") or ctx.get("approvals"):
        await planner_pool.invalidate(session_id=sid)
    agent.running[sid] = rid
    # Emit one non-terminal host acceptance ACK immediately after binding requestId/runId.
    await emit({
        "type": "request_ack",
        "requestId": ctx["requestId"],
        "request_id": ctx["requestId"],
        "runId": rid,
        "turnId": rid,
        "projectId": pid,
        "sessionId": sid,
        "status": "accepted",
        "code": "REQUEST_ACCEPTED",
        "terminal": False,
        "nonTerminal": True,
    })
    start = time.monotonic()
    accepted_at_ms = int(time.time() * 1000)
    ctx["timing"] = {}
    events, results, edits = [], [], []
    recovered_failures = []
    model_total_sec = 0.0
    tool_total_sec = 0.0
    prompt_steps = 0
    prompt_max_chars = 0
    prompt_sum_chars = 0
    last_prompt_breakdown: dict = {}
    task_ctx = tasks_mod.build_session_task_context(
        agent,
        pid,
        sid,
        active_task=ctx.get("activeTask") if isinstance(ctx.get("activeTask"), dict) else None,
        include_project_continuity=False,
    )
    active_task = task_ctx["activeTask"]
    task_id = str(task_ctx["taskId"] or "")
    ctx["taskId"] = task_id
    prior_verified = list(task_ctx["priorVerified"])
    turn_goals = list(task_ctx["turnGoals"])
    obs_ledger = observation_summary.ObservationLedger(
        enabled=observation_summary.is_obs_summary_enabled(),
        foreign_ids=tuple(x for x in (sid, pid, rid, task_id) if x),
    )
    prev_model_prompt_text: str | None = None
    valid = 0
    plan_consumed = False
    pending_approval = None
    exit_kind = ""
    outcome = ""
    error_reason = ""
    budget_report: dict | None = None
    read_cache: dict = {}
    failure_streak_sigs: list[tuple[str, str, str, str, str, str]] = []
    seen_write_fail_sigs: set[tuple[str, str, str, str, str, str]] = set()
    post_reject_model_wait_ms: float = 0.0
    post_reject_decisions: int = 0
    post_reject_tool_calls: int = 0
    post_reject_known_tokens: int = 0
    post_reject_has_known_tokens: bool = False
    acc = TurnMetricsAccumulator(**asdict(binding), lane="agent_runtime")

    turn_tel = TurnTelemetry(
        turn_id=rid,
        project_id=pid,
        request_id=ctx["requestId"],
        run_id=rid,
        enabled=True,
    )
    turn_tel.mark_event("scopeReady")
    ledger = TurnLedger(ctx, pid, sid, start, results, obs_ledger, turn_tel, prior_verified, turn_goals)
    ctx["_turnEvidence"] = ledger.goal_evidence
    ctx["_turnFailures"] = ledger.unresolved_failures
    ctx["_turnTelemetry"] = turn_tel
    user_msg = {"content": req["user_text"]}
    state, reply = "", ""

    async def status(text):
        seq = agent.journal.event(rid, "status", {"text": text})
        # Connection/wait labels are neither model output nor useful work.
        await emit(dict(type="status", seq=seq, text=text))

    def ensure_task(initial_status="active", open_question=""):
        nonlocal active_task, task_id
        if not task_id and hasattr(agent.journal, "create_or_update_task"):
            active_task = agent.journal.create_or_update_task(
                sid,
                pid,
                title=req["user_text"][:80],
                status=initial_status,
                goals=ledger.turn_goals,
                open_question=open_question,
                run_id=rid,
            )
            task_id = str(active_task.get("id") or "")
            ctx["taskId"] = task_id
        return task_id

    studio_probe = None

    async def probe_studio():
        # Never change a live registry from a background task. Bind only at
        # decision boundaries when the original project and turn still match.
        try:
            async with asyncio.timeout(10):
                bound = await scene.bind(agent.studio_bridge)
            return dict(bound, studioMode="Edit", studioEditBound=True, playtestCrossTurn=False), ""
        except (TimeoutError, RuntimeError, ValueError, OSError) as exc:
            error = str(exc)[:200] or "Studio 连接超时"
            try:
                async with asyncio.timeout(5):
                    bound = await playtest.reconcile_cross_turn_binding(agent, dict(ctx))
                if bound:
                    return bound, ""
            except (TimeoutError, RuntimeError, ValueError, OSError):
                pass
            return None, error

    async def collect_studio(*, wait=False):
        nonlocal studio_probe
        if studio_probe is None or (not wait and not studio_probe.done()):
            return
        bound, error = await studio_probe
        studio_probe = None
        if not ctx["context_ok"]() or agent.running.get(sid) != rid:
            raise ValueError("当前工程或会话已改变，已停止。")
        if not bound:
            ctx["studioError"] = error
            return
        studio.update(bound)
        with agent.journal.connect() as db:
            db.execute("UPDATE agent_runs SET scope=? WHERE run=?", (encode(scope), rid))
        ctx.pop("studioError", None)
        ctx.update(studio)

    finish_compaction = None
    try:
        prior = agent.db.list_messages(sid, limit=16)
        history = [
            dict(
                id=m.get("id"),
                role=m["role"],
                text=context_budget.preserve_history_turn_bounds(
                    str(m.get("content") or ""),
                    2000,
                    ref=(f"message:{m.get('id')}" if m.get("id") is not None else None),
                ),
                references=(m.get("meta") or {}).get("runtimeRefs", {}),
            )
            for m in prior
            if m.get("role") != "system"
        ]
        user_meta = dict(runId=rid, origin=ctx["origin"], requestId=ctx["requestId"])
        attachments = []
        for raw in req.get("mentioned_files") or ():
            if not isinstance(raw, str) or not raw or not ctx.get("root"):
                continue
            try:
                root = Path(ctx["root"]).resolve()
                path = (root / raw).resolve(strict=True)
                if path.is_file():
                    attachments.append(path.relative_to(root).as_posix())
            except (ValueError, OSError, RuntimeError):
                continue
        if attachments:
            user_meta.update(mentionedFiles=attachments, runtimeRefs={"mentionedFiles": attachments})
        user_meta.update(accessMode="preview" if ctx.get("previewOnly") else ctx["mode"])
        if req.get("hide_user_message"):
            user_meta["hiddenInChat"] = True
        user_msg = agent.db.add_message(
            sid,
            "user",
            req["user_text"],
            pick_ids=req.get("pick_ids"),
            meta=user_meta,
        )
        if not prior:
            agent.db.update_session(sid, title=req["user_text"][:32])
        await status(f"已接收 · {binding.model} · 正在核对可用工具")
        if ctx["allowStudio"]:
            studio_probe = asyncio.create_task(probe_studio())
            ctx["studioError"] = "连接检查中。需要 Studio 能力时可调用 tools.describe 等待检查结果。"
            if ctx["selection"] or ctx.get("modelContext"):
                await collect_studio(wait=True)
            else:
                # Keep a fast existing binding on the first turn, but never
                # serialize the full Studio timeout in front of an ordinary chat.
                await asyncio.wait({studio_probe}, timeout=0.05)
                await collect_studio()
        # Include only live, bound capabilities. No domain or object-specific routes.
        base = turn_context.build_base(ctx, req, history, edits, results)
        grant = ctx.get("approval")
        if (grant and grant.get("project") == pid and grant.get("session") == sid
                and grant.get("state") in ("pending", "approved") and grant.get("expiresAt", 0) > time.time()):
            base["approvalContext"] = {k: grant.get(k) for k in ("tool", "target", "targetVersion", "argsDigest")}
        prior_run = await asyncio.to_thread(
            resume_context, agent.journal, sid, pid, scope["projectBinding"], ctx["worker"], ctx.get("root")
        )
        if prior_run:
            base["resumeContext"] = strip_sensitive_payload(prior_run)
        if getattr(agent, "_tool_discovery", {}).get(sid):
            ctx["_priorAssets"], ctx["_priorWrites"] = await asyncio.to_thread(
                recent_turn_references, agent.journal, ctx, scope["projectBinding"]
            )
        requested_domain = str(req.get("workflow_domain") or "auto").strip().lower() or "auto"
        # Keep an explicit UI hint visible to the model, while making the
        # routing decision and sequence entirely model-owned.  This payload is
        # deliberately independent of the user's wording and never filters the
        # registry below.
        selection_policy = build_model_decides_context(requested_domain=requested_domain)
        if "deferredTools" in req:
            ctx["deferredTools"] = req["deferredTools"]
        # The actual, permission-scoped tool registry below is authoritative. Do
        # not repeat the public catalog, labels and UI descriptions per decision.
        base["capabilitySelection"] = {
            key: selection_policy[key] for key in (
                "routingMode", "modelDecides", "keywordRouting", "fixedWorkflow",
                "domain", "domainLocked", "preferredTools", "userHint",
            )
        }
        base["capabilitySelectionPrompt"] = (
            "先用必要的只读观察核对未知信息。已有充分证据即可行动或交付。"
            "userHint 仅为可选参考，不改变权限或工具。"
        )
        if active_task:
            base["task"] = _task_prompt_view(active_task)
        if ctx.get("activePendingPlan"):
            base["pendingPlan"] = ctx["activePendingPlan"]
        snapshot = ctx["modelContext"]
        if snapshot.get("editor") in ("map", "vfx", "entity", "workbench") and snapshot.get("revision"):
            from .editors import _view

            base["preview"] = _view(snapshot)
        policy = agent.policy_store.load()
        ledger.policy = policy
        mem_explicitly_off = bool(ctx.get("memoryExplicitlyDisabled"))
        gap_view = None
        if not mem_explicitly_off:
            gap_view = await session_compaction.advance(
                agent, ctx, req, user_msg["id"], client, policy, acc, emit, status,
                input_allowance(policy, binding.model, binding.provider))
            finish_compaction = ctx.pop("_finishCompaction", None)
        memory = None if mem_explicitly_off else agent.db.get_session_memory(sid)
        raw_mem_summary = (memory.get("summary_md") or memory.get("summary") or "") if memory else ""
        if gap_view:
            raw_mem_summary = gap_view
        # P1-03 + E01/E02: Host-driven memory projection (explicitly off=zero DB read & zero backfill;
        # unconfigured legacy project keeps projectFragment=None without breaking session-local summary_md).
        mem_disabled = mem_explicitly_off
        try:
            from ...memory.store import build_auto_memory_projection

            window = (policy.resolve_model_window_tokens(binding.model, binding.provider)
                      if hasattr(policy, "resolve_model_window_tokens") else getattr(policy, "model_window_tokens", None))
            mem_proj = build_auto_memory_projection(
                {**ctx, "contextWindowTokens": window},
                session_summary=str(raw_mem_summary) if raw_mem_summary else None,
            )
            if isinstance(mem_proj, dict):
                if mem_explicitly_off:
                    mem_disabled = True
                    raw_mem_summary = ""
                    ctx.pop("memoryFragment", None)
                    base.pop("memory", None)
                    base.pop("memoryFragment", None)
                elif mem_proj.get("enabled") is False or mem_proj.get("mode") == "off":
                    ctx.pop("memoryFragment", None)
                    base.pop("memoryFragment", None)
                    if "sanitizedSummary" in mem_proj:
                        san = mem_proj.get("sanitizedSummary")
                        raw_mem_summary = "" if san is None else str(san)
                else:
                    if "sanitizedSummary" in mem_proj:
                        san = mem_proj.get("sanitizedSummary")
                        raw_mem_summary = "" if san is None else str(san)
                    if mem_proj.get("mode") == "auto" and isinstance(mem_proj.get("fragment"), dict):
                        ctx["memoryFragment"] = mem_proj["fragment"]
                    elif mem_proj.get("mode") == "on_demand":
                        ctx.pop("memoryFragment", None)
        except Exception:
            # Never forward a raw legacy summary when its projection failed.
            raw_mem_summary = ""
            ctx.pop("memoryFragment", None)
        if not mem_disabled and raw_mem_summary:
            base["memory"] = str(raw_mem_summary)[:1600]
        mem_fragment = ctx.get("memoryFragment")
        if (
            isinstance(mem_fragment, dict)
            and mem_fragment.get("state") not in (None, "", "off", "empty")
            and (mem_fragment.get("entries") or mem_fragment.get("refs"))
        ):
            base["memoryFragment"] = {
                k: mem_fragment[k]
                for k in ("state", "entries", "refs", "memoryEpoch", "dependencyVersions",
                          "omitted", "truncated", "encodedSize", "estimatedTokens")
                if k in mem_fragment
            }
        # P1-04: Read-only capability profile context (neutral when samples insufficient; never alters authz/registry).
        cap_bind_meta = {
            **ctx,
            "provider": binding.provider,
            "model": binding.model,
            "effort": binding.effort,
            "protocol": (
                getattr(client, "channel", {}).get("protocol", "")
                if isinstance(getattr(client, "channel", None), dict)
                else ""
            ),
        }
        try:
            from .capability_profile import build_turn_capability_context

            cap_ctx_info = build_turn_capability_context(cap_bind_meta, data_dir=ctx.get("dataDir"))
            if isinstance(cap_ctx_info, dict):
                if isinstance(cap_ctx_info.get("capabilityProfile"), dict):
                    ctx.setdefault("capabilityProfile", cap_ctx_info["capabilityProfile"])
                if cap_ctx_info.get("hasActionableAdvice") is True and isinstance(cap_ctx_info.get("capabilityAdvice"), dict):
                    ctx.setdefault("capabilityAdvice", cap_ctx_info["capabilityAdvice"])
        except Exception:
            pass
        raw_cap_advice = ctx.get("capabilityAdvice")
        cap_profile = ctx.get("capabilityProfile")
        if isinstance(raw_cap_advice, dict):
            # Support both compact_advice_slot output and plain advice dict.
            adv_src = raw_cap_advice.get("advice") if isinstance(raw_cap_advice.get("advice"), dict) else raw_cap_advice
            has_actionable = raw_cap_advice.get("hasActionableAdvice")
            if has_actionable is None:
                has_actionable = bool(adv_src.get("detail") and adv_src.get("detail") != "default")
            if has_actionable:
                safe_advice = {
                    k: v
                    for k, v in adv_src.items()
                    if k in ("detail", "suggestedChangeBytes", "confidence")
                }
                if safe_advice:
                    base["capabilityAdvice"] = safe_advice
        elif isinstance(cap_profile, dict) and isinstance(cap_profile.get("advice"), dict):
            adv_src = cap_profile["advice"]
            if adv_src.get("detail") and adv_src.get("detail") != "default":
                # Read-only presentation hint only; never touches permissions or tool registry.
                safe_advice = {
                    k: v
                    for k, v in adv_src.items()
                    if k in ("detail", "suggestedChangeBytes", "confidence")
                }
                if safe_advice:
                    base["capabilityAdvice"] = safe_advice
        rules, _ = agent.rules_store.build_prompt_block(
            user_text="",
            workflow_domain=str(snapshot.get("editor") or ""),
        )
        if rules:
            base["preferences"] = rules[:1500]
        turn_tel.mark_event("contextReady")
        invalid = 0
        vp_stream = getattr(agent, "viewport_stream", None)
        seen_hl_ver = vp_stream.get_highlight_version() if vp_stream is not None and hasattr(vp_stream, "get_highlight_version") else 0
        user_corrections: list[dict] = []
        pending_pick_waits = 0
        latest_batch_size = 0

        _drain_and_consume_steers, _maybe_emit_steer_applied = steering_handlers(
            agent, ctx, req, ledger, edits, emit
        )

        model_binding_obj = _binding_from_ctx(ctx, binding)
        provider_caps_dict = ctx.get("providerCapabilities") if isinstance(ctx.get("providerCapabilities"), dict) else {}
        model_sessions = getattr(agent, "model_sessions", None)
        cancel_event = req.get("cancel_event") or req.get("cancelEvent") or ctx.get("cancelEvent")
        if cancel_event is not None:
            ctx["_cancelEvent"] = cancel_event
        injected_adapter = req.get("provider_adapter") or req.get("providerAdapter") or ctx.get("providerAdapter")
        req_tool_mode = str(req.get("tool_mode") or req.get("toolMode") or model_binding_obj.tool_mode or "").strip().lower()
        use_native_loop = bool(
            injected_adapter is not None
            or (req_tool_mode == "native" and model_binding_obj.tool_mode == "native"
                and provider_caps_dict.get("nativeToolCalls"))
        )
        session_handle = None
        session_reused = False
        if use_native_loop:
            await planner_pool.invalidate(session_id=sid)
            active_adapter = injected_adapter
            if active_adapter is None:
                active_adapter = adapters_mod.create_provider_adapter(
                    model_binding_obj,
                    engine_cfg=client.engine,
                    channel_cfg=client.channel,
                    fallback_provider=client,
                )
            if model_sessions is not None:
                session_handle, session_reused = await model_sessions.acquire(
                    active_adapter,
                    model_binding_obj,
                    project_id=pid,
                    session_id=sid,
                    engine_kind=str(ctx.get("engineKind") or "roblox"),
                    scope_epoch=str(ctx.get("scopeEpoch") or ""),
                )
            else:
                session_handle = await active_adapter.open_session(model_binding_obj)
            turn_tel.record_model_binding(model_binding_obj, provider_caps_dict, session_reused=session_reused)
            native_out = await _run_native_adapter_loop(
                agent=agent,
                ctx=ctx,
                req=req,
                adapter=active_adapter,
                idle_sec=_MODEL_IDLE_SEC,
                model_binding=model_binding_obj,
                session_handle=session_handle,
                session_reused=session_reused,
                model_sessions=model_sessions,
                policy=policy,
                turn_tel=turn_tel,
                acc=acc,
                emit=emit,
                status=status,
                cancel_event=cancel_event,
                history=history,
                base=base,
                drain_steers=_drain_and_consume_steers,
                collect_studio=collect_studio,
                events=events,
                verified_writes=ledger.verified_writes,
                unresolved_failures=ledger.unresolved_failures,
                start=start,
            )
            exit_kind = native_out["exit_kind"]
            state = native_out["state"]
            reply = native_out["reply"]
            outcome = native_out["outcome"]
            error_reason = native_out["error_reason"]
            valid = native_out["valid"]
            model_total_sec = native_out["model_total_sec"]
            tool_total_sec = native_out["tool_total_sec"]
            budget_report = native_out.get("budget_report")
            pending_approval = native_out.get("approval_context")
            suggested = native_out.get("suggested_engine")
            if suggested in ("web", "roblox", "mini_wx", "mini_tt") and suggested != ctx.get("engineKind"):
                ctx["suggestedEngine"] = suggested
            if exit_kind == "awaiting_approval":
                ensure_task("awaiting_approval")
            if exit_kind in ("clarify", "propose") and isinstance(ctx.get("questionCard"), dict):
                q_text = str(ctx["questionCard"].get("question") or reply or "").strip()
                if ensure_task("waiting_user", open_question=q_text) and hasattr(
                    agent.journal, "record_task_progress"
                ):
                    active_task = agent.journal.record_task_progress(
                        task_id,
                        goals=ledger.turn_goals or None,
                        open_question=q_text,
                        status="waiting_user",
                        run_id=rid,
                    )
            loop_steps = range(0)
        else:
            if hasattr(client, "begin_turn"):
                client.begin_turn(pid, sid)
                if binding.provider == "cli_agy" and hasattr(client, "configure_pool"):
                    if (ctx.get("_compaction") or ctx.get("worker") or ctx.get("approvalId")
                            or ctx.get("approval") or ctx.get("approvals") or prior_run):
                        await planner_pool.invalidate(session_id=sid)
                    else:
                        boundary = digest([str(ctx.get(k)) for k in (
                            "scopeBootId", "scopeEpoch", "rootIdentity", "bindingRev", "userId",
                            "allowStudio", "studioId", "studioMode", "activeEditor", "permissionVersion",
                            "lockedFields", "lockedObjects", "lockedPartPaths", "editableFields",
                            "requireApprovalTools", "memoryMode", "memoryExplicitlyDisabled",
                        )] + [sorted(tools.registry(ctx))])
                        memory_stamp = digest(memory)
                        context_ok = ctx["context_ok"]

                        def lease_valid():
                            return (context_ok() and not (cancel_event is not None and cancel_event.is_set())
                                    and (mem_explicitly_off or digest(agent.db.get_session_memory(sid)) == memory_stamp))

                        client.configure_pool(
                            project_binding=scope["projectBinding"], mode=ctx["mode"],
                            read_only=intake.read_only(ctx), preview_only=bool(ctx.get("previewOnly")),
                            owner=str(ctx.get("scopeBootId") or ""), valid=lease_valid,
                            compaction_epoch=memory_stamp, undo_epoch=getattr(agent, "_planner_undo_epoch", 0),
                            boundary=boundary, history=_history_stamp(prior),
                        )
            if model_sessions is not None:
                session_handle, session_reused = await model_sessions.acquire(
                    _CompatSessionOpener(),
                    model_binding_obj,
                    project_id=pid,
                    session_id=sid,
                    engine_kind=str(ctx.get("engineKind") or "roblox"),
                    scope_epoch=str(ctx.get("scopeEpoch") or ""),
                )
                ctx["_modelSessionManager"] = model_sessions
                ctx["_modelSessionHandle"] = session_handle
                if session_handle.native_session_id:
                    ctx["_cliConversationId"] = session_handle.native_session_id
            turn_tel.record_model_binding(model_binding_obj, provider_caps_dict, session_reused=session_reused)
            await emit(
                pe_mod.make_session_started(
                    turn_id=rid,
                    session_id=sid,
                    provider_id=model_binding_obj.provider_id,
                    model_id=model_binding_obj.model_id,
                    protocol=model_binding_obj.protocol,
                    reused=session_reused,
                ).to_dict()
            )
            await emit(
                pe_mod.make_turn_started(
                    turn_id=rid,
                    session_id=sid,
                    effort=model_binding_obj.effort,
                    tool_mode=model_binding_obj.tool_mode,
                ).to_dict()
            )
            loop_steps = count(1)

            async def _cli_progress(event):
                # CLI output is an untrusted JSON decision, not a stream of chat
                # tokens. Only project explicit top-level, public model text.
                nonlocal receiving, request_stage, public_prefix, sent_note, draft, draft_at
                if cancel_event is not None and cancel_event.is_set():
                    return
                delta = event.get("delta")
                if event.get("type") == "token" and isinstance(delta, str) and len(public_prefix) < 16384:
                    public_prefix += delta[:16384 - len(public_prefix)]
                    note = commentary.read_prefix(public_prefix[:2048])
                    if (note and note != sent_note and not agent.steer_broker.has_pending(sid)
                            and ctx["context_ok"]()):
                        await commentary.publish(ctx, emit, turn_tel, step, note, len(events))
                        sent_note = note
                    if not sent_note and time.monotonic() - draft_at >= .045:
                        draft_at = time.monotonic()
                        text = commentary.read_answer_prefix(public_prefix)
                        if (text and text != draft and text.startswith(draft)
                                and not agent.steer_broker.has_pending(sid) and ctx["context_ok"]()):
                            draft = text
                            turn_tel.mark_event("firstModelText")
                            await emit({"type":"assistant_draft", "source":"model", "step":step, "text":text})
                            turn_tel.mark_first_user_visible("text")
                            turn_tel.mark_first_useful()
                if receiving:
                    return
                if event.get("type") == "status" and event.get("code") == "connected":
                    request_stage = "CLI 已连接，尚未收到模型正文"
                    await status(f"第 {step} 次决策 · {request_stage}")
                    return
                if not ((event.get("type") == "token" and event.get("delta"))
                        or (event.get("type") == "status" and event.get("code") == "receiving")):
                    return
                receiving = True
                request_stage = "正在接收并校验模型输出"
                await status(f"第 {step} 次决策 · {request_stage}")
                turn_tel.mark_event("firstTransportChunk")
                await emit(pe_mod.make_status(turn_id=rid, session_id=sid, status_code="receiving").to_dict())

            if model_binding_obj.protocol == "cli_session":
                ctx["_cliEmitBridge"] = _cli_progress

        draft = ""
        watch = ProgressWatch()
        previous_scope = None
        outcome_hint_sent = False
        window = turn_context.ResultWindow()
        studio_catalog_scope = None
        for step in loop_steps:
            if (results and results[-1].get("ok") is False and hasattr(client, "discard_planner")
                    and not _keep_read_planner(results[-1].get("tool"), results[-1])):
                await client.discard_planner()
            if draft:  # prior decision discarded (retry, selection change, steer)
                await emit({"type":"assistant_draft", "source":"model", "step":step, "text":""})
            draft = ""
            draft_at = 0.0
            receiving = False
            public_prefix = ""
            sent_note = ""
            request_stage = "等待模型输出"
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError
            await collect_studio()
            await _drain_and_consume_steers()
            if vp_stream is not None and hasattr(vp_stream, "get_highlight_snapshot"):
                cur_hl, cur_hl_ver, ev_obj = vp_stream.get_highlight_snapshot()
            else:
                cur_hl = vp_stream.get_local_highlight() if vp_stream is not None and hasattr(vp_stream, "get_local_highlight") else None
                cur_hl_ver = vp_stream.get_highlight_version() if vp_stream is not None and hasattr(vp_stream, "get_highlight_version") else 0
                ev_obj = vp_stream.get_last_highlight_event() if vp_stream is not None and hasattr(vp_stream, "get_last_highlight_event") else None
            if cur_hl_ver != seen_hl_ver:
                corr = {
                    "kind": "target_cleared" if cur_hl is None else "target_changed",
                    "highlightVersion": cur_hl_ver,
                    "previousVersion": seen_hl_ver,
                    "highlight": cur_hl,
                    "at": (ev_obj or {}).get("updatedAt") or (ev_obj or {}).get("at") or time.time(),
                }
                user_corrections.append(corr)
                ctx["pendingUserCorrection"] = corr
                obs_ledger.invalidate_on_target_switch(
                    new_target=str(cur_hl.get("id") or cur_hl.get("path") or "") if isinstance(cur_hl, dict) else None,
                    reason="target_switch",
                )
                seen_hl_ver = cur_hl_ver
                agent.journal.event(rid, "user_target_correction", corr)
                await emit({"type": "user_target_correction", "correction": corr})
            if cur_hl is not None:
                base["localHighlight"] = cur_hl
            else:
                base["localHighlight"] = None
            base["highlightVersion"] = cur_hl_ver
            if user_corrections:
                base["userCorrections"] = list(user_corrections)
                base["pendingUserCorrection"] = user_corrections[-1]
            if agent.steer_broker.has_pending(sid):
                await _drain_and_consume_steers()
            if not ctx["context_ok"]():
                raise ValueError("当前工程或会话已改变，已停止。")
            elapsed_now = time.monotonic() - start
            acc_snap = acc.finalize()
            tokens_now = int(acc_snap.get("totalTokens") or 0)
            max_steps_now = int(getattr(policy, "max_steps_per_turn", 0) or 0)
            max_tokens_now = int(getattr(policy, "max_tokens_per_turn", 0) or 0)
            budget_ok, _budget_msg = policy.check_turn_budget(step, tokens_now)
            progress_scope = (len(edits), cur_hl_ver)
            if previous_scope != progress_scope:
                watch.reset()
                previous_scope = progress_scope
            if watch.paused:
                exit_kind = "budget"
                error_reason = reply = _NO_PROGRESS
                budget_report = {"stopReason":"NO_PROGRESS","stepsUsed":step-1,"tokensUsed":tokens_now}
                break
            if not budget_ok:
                exit_kind = "budget"
                stop_reason = "token_budget" if max_tokens_now and tokens_now >= max_tokens_now else "step_budget"
                budget_report, reply = _build_budget_report(
                    stop_reason=stop_reason,
                    step=step - 1,
                    policy=policy,
                    tokens_used=tokens_now,
                    elapsed_sec=elapsed_now,
                    events=events,
                    unresolved_failures=ledger.unresolved_failures,
                    goals=ledger.turn_goals,
                    verified_writes=ledger.verified_writes,
                )
                error_reason = reply
                break
            if (step == 1 and ctx.get("_compaction")) or (events and events[-1].get("tool") in (
                    "progress.plan", "progress.update", "operation.undo")):
                await asyncio.to_thread(turn_context.refresh_progress, ctx, base)
            studio_catalog_scope = _sync_studio_catalog(window, ctx, studio_catalog_scope)
            registry = tools.registry(ctx)
            loaded = tools.project_discovery(agent, ctx, registry, base, events)
            ctx_budget_enabled = context_budget.is_context_budget_enabled()
            # Authorization is live on every step. Only verified descriptions are reusable.
            prompt_registry = registry
            if turn_context.enabled(ctx):
                core = turn_context.core_names(ctx)
                prompt_registry = {k: registry[k] for k in sorted(core & registry.keys())}
                base["toolDomains"] = turn_context.domain_index(registry, native=False)
            base["tools"] = (
                context_budget.render_public_catalog(prompt_registry)
                if ctx_budget_enabled
                else _safe_compact_prompt_tools(prompt_registry)
            )
            base["readOnly"] = intake.read_only(ctx)
            if "web.status" in registry and (preview_hint := web_mod.preview_context(pid)):
                base["webPreview"] = preview_hint
            else:
                base.pop("webPreview", None)
            if ledger.ledger_web and any(
                e.get("tool") in ("web.build", "web.verify", "web.export") and not e.get("stale")
                for e in ledger.goal_evidence
            ):
                await asyncio.to_thread(
                    _check_web_delivery,
                    ctx,
                    ledger.goal_evidence,
                    ledger.ledger_web,
                    ledger.disk_issues_by_key,
                    full_zip_verify=False,
                )
            obs_ledger.revalidate_against_root(ctx.get("root"))
            obs_view = obs_ledger.build_model_view()
            if obs_view is not None:
                base["observationSummary"] = obs_view
            else:
                base.pop("observationSummary", None)
            ledger_view = ledger._build_turn_ledger(step)
            if ledger_view:
                base["ledger"] = ledger_view
            else:
                base.pop("ledger", None)
            unresolved_summary = ledger._build_unresolved_summary(step, elapsed_now, acc_snap)
            if unresolved_summary:
                base["unresolvedSummary"] = unresolved_summary
            else:
                base.pop("unresolvedSummary", None)
            base["budget"] = {"step":step, "tokensUsed":tokens_now, "elapsedSec":round(elapsed_now,1)}
            if max_steps_now:
                base["budget"].update(maxSteps=max_steps_now,stepsRemaining=max(0,max_steps_now-step+1))
            if max_tokens_now:
                base["budget"].update(maxTokens=max_tokens_now,tokensRemaining=max(0,max_tokens_now-tokens_now))
            base["studio"] = ctx.get("studioFile") or ctx.get("studioError") or "不可用"
            if ctx.get("studioMode"):
                base["studioMode"] = ctx["studioMode"]
            elif ctx.get("playtestCrossTurn"):
                base["studioMode"] = "Play"
            elif ctx.get("studioEditBound"):
                base["studioMode"] = "Edit"
            if active_task:
                base["task"] = _task_prompt_view(active_task)
            step_start_hl_ver = cur_hl_ver
            ctx["expectedHighlightVersion"] = step_start_hl_ver
            if results and ctx.get("root"):
                results[:] = await asyncio.to_thread(revalidate_reads, ctx["root"], results)
            # Keep wire receipts separate from the ledger's freshly validated copies.
            # The budget pass below is the sole owner of pressure-driven folding.
            prompt_base = window.project(base, loaded, registry, incremental=binding.provider == "cli_agy")
            wire_rows = prompt_base.pop("results")
            compact_payload, prompt_breakdown = _compact_prompt_payload(prompt_base)
            compact_payload["results"] = wire_rows
            delivered_count = min(len(wire_rows), max(3, latest_batch_size))
            if ctx_budget_enabled:
                cb_res = _budget_step_payload(
                    base, compact_payload, policy, binding, latest_batch_size=latest_batch_size,
                )
                compact_payload = cb_res["payload"]
                cb_budget = cb_res["budget"]
                if cb_budget.get("compactionActions"):
                    window.archive(compact_payload.get("results", ()))
                seg_metrics = context_budget.measure_payload_segments(
                    SYSTEM,
                    compact_payload,
                )
                # Measure the exact extended wire order, including domain metadata.
                model_prompt_text = serialize_model_payload(compact_payload)
                if prev_model_prompt_text is not None:
                    prefix = os.path.commonprefix((prev_model_prompt_text, model_prompt_text))
                    seg_metrics.update(stablePrefixChars=len(prefix),
                                       stablePrefixUtf8Bytes=len(prefix.encode("utf-8")),
                                       stablePrefixRatio=round(len(prefix) / len(model_prompt_text), 4))
                prompt_breakdown = {
                    **prompt_breakdown,
                    "segments": seg_metrics.get("segments"),
                    "stablePrefixRatio": seg_metrics.get("stablePrefixRatio"),
                    "isEstimated": True,
                    "windowTokens": cb_budget.get("windowTokens"),
                    "allowanceTokens": cb_budget.get("allowanceTokens"),
                    "remainingTokens": cb_budget.get("remainingTokens"),
                    "windowSource": cb_budget.get("windowSource"),
                    "remainingSource": cb_budget.get("remainingSource"),
                    "compactionActions": cb_budget.get("compactionActions"),
                    "estimatedInputTokens": cb_budget.get("estimatedInputTokens"),
                    "budgetDeficit": cb_budget.get("budgetDeficit"),
                }
                turn_tel.record_payload_segments(seg_metrics)
                if cb_budget.get("budgetDeficit"):
                    budget_report = dict(cb_budget["budgetDeficit"], stopReason="CONTEXT_LIMIT")
                    exit_kind, state = "budget", "blocked"
                    error_reason = reply = budget_report["message"]
                    break
            if not ctx_budget_enabled:
                model_prompt_text = serialize_model_payload(compact_payload)
            prompt_breakdown.update(results=len(encode(compact_payload["results"])),
                                    payloadChars=len(model_prompt_text), totalChars=len(SYSTEM) + len(model_prompt_text))
            latest_batch_size = 0
            prompt_steps += 1
            prompt_chars = int(prompt_breakdown.get("totalChars") or 0)
            prompt_sum_chars += prompt_chars
            if prompt_chars > prompt_max_chars:
                prompt_max_chars = prompt_chars
            last_prompt_breakdown = prompt_breakdown
            await status(f"{binding.model} · 第 {step} 次决策 · 正在等待模型")
            model_tick = time.monotonic()
            attempts_before_step = len(acc.attempts)
            decision_after_reject = ledger.first_reject_at is not None
            ctx["_currentPromptBreakdown"] = prompt_breakdown
            ctx["_currentDecisionStep"] = step
            prev_model_prompt_text = model_prompt_text
            try:
                raw = await _decide_with_progress(
                    decide(client, model_prompt_text, acc, ctx, agent),
                    status, step, model_tick, len(ledger.verified_writes), lambda: request_stage,
                )
            finally:
                model_step_sec = time.monotonic() - model_tick
                model_total_sec += model_step_sec
                if decision_after_reject:
                    post_reject_decisions += 1
                    post_reject_model_wait_ms += model_step_sec * 1000.0
                    for new_att in acc.attempts[attempts_before_step:]:
                        att_u = new_att.get("usage") if isinstance(new_att, dict) else None
                        if isinstance(att_u, dict) and att_u.get("totalTokens") is not None:
                            post_reject_has_known_tokens = True
                            post_reject_known_tokens += int(att_u["totalTokens"])
            post_hl_ver = vp_stream.get_highlight_version() if vp_stream is not None and hasattr(vp_stream, "get_highlight_version") else 0
            if agent.steer_broker.has_pending(sid) or post_hl_ver != step_start_hl_ver:
                if hasattr(client, "discard_planner"):
                    await client.discard_planner()
                ctx.pop("_lastVisualAttemptImages", None)
                continue
            if ctx_budget_enabled:
                integrity = context_budget.validate_model_output_integrity(raw)
                int_code = str(integrity.get("errorCode") or "")
                if not integrity.get("ok") and int_code in (
                    "TRUNCATED_JSON",
                    "MISSING_CLOSING_BLOCK",
                    "JSON_SYNTAX_ERROR",
                    "EMPTY_OUTPUT",
                ):
                    ctx.pop("_lastVisualAttemptImages", None)
                    invalid += 1
                    cont = integrity.get("continuation") if isinstance(integrity.get("continuation"), dict) else None
                    hint = str(integrity.get("message") or "模型输出不完整，未执行任何操作。")
                    agent.journal.event(rid, "decision.invalid", {
                        "step": step,
                        "errorCode": int_code,
                        "syntaxReason": str(integrity.get("syntaxReason") or ""),
                        "hint": hint,
                        "responseChars": len(raw),
                        "truncated": bool(integrity.get("truncated")),
                        "validatedBatchCount": int((cont or {}).get("validatedCount") or 0),
                    })
                    is_large_json_attempt = len(raw) >= 1000 and int_code in (
                        "JSON_SYNTAX_ERROR",
                        "TRUNCATED_JSON",
                        "MISSING_CLOSING_BLOCK",
                    )
                    max_invalid = 3 if is_large_json_attempt else 2
                    if invalid >= max_invalid:
                        raise ValueError(f"模型未返回有效的工具请求或答复，已停止。{int_code} {hint}") from None
                    latest_batch_size = delivered_count + 1
                    retry_hint = hint
                    if len(raw) >= 4000:
                        retry_hint += (
                            f" 本次响应较长（约 {len(raw)} 字符），在单行 JSON 中写入大段代码容易触发引号或反斜杠转义错误。"
                            "请先拆分成较小的单文件骨架写入，再分步 project.patch / project.create 补全。"
                        )
                    results.append({
                        "ok": False,
                        "errorCode": int_code,
                        "summary": retry_hint + " 只回复一个含 kind 的完整 JSON 对象，不要附加前后解释文字。",
                    })
                    continue
            try:
                d = Decision.parse(raw)
            except (ValueError, TypeError) as exc:
                ctx.pop("_lastVisualAttemptImages", None)
                invalid += 1
                code, hint = _decision_issue(exc)
                agent.journal.event(rid, "decision.invalid", {
                    "step": step, "errorCode": code, "hint": hint, "responseChars": len(raw),
                })
                is_large_json_attempt = len(raw) >= 1000 and code == "DECISION_JSON"
                max_invalid = 3 if is_large_json_attempt else 2
                if invalid >= max_invalid:
                    raise ValueError(f"模型未返回有效的工具请求或答复，已停止。{code} {hint}") from None
                # No tool ran. Retry with the same latest observations plus the safe hint.
                latest_batch_size = delivered_count + 1
                if code == "DECISION_JSON" and len(raw) >= 4000:
                    hint += f" 本次响应较长（约 {len(raw)} 字符），请拆分成更小的独立文件写入以减少转义和重试成本。"
                results.append({"ok": False, "errorCode": code, "summary": hint + " 只回复一个含 kind 的 JSON 对象。"})
                continue
            invalid = 0
            if cancel_event is not None and cancel_event.is_set():
                raise asyncio.CancelledError
            valid += 1
            turn_tel.mark_event("decisionParsed")
            if studio_probe is not None and (
                turn_context.wait_for_studio(d.tool, d.args) or
                any(turn_context.wait_for_studio(c["tool"], c.get("args")) for c in d.calls or [])
            ):
                await collect_studio(wait=True)
                registry = tools.registry(ctx)
            submitted_visuals = ctx.pop("_lastVisualAttemptImages", None)
            if submitted_visuals:
                vs = _visual_state(ctx)
                vs["imageResponseReceived"] = True
                submitted_ids = {
                    str(img.get("evidenceId") or "").strip()
                    for img in (submitted_visuals if isinstance(submitted_visuals, list) else [])
                    if isinstance(img, dict) and img.get("evidenceId")
                }
                va = getattr(d, "visualAssessment", None)
                if isinstance(va, dict):
                    va_eid = str(va.get("evidenceId") or "").strip()
                    va_status = va.get("status")
                    va_vis = va.get("visibility")
                    if submitted_ids and va_eid not in submitted_ids:
                        vs["visualAssessment"] = None
                        vs["visualReviewed"] = False
                        vs["reviewStatus"] = "evidence_mismatch"
                    else:
                        vs["visualAssessment"] = dict(va)
                        if va_eid:
                            vs.setdefault("assessmentsByEvidenceId", {})[va_eid] = dict(va)
                        if va_status == "unseen" or va_vis == "none":
                            vs["visualReviewed"] = False
                            vs["reviewStatus"] = "unseen"
                        elif va_status == "reviewed" and va_vis in ("full", "partial"):
                            vs["visualReviewed"] = True
                            vs["reviewStatus"] = "reviewed"
                        else:
                            vs["visualReviewed"] = False
                            vs["reviewStatus"] = "unknown"
                else:
                    vs["visualAssessment"] = None
                    vs["visualReviewed"] = False
                    vs["reviewStatus"] = "unconfirmed"
            if d.goals:
                valid_incoming_goals: list[dict] = []
                invalid_goal_feedback: list[dict] = []
                for g_item in d.goals:
                    gv = validate_goal_binding(g_item)
                    if gv.get("valid"):
                        incoming = gv["normalized"]
                        prev = next((g for g in ledger.turn_goals if (g.get("goalId") or g.get("id")) == incoming["id"]), None)
                        if incoming["status"] in INACTIVE_GOAL_STATUSES or (prev and (
                            prev.get("status") in INACTIVE_GOAL_STATUSES or
                            any(prev.get(k) != incoming[k] for k in ("target", "effect"))
                        )):
                            gv = {"valid": False, "field": "id", "code": "goal_rebinding",
                                  "reason": "目标已经绑定或处于历史状态。", "hint": "请用 task.revise 的 updates 显式修订，并使用新标识。"}
                    if gv.get("valid") and isinstance(gv.get("normalized"), dict):
                        valid_incoming_goals.append(gv["normalized"])
                    else:
                        invalid_goal_feedback.append(
                            {
                                "code": gv.get("code"),
                                "field": gv.get("field"),
                                "reason": gv.get("reason"),
                                "hint": gv.get("hint"),
                                "goalId": str(g_item.get("goalId") or g_item.get("id") or "") if isinstance(g_item, dict) else "",
                            }
                        )
                if invalid_goal_feedback:
                    ledger.goal_validation_issues.extend(invalid_goal_feedback[-4:])
                    del ledger.goal_validation_issues[:-8]
                    results.append(
                        {
                            "ok": False,
                            "errorCode": "INVALID_GOAL_BINDING",
                            "summary": f"部分目标未通过可核验绑定校验，请根据 hints 修订：{invalid_goal_feedback[0].get('reason') or ''}",
                            "data": {"goalValidationIssues": invalid_goal_feedback},
                        }
                    )
                    # A malformed goal set cannot be silently dropped while its write or finish proceeds.
                    continue
                if valid_incoming_goals:
                    ledger.goal_validation_issues.clear()
                    old_goals = list(active_task.get("goals") or []) if isinstance(active_task, dict) else []
                    old_active_goals = [
                        g for g in old_goals
                        if isinstance(g, dict) and str(g.get("status") or "").strip().lower() not in INACTIVE_GOAL_STATUSES
                    ]
                    old_targets = {
                        normalize_target(g.get("target", ""))
                        for g in old_active_goals
                        if g.get("target")
                    }
                    new_targets = {
                        normalize_target(g.get("target", ""))
                        for g in valid_incoming_goals
                        if isinstance(g, dict) and g.get("target")
                    }
                    explicitly_same_task = bool(task_id and d.taskId and d.taskId == task_id)
                    disjoint_new_goals = bool(
                        active_task
                        and old_targets
                        and new_targets
                        and not (old_targets & new_targets)
                        and not explicitly_same_task
                    )
                    if disjoint_new_goals:
                        if hasattr(agent.journal, "pause_task"):
                            agent.journal.pause_task(task_id, session=sid, project=pid)
                        active_task = None
                        task_id = ""
                        ctx["taskId"] = ""
                        ledger.prior_verified = []
                        ledger.turn_goals = list(valid_incoming_goals)
                        if ensure_task("active") and hasattr(agent.journal, "record_task_progress"):
                            active_task = agent.journal.record_task_progress(task_id, goals=ledger.turn_goals, run_id=rid)
                    else:
                        ledger.turn_goals = _merge_goals(ledger.turn_goals, valid_incoming_goals)
                        if ensure_task("active") and hasattr(agent.journal, "record_task_progress"):
                            active_task = agent.journal.record_task_progress(task_id, goals=ledger.turn_goals, run_id=rid)
            agent.journal.event(
                rid,
                "decision",
                dict(step=step, kind=d.kind, tool=d.tool, argsDigest=digest(d.args), goalId=d.goalId, outcome=d.outcome),
            )
            if d.kind == "observe" and d.final:
                raise ValueError("读取不支持声明写入完成。")
            if d.kind in ("observe", "call"):
                await commentary.publish(ctx, emit, turn_tel, step, d.progress, len(events))
            if d.kind == "observe" and d.calls:
                batch_ok, bad_tools, batch_err = read_freshness.validate_observe_batch(
                    list(d.calls),
                    registry=registry,
                    reads_set=tools.BATCH_READS,
                )
                if not batch_ok:
                    err_msg = batch_err or f"观察批量请求仅允许只读工具，包含不可用或写操作工具：{', '.join(bad_tools)}"
                    results.append({"ok": False, "status": "rejected", "errorCode": "INVALID_OBSERVE_BATCH", "summary": err_msg})
                    continue
                batch_tick = time.monotonic()
                for idx, call_item in enumerate(d.calls):
                    b_tool = call_item["tool"]
                    b_label = tools.LABELS.get(b_tool, b_tool)
                    await emit({"type": "tool_start", "id": f"{rid}_{step}_{idx}", "tool": b_tool, "detail": b_label})

                from .readonly_worker import run_read_batch

                async def _run_read_item(i, read_ctx):
                    call_item = d.calls[i]
                    started = time.perf_counter()
                    cache_stats_local: dict[str, int] = {}

                    async def _exec_sub():
                        kind = "observe" if call_item["tool"] in tools.READS else "call"
                        sub_dec = Decision(kind=kind, tool=call_item["tool"], args=call_item["args"], message="")
                        return await transactions.execute(agent, read_ctx, sub_dec, registry, step)

                    res_item, cache_hit, dur_sec, inv_reason = await read_freshness.lookup_or_execute(
                        read_cache,
                        tool=call_item["tool"],
                        args=call_item["args"],
                        ctx=ctx,
                        reads_set=tools.READS,
                        read_only=bool(intake.read_only(ctx)),
                        execute_fn=_exec_sub,
                        stats=cache_stats_local,
                    )
                    turn_tel.record_cache_stats(
                        hits=cache_stats_local.get("cacheHit", 0),
                        misses=cache_stats_local.get("cacheMiss", 0),
                        revalidated=cache_stats_local.get("revalidated", 0),
                        invalidated=cache_stats_local.get("invalidated", 0),
                    )
                    turn_tel.record_tool(
                        tool=call_item["tool"],
                        effect="read",
                        started_at=started,
                        ended_at=time.perf_counter(),
                        ok=bool(res_item.get("ok")),
                        batch_id=str(step),
                        cache_hit=cache_hit,
                        invalidated_reason=inv_reason,
                    )
                    if res_item.get("ok"):
                        turn_tel.mark_first_useful()
                    return call_item, res_item, dur_sec

                def read_error(i, code, started):
                    ended = time.perf_counter()
                    turn_tel.record_tool(tool=d.calls[i]["tool"], effect="read", started_at=started,
                                         ended_at=ended, ok=False, batch_id=str(step))
                    return d.calls[i], dict(ok=False, verified=False, mutated=False, errorCode=code,
                                            summary="只读任务超时。" if code == "READ_TIMEOUT" else "只读任务未完成。"), ended - started

                batch_out = await run_read_batch(
                    agent, ctx, [(c["tool"], c["args"]) for c in d.calls], _run_read_item, read_error,
                )
                if ledger.first_reject_at is not None:
                    post_reject_tool_calls += len(batch_out)
                latest_batch_size = len(batch_out)
                tool_total_sec += time.monotonic() - batch_tick
                batch_any_new = False
                obs_batch_items: list[dict] = []
                for idx, (call_item, br, b_dur) in enumerate(batch_out):
                    b_tool = call_item["tool"]
                    b_args = call_item["args"]
                    b_summary = str(br.get("summary") or br.get("error") or "")[:460]
                    b_target = str(br.get("target") or infer_operation_target(b_tool, b_args, br))
                    b_qkey = infer_read_query_key(b_tool, b_args, ctx, br)
                    b_cid = uid("observe")
                    b_event = dict(
                        tool=b_tool,
                        detail=tools.LABELS.get(b_tool, b_tool),
                        ok=bool(br.get("ok")),
                        summary=b_summary,
                        duration_sec=b_dur,
                        verified=bool(br.get("verified")),
                        mutated=False,
                        callId=b_cid,
                        target=b_target,
                        effect="read",
                        **({"reusedObservation": True} if br.get("reusedObservation") else {}),
                    )
                    events.append(b_event)
                    agent.journal.event(rid, "tool", b_event)
                    await emit({"type": "tool_end", "id": f"{rid}_{step}_{idx}", **b_event})
                    if not br.get("ok"):
                        ledger._mark_first_reject(step)
                        ledger._record_blocked_action(b_tool, b_target, br, b_summary)
                    obs_batch_items.append({
                        "tool": b_tool,
                        "args": b_args,
                        "result": br,
                        "reused": bool(br.get("reusedObservation")),
                        "target": b_target,
                    })
                    if ledger._record_read_ledger(b_tool, b_args, br, bool(br.get("reusedObservation")), step_num=step, record_obs=False, target_override=b_target):
                        batch_any_new = True
                    b_matched_paths: set[str] = set()
                    if b_tool == "project.search" and isinstance(br.get("matches"), list):
                        b_matched_paths = {str(m.get("path") or "") for m in br["matches"] if isinstance(m, dict) and m.get("path")}
                    elif b_tool == "project.read_many" and isinstance(br.get("items"), list):
                        b_matched_paths = {str(it.get("path") or "") for it in br["items"] if isinstance(it, dict) and it.get("ok") and it.get("path")}
                    b_qtext = str(b_args.get("query") or "").strip() if b_tool == "project.search" else ""
                    if br.get("ok") is True and br.get("verified") is True:
                        b_data = br.get("data") if isinstance(br.get("data"), dict) else {}
                        b_aliases = sorted(_verified_write_targets(b_target, b_data))
                        if b_tool in ("sprite.qa", "sfx.qa") and isinstance(b_data.get("paths"), list):
                            b_aliases = sorted(
                                set(b_aliases)
                                | {normalize_target(p) for p in b_data["paths"] if isinstance(p, str) and p.strip()}
                            )
                        b_pid = str(b_data.get("projectId") or br.get("projectId") or pid).strip()
                        b_ver = str(
                            b_data.get("versionId")
                            or br.get("versionId")
                            or b_data.get("version")
                            or br.get("version")
                            or ""
                        ).strip()
                        b_eng_trig = b_data.get("engineTriggered") if isinstance(b_data.get("engineTriggered"), bool) else br.get("engineTriggered")
                        b_ev_effect = "check" if b_tool in ("sprite.qa", "sfx.qa") else "read"
                        ledger.goal_evidence.append(
                            {
                                "callId": b_cid,
                                "goalId": "",
                                "projectId": b_pid,
                                "tool": str(b_tool or ""),
                                "effect": b_ev_effect,
                                "target": b_target,
                                "targetAliases": b_aliases,
                                "mutated": False,
                                "verified": True,
                                "sourceRevision": str(br.get("sourceRevision") or b_data.get("sourceRevision") or ""),
                                "versionId": b_ver,
                                "previewFidelity": str(b_data.get("previewFidelity") or br.get("previewFidelity") or ""),
                                "engineTriggered": b_eng_trig if isinstance(b_eng_trig, bool) else None,
                                "stale": False,
                            }
                        )
                        ledger.unresolved_failures = _clear_resolved_read_failures(
                            ledger.unresolved_failures,
                            b_tool,
                            b_target,
                            query_key=b_qkey,
                            matched_paths=b_matched_paths,
                            query_text=b_qtext,
                        )
                        _mark_superseded_read_failures(
                            ledger.unresolved_failures,
                            tool_name=b_tool,
                            op_target=b_target,
                            is_write=False,
                            matched_paths=b_matched_paths,
                            query_text=b_qtext,
                            call_id=b_cid,
                        )
                    elif not br.get("ok"):
                        fail_entry = dict(
                            tool=b_tool,
                            target=b_target,
                            queryKey=b_qkey,
                            queryText=b_qtext,
                            errorCode=str(br.get("errorCode") or ""),
                            effect="read",
                            summary=b_summary,
                            reason=b_summary,
                            callId=b_event["callId"],
                            runId=rid,
                        )
                        ledger.unresolved_failures.append(fail_entry)
                    if br.get("ok") and b_tool == "evidence.compare":
                        cmp_data = br.get("data") if isinstance(br.get("data"), dict) else {}
                        ctx["lastVisualComparison"] = dict(cmp_data)
                    if br.get("ok") and b_tool in ("evidence.read", "scene.capture"):
                        vs = _visual_state(ctx)
                        if b_tool == "scene.capture":
                            vs["imageCaptured"] = True
                        vis_att = br.get("_visualAttachment")
                        if vis_att is None and b_tool == "scene.capture":
                            cap_data = br.get("data") if isinstance(br.get("data"), dict) else {}
                            cap_path = str(cap_data.get("path") or "")
                            if cap_path:
                                vis_att = {
                                    "evidenceId": cap_data.get("evidenceId"),
                                    "path": cap_path,
                                    "sha256": cap_data.get("sha256") or "",
                                    "bytes": int(cap_data.get("bytes") or 0),
                                    "mimeType": cap_data.get("mimeType") or "image/png",
                                }
                        if isinstance(vis_att, dict) and vis_att.get("path"):
                            vp = Path(str(vis_att["path"])).resolve()
                            ev_root = (Path(ctx["dataDir"]) / "evidence").resolve()
                            if vp.is_file() and vp.is_relative_to(ev_root) and vp.stat().st_size <= 10 * 1024 * 1024:
                                if _client_supports_images(client):
                                    vs["imagePrepared"] = True
                                    queue = ctx.setdefault("_pendingVisualAttachments", [])
                                    sha = vis_att.get("sha256") or ""
                                    if not sha or not any(q.get("sha256") == sha for q in queue):
                                        queue.append(dict(vis_att, path=str(vp)))
                                        if len(queue) > 4:
                                            queue.pop(0)
                                    if isinstance(br.get("data"), dict):
                                        br["data"]["visualAttachedForNextTurn"] = True
                    if not br.get("ok") and not _keep_read_planner(b_tool, br) and hasattr(client, "discard_planner"):
                        await client.discard_planner()
                    if b_tool == "tools.describe" and br.get("ok"):
                        tools.discovery_view(agent, ctx, registry, data=br.get("data"))
                    elif br.get("ok") and b_tool not in turn_context.core_names(ctx):
                        tools.discovery_view(agent, ctx, registry, used=b_tool)
                    results.append(dict(tool=b_tool, **_summarize_with_tel(br, turn_tel)))
                watch.record([_canonical_obs_fingerprint(x["tool"],x["args"],x["result"]) for x in obs_batch_items])
                obs_batch_outcome = obs_ledger.record_batch(
                    obs_batch_items,
                    step=step,
                    scope_key=f"{pid}:{sid}",
                    batch_id=str(step),
                )
                if batch_any_new and obs_batch_outcome.batchHasNewInfo:
                    ledger.no_new_info_streak = 0
                else:
                    ledger.no_new_info_streak += 1
                    if ledger.no_new_info_streak > ledger.max_no_new_info_streak:
                        ledger.max_no_new_info_streak = ledger.no_new_info_streak
                if ledger._has_fresh_verified_web_delivery():
                    ledger.post_verify_observe_streak += 1
                continue
            if not d.tool:
                if agent.steer_broker.has_pending(sid):
                    await _drain_and_consume_steers()
                    continue
                # A completed read is not a committed mutation. Let the model
                # correct a mistyped outcome once without replaying any calls.
                if (
                    d.kind == "finish" and d.outcome == "completed" and not outcome_hint_sent
                    and not (ledger.verified_writes or ledger.unresolved_failures or ledger.turn_goals or active_task)
                    and events and all(e.get("tool") in tools.READS and e.get("ok")
                                       and not e.get("mutated") for e in events)
                ):
                    outcome_hint_sent = True
                    hint = ("本轮只有成功的读取。只读查询、审阅或问答已完成时，"
                            "请以 finish 和 outcome=answer 返回答案，无需重复读取。"
                            "completed 仅表示本轮有已核验的写入。不得为改变状态而写入。")
                    agent.journal.event(rid, "decision.invalid", {
                        "step": step, "errorCode": "OUTCOME_REQUIRES_WRITE", "hint": hint,
                    })
                    latest_batch_size = delivered_count + 1
                    results.append({"ok": False, "errorCode": "OUTCOME_REQUIRES_WRITE", "summary": hint})
                    continue
                exit_kind = d.kind
                if d.suggestedEngine and d.suggestedEngine != (ctx.get("engineKind") or ctx.get("engine_kind") or "roblox"):
                    ctx["suggestedEngine"] = d.suggestedEngine
                outcome = d.outcome
                reply = d.message.strip()
                if reply:
                    if (receiving and d.kind == "finish" and ctx["context_ok"]()
                            and not (cancel_event is not None and cancel_event.is_set())):
                        await emit(pe_mod.make_text_delta(turn_id=rid, session_id=sid, text=reply).to_dict())
                        turn_tel.mark_event("firstModelText")
                    turn_tel.mark_first_user_visible("text")
                if d.kind in ("clarify", "propose"):
                    if isinstance(getattr(d, "questionCard", None), dict):
                        qcard = dict(d.questionCard)
                        if not qcard.get("id"):
                            qcard["id"] = f"qcard_{rid}_{step}"
                        ctx["questionCard"] = qcard
                        await emit({
                            "type": "question_card",
                            "sessionId": sid,
                            "runId": rid,
                            "questionCard": qcard,
                        })
                    if ensure_task("waiting_user", open_question=reply) and hasattr(
                        agent.journal, "record_task_progress"
                    ):
                        active_task = agent.journal.record_task_progress(
                            task_id,
                            goals=ledger.turn_goals or None,
                            open_question=reply,
                            status="waiting_user",
                            run_id=rid,
                        )
                break
            label = tools.LABELS.get(d.tool, d.tool)
            await emit({"type": "tool_start", "id": f"{rid}_{step}", "tool": d.tool, "detail": label})
            if d.tool == "task.complete":
                # Only the active task may use this turn's ephemeral read/verification evidence.
                ctx["_completionCheck"] = {
                    "taskId": task_id, "evidence": ledger.goal_evidence, "failures": ledger.unresolved_failures,
                }
            if d.tool in tools.READS:
                t_tool_start = time.perf_counter()
                cache_stats_local: dict[str, int] = {}

                async def _exec_single():
                    return await transactions.execute(agent, ctx, d, registry, step)

                r, cache_hit, step_tool_dur, inv_reason = await read_freshness.lookup_or_execute(
                    read_cache,
                    tool=str(d.tool),
                    args=d.args,
                    ctx=ctx,
                    reads_set=tools.READS,
                    read_only=bool(intake.read_only(ctx)),
                    execute_fn=_exec_single,
                    stats=cache_stats_local,
                )
                turn_tel.record_cache_stats(
                    hits=cache_stats_local.get("cacheHit", 0),
                    misses=cache_stats_local.get("cacheMiss", 0),
                    revalidated=cache_stats_local.get("revalidated", 0),
                    invalidated=cache_stats_local.get("invalidated", 0),
                )
                if not cache_hit:
                    tool_total_sec += step_tool_dur
                turn_tel.record_tool(
                    tool=str(d.tool),
                    effect=str(r.get("effect") or infer_operation_effect(d.tool, d.args)),
                    started_at=t_tool_start,
                    ended_at=time.perf_counter(),
                    ok=bool(r.get("ok")),
                    cache_hit=cache_hit,
                    call_id=str(ctx.get("callId") or ""),
                    invalidated_reason=inv_reason,
                )
                if r.get("ok"):
                    turn_tel.mark_first_useful()
            else:
                tick = time.monotonic()
                t_tool_start = time.perf_counter()
                r = await transactions.execute(agent, ctx, d, registry, step)
                t_tool_end = time.perf_counter()
                step_tool_dur = time.monotonic() - tick
                tool_total_sec += step_tool_dur
                turn_tel.record_tool(
                    tool=str(d.tool),
                    effect=str(r.get("effect") or infer_operation_effect(d.tool, d.args)),
                    started_at=t_tool_start,
                    ended_at=t_tool_end,
                    ok=bool(r.get("ok")),
                    cache_hit=False,
                    call_id=str(ctx.get("callId") or ""),
                )
                if r.get("ok"):
                    turn_tel.mark_first_useful()
                elif not r.get("ok"):
                    turn_tel.mark_first_user_visible("error")
            if ((not r.get("ok") and not _keep_read_planner(d.tool, r))
                    or r.get("requiresApproval") or r.get("status") == "awaiting_approval"
                    or d.tool in ("operation.undo", "operation.recover", "memory.remember")):
                if hasattr(client, "discard_planner"):
                    await client.discard_planner()
            if d.tool in ("operation.undo", "operation.recover"):
                agent._planner_undo_epoch = getattr(agent, "_planner_undo_epoch", 0) + 1
                await planner_pool.invalidate(project_id=pid)
            if d.tool == "tools.describe" and r.get("ok"):
                tools.discovery_view(agent, ctx, registry, data=r.get("data"))
            elif r.get("ok") and (r.get("mutated") or d.tool not in turn_context.core_names(ctx)):
                tools.discovery_view(agent, ctx, registry, used=d.tool)
            if ledger.first_reject_at is not None:
                post_reject_tool_calls += 1
            if r.get("mutated"):
                watch.reset()
            else:
                watch.record([_canonical_obs_fingerprint(d.tool, d.args, r)])
            summary = str(r.get("summary") or r.get("error") or "")[:460]
            op_target = str(r.get("target") or infer_operation_target(d.tool, d.args, r))
            op_effect = str(r.get("effect") or infer_operation_effect(d.tool, d.args))
            if r.get("ok") is True and r.get("verified") is True and r.get("mutated") is True:
                op_effect = delivery.confirmed_effect(d.tool, op_effect, r.get("data"))
            verified_at = datetime.now(timezone.utc).isoformat()
            stage_evidence = _stage_evidence(d.tool, r)
            is_steer_interrupt = bool(
                r.get("interruptedBySteer") is True
                or r.get("errorCode") == "USER_STEER_PENDING"
                or r.get("code") == "USER_STEER_PENDING"
            )
            if not r.get("ok") and not (is_steer_interrupt and r.get("steerDispatchState") == "pre_dispatch_aborted"):
                ledger._mark_first_reject(step)
                ledger._record_blocked_action(d.tool, op_target, r, summary)
            if op_effect != "read" or d.tool not in tools.READS or d.tool in ("playtest.control", "operation.undo"):
                read_cache.clear()
            event = dict(
                tool=d.tool,
                detail=label,
                ok=bool(r.get("ok")),
                summary=summary,
                duration_sec=round(step_tool_dur, 3),
                verified=bool(r.get("verified")),
                mutated=bool(r.get("mutated")),
                callId=ctx.get("callId"),
                target=op_target,
                effect=op_effect,
                **({"reusedObservation": True} if r.get("reusedObservation") else {}),
                **extract_diff_stats(d.tool, d.args, r),
            )
            events.append(event)
            agent.journal.event(rid, "tool", event)
            await emit({"type": "tool_end", "id": f"{rid}_{step}", **event})
            if is_steer_interrupt and (
                r.get("status") == "stale_target"
                or (r.get("canReinitFromStep0") is True and not r.get("mutated"))
            ):
                # Same-turn steer interruption before draft persistence: reset frame cursors and re-decide cleanly.
                await _drain_and_consume_steers(reset_frame=True, new_call_id=uid("call"))
                results.append(dict(tool=d.tool, **_summarize_with_tel(r, turn_tel)))
                continue
            if r.get("status") == "stale_target":
                if r.get("code") == "TARGET_PENDING":
                    pending_pick_waits += 1
                    if pending_pick_waits > 2:
                        exit_kind, state = "error", "blocked"
                        reply = "用户目标点选持续未完成，已暂停本次写入，请稍候完成后重试。"
                        error_reason = reply
                        break
                    settled = False
                    if vp_stream is not None and hasattr(vp_stream, "wait_for_pick_settlement"):
                        await status("正在等待用户目标点选完成")
                        settled = await vp_stream.wait_for_pick_settlement(timeout_sec=3.0)
                    if not settled:
                        exit_kind, state = "error", "blocked"
                        reply = "用户目标点选尚未完成，已暂停本次写入，请点选完成后再继续。"
                        error_reason = reply
                        break
                results.append(dict(tool=d.tool, **_summarize_with_tel(r, turn_tel)))
                continue
            if r.get("requiresApproval"):
                exit_kind = "awaiting_approval"
                pending_approval = r.get("approval")
                reply = summary
                if ensure_task("awaiting_approval") and hasattr(agent.journal, "record_task_progress"):
                    active_task = agent.journal.record_task_progress(
                        task_id,
                        goals=ledger.turn_goals or None,
                        status="awaiting_approval",
                        run_id=rid,
                    )
                break
            if r.get("status") in ("unknown", "partial", "rolled_back"):
                read_cache.clear()
                ledger._invalidate_ledger_on_write(d.tool, op_target, r, d.args)
            if r.get("status") == "unknown" or (r.get("status") == "partial" and d.tool not in tools.READS):
                exit_kind = "error" if r.get("status") == "unknown" else "partial"
                error_reason = summary
                reply = summary
                if r.get("status") == "partial" and ensure_task("partial") and hasattr(
                    agent.journal, "record_task_progress"
                ):
                    active_task = agent.journal.record_task_progress(
                        task_id,
                        goals=ledger.turn_goals or None,
                        failed_op=dict(
                            tool=d.tool,
                            target=op_target,
                            effect=op_effect,
                            reason=summary,
                            callId=ctx.get("callId"),
                            runId=rid,
                        ),
                        status="partial",
                        run_id=rid,
                    )
                break
            op_qkey = infer_read_query_key(d.tool, d.args, ctx, r) if op_effect == "read" else ""
            op_qtext = str(d.args.get("query") or "").strip() if d.tool == "project.search" else ""
            op_write_intent = infer_write_intent_digest(d.tool, d.args) if op_effect != "read" else ""
            if op_effect == "read":
                gained_new = ledger._record_read_ledger(
                    d.tool,
                    d.args,
                    r,
                    bool(r.get("reusedObservation")),
                    step_num=step,
                    record_obs=True,
                    target_override=op_target,
                )
                if gained_new:
                    ledger.no_new_info_streak = 0
                else:
                    ledger.no_new_info_streak += 1
                    if ledger.no_new_info_streak > ledger.max_no_new_info_streak:
                        ledger.max_no_new_info_streak = ledger.no_new_info_streak
                if ledger._has_fresh_verified_web_delivery():
                    ledger.post_verify_observe_streak += 1
            else:
                ledger.no_new_info_streak = 0
                ledger._invalidate_ledger_on_write(d.tool, op_target, r, d.args)
            if r.get("ok") is True and r.get("verified") is True:
                ev_data = r.get("data") if isinstance(r.get("data"), dict) else {}
                ev_receipt = r.get("receipt") if isinstance(r.get("receipt"), dict) else {}
                ev_aliases = sorted(_verified_write_targets(op_target, ev_data))
                if d.tool == "operation.undo" and isinstance(ev_data.get("undoneOperationIds"), list):
                    # Only IDs the journal actually rolled back, never the requested ID alone.
                    ev_aliases.extend(normalize_target(i) for i in ev_data["undoneOperationIds"] if isinstance(i, str))
                if d.tool in ("sprite.qa", "sfx.qa") and isinstance(ev_data.get("paths"), list):
                    ev_aliases.extend(normalize_target(p) for p in ev_data["paths"] if isinstance(p, str) and p.strip())
                if d.tool == "web.build":
                    ev_entry = normalize_target(str(ev_data.get("entry") or r.get("entry") or "index.html"))
                    if ev_entry:
                        ev_aliases.append(ev_entry)
                if d.tool == "web.verify":
                    v_lvl = str(
                        r.get("verifiedLevel")
                        or ev_receipt.get("verifiedLevel")
                        or ev_data.get("verifiedLevel")
                        or ""
                    ).strip()
                    if v_lvl == "interaction_verified":
                        ev_entry = normalize_target(str(ev_data.get("entry") or r.get("entry") or "index.html"))
                        if ev_entry:
                            ev_aliases.append(ev_entry)
                if d.tool == "web.initialize":
                    ev_aliases.extend(["web", "web.project"])
                    init_written = r.get("writtenFiles") or ev_data.get("writtenFiles") or []
                    if isinstance(init_written, list):
                        ev_aliases.extend(normalize_target(f) for f in init_written if isinstance(f, str) and f.strip())
                for extra_p in (r.get("path"), d.args.get("path")):
                    np = normalize_target(extra_p or "")
                    if np and np not in ev_aliases:
                        ev_aliases.append(np)
                ev_aliases = sorted(set(a for a in ev_aliases if a))
                export_zip = str(r.get("exportZipPath") or ev_data.get("exportZipPath") or "")
                export_stamp = str(r.get("zipSha256") or ev_data.get("zipSha256") or "")
                export_stat_sig = _export_stat_sig(export_zip) if (d.tool == "web.export" and export_zip) else None
                if d.tool == "web.export" and export_zip and not export_stamp:
                    export_stamp = await asyncio.to_thread(_export_stamp, export_zip)
                observed = r.get("observedTarget") or ev_data.get("observedTarget")
                ev_pid = str(ev_data.get("projectId") or r.get("projectId") or pid).strip()
                ev_ver = str(
                    ev_data.get("versionId")
                    or r.get("versionId")
                    or ev_data.get("version")
                    or r.get("version")
                    or ""
                ).strip()
                ev_eng_trig = ev_data.get("engineTriggered") if isinstance(ev_data.get("engineTriggered"), bool) else r.get("engineTriggered")
                ev_tool_l = str(d.tool or "").strip().lower()
                server_minted_id = ""
                if op_effect == "create" and r.get("mutated") is True and str(d.goalId or "").strip():
                    if ev_tool_l in ("mesh.generate", "model.create"):
                        cand_did = str(ev_data.get("draftId") or "").strip()
                        if cand_did and not str(d.args.get("draftId") or "").strip():
                            server_minted_id = cand_did
                    elif ev_tool_l == "effect.create":
                        cand_vid = str(ev_data.get("vfxId") or "").strip()
                        if cand_vid and not str(d.args.get("vfxId") or "").strip():
                            server_minted_id = cand_vid
                    elif ev_tool_l in ("sprite.render_spec", "sprite.process_sheet", "sprite.build_map_assets", "sfx.generate"):
                        cand_aid = str(ev_data.get("assetId") or "").strip()
                        if cand_aid and not str(d.args.get("assetId") or "").strip():
                            server_minted_id = cand_aid
                ev_record_effect = "check" if ev_tool_l in ("sprite.qa", "sfx.qa") else op_effect
                ledger.goal_evidence.append(
                    {
                        "callId": str(ctx.get("callId") or ""),
                        "goalId": str(d.goalId or "").strip(),
                        "projectId": ev_pid,
                        "tool": str(d.tool or ""),
                        "effect": ev_record_effect,
                        "target": op_target,
                        "targetAliases": ev_aliases,
                        "mutated": bool(r.get("mutated")),
                        "verified": True,
                        "serverMintedCreate": bool(server_minted_id),
                        "serverMintedId": server_minted_id,
                        "sourceRevision": str(
                            r.get("sourceRevision")
                            or ev_receipt.get("sourceRevision")
                            or ev_data.get("sourceRevision")
                            or ""
                        ),
                        "versionId": ev_ver,
                        "previewFidelity": str(ev_data.get("previewFidelity") or r.get("previewFidelity") or ""),
                        "engineTriggered": ev_eng_trig if isinstance(ev_eng_trig, bool) else None,
                        "artifactId": str(
                            r.get("artifactId")
                            or ev_receipt.get("artifactId")
                            or ev_data.get("artifactId")
                            or ""
                        ),
                        "artifactDigest": str(
                            r.get("artifactDigest")
                            or ev_receipt.get("artifactDigest")
                            or ev_data.get("artifactDigest")
                            or ""
                        ),
                        "exportZipPath": export_zip,
                        "exportStamp": export_stamp,
                        "exportStatSig": export_stat_sig,
                        "explicitArtifactRequested": bool(
                            d.tool == "web.export" and str(d.args.get("artifactId") or "").strip()
                        ),
                        "evidenceId": str(r.get("evidenceId") or ev_data.get("evidenceId") or ""),
                        "verifiedLevel": str(
                            r.get("verifiedLevel")
                            or ev_receipt.get("verifiedLevel")
                            or ev_data.get("verifiedLevel")
                            or ""
                        ),
                        "verifiedAt": verified_at,
                        **stage_evidence,
                        "observedTarget": observed.get("target") if isinstance(observed, dict) else None,
                        "expectKey": ledger._verify_expect_key(d.args) if d.tool == "web.verify" else "",
                        "stale": False,
                    }
                )
            if d.tool == "web.verify" and r.get("ok") is True and r.get("verified") is True:
                # Only clear earlier web.verify failures matching the same verification probe target/key.
                cur_ek = ledger._verify_expect_key(d.args)
                ledger.unresolved_failures = [
                    f for f in ledger.unresolved_failures
                    if f.get("tool") != "web.verify"
                    or (f.get("expectKey") and cur_ek and f.get("expectKey") != cur_ek)
                ]
            s_matched_paths: set[str] = set()
            if d.tool == "project.search" and isinstance(r.get("matches"), list):
                s_matched_paths = {str(m.get("path") or "") for m in r["matches"] if isinstance(m, dict) and m.get("path")}
            elif d.tool == "project.read_many" and isinstance(r.get("items"), list):
                s_matched_paths = {str(it.get("path") or "") for it in r["items"] if isinstance(it, dict) and it.get("ok") and it.get("path")}
            if r.get("ok") is True and r.get("verified") is True and op_effect == "read":
                ledger.unresolved_failures = _clear_resolved_read_failures(
                    ledger.unresolved_failures,
                    d.tool,
                    op_target,
                    query_key=op_qkey,
                    matched_paths=s_matched_paths,
                    query_text=op_qtext,
                )
                _mark_superseded_read_failures(
                    ledger.unresolved_failures,
                    tool_name=d.tool,
                    op_target=op_target,
                    is_write=False,
                    matched_paths=s_matched_paths,
                    query_text=op_qtext,
                    call_id=str(ctx.get("callId") or ""),
                )
            if d.tool == "operation.undo":
                undo_data = r.get("data") if isinstance(r.get("data"), dict) else {}
                undone_ids = {
                    str(x)
                    for x in (undo_data.get("undoneOperationIds") or undo_data.get("undone") or ())
                    if x
                }
                if undone_ids:
                    ledger.verified_writes = [
                        w
                        for w in ledger.verified_writes
                        if str(w.get("callId") or w.get("id") or "") not in undone_ids
                    ]
                    ledger.prior_verified = [
                        w
                        for w in ledger.prior_verified
                        if str(w.get("callId") or w.get("id") or "") not in undone_ids
                    ]
                    undone_effect_targets: set[tuple[str, str]] = set()
                    for ge in ledger.goal_evidence:
                        if str(ge.get("callId") or "") in undone_ids:
                            ge["stale"] = True
                            if str(ge.get("tool") or "").startswith("effect."):
                                ge_pid = str(ge.get("projectId") or "").strip()
                                for t in (ge.get("target"), *(ge.get("targetAliases") or ())):
                                    nt = normalize_target(t or "")
                                    if nt:
                                        undone_effect_targets.add((ge_pid, nt))
                    if undone_effect_targets:
                        for ge in ledger.goal_evidence:
                            if str(ge.get("tool") or "") in ("effect.preview", "effect.inspect"):
                                ge_pid = str(ge.get("projectId") or "").strip()
                                ge_ts = {normalize_target(ge.get("target") or "")} | {
                                    normalize_target(a) for a in (ge.get("targetAliases") or ()) if a
                                }
                                if any((ge_pid, t) in undone_effect_targets for t in ge_ts if t):
                                    ge["stale"] = True
                    if task_id and hasattr(agent.journal, "get_task"):
                        refreshed_task = agent.journal.get_task(task_id, session=sid, project=pid)
                        if isinstance(refreshed_task, dict):
                            active_task = refreshed_task
                            base["task"] = _task_prompt_view(active_task)
            if r.get("mutated") and r.get("verified"):
                if not d.tool.startswith("web.") or d.tool == "web.initialize":
                    turn_tel.mark_milestone("write")
                if d.tool in ("project.create", "project.patch", "project.replace_file", "project.commit_stage", "operation.recover", "script.sync", "scene.patch"):
                    turn_tel.mark_first_user_visible("diff")
                data = r.get("data") or {}
                if d.tool == "operation.recover":
                    comp_id = r.get("compensatesOperationId") or data.get("compensatesOperationId")
                    plan_id = r.get("recoveryPlanId") or data.get("recoveryPlanId")
                    ledger.confirmed_recovery_facts.append(
                        {
                            "kind": "partial_recovery_applied",
                            "target": op_target,
                            "compensatesOperationId": comp_id,
                            "recoveryPlanId": plan_id,
                            "version": r.get("version"),
                        }
                    )
                ctx.setdefault("refs", {}).update(
                    {k: v for k, v in data.items() if k in ("modelId", "draftId", "versionId", "revision")}
                )
                host_summary = delivery.confirmed(d.tool, summary, data, d.args)
                ctx.setdefault("hostReceipts", []).append(
                    dict(tool=d.tool, callId=ctx.get("callId"), target=op_target, effect=op_effect, summary=host_summary)
                )
                target_aliases = sorted(_verified_write_targets(op_target, data))
                wb_raw = r.get("writtenBytes")
                if not isinstance(wb_raw, int) or isinstance(wb_raw, bool):
                    wb_raw = data.get("writtenBytes") if isinstance(data, dict) else None
                written_bytes_val = wb_raw if (isinstance(wb_raw, int) and not isinstance(wb_raw, bool) and wb_raw > 0) else None
                op_entry = dict(
                    id=ctx.get("callId"),
                    callId=ctx.get("callId"),
                    projectId=str(data.get("projectId") or r.get("projectId") or pid).strip(),
                    tool=d.tool,
                    target=op_target,
                    targetAliases=target_aliases,
                    effect=op_effect,
                    goalId=d.goalId or "",
                    undoToken=rid if d.tool == "operation.recover" and r.get("undoable") else r.get("undoToken"),
                    version=r.get("version"),
                    versionId=str(data.get("versionId") or r.get("versionId") or data.get("version") or r.get("version") or "").strip(),
                    writtenBytes=written_bytes_val,
                    runId=rid,
                )
                op_entry.update(stage_evidence, verifiedAt=verified_at)
                ledger.verified_writes.append(op_entry)
                _mark_superseded_read_failures(
                    ledger.unresolved_failures,
                    tool_name=d.tool,
                    op_target=op_target,
                    verified_targets=set(target_aliases).union(stage_evidence.get("committedPaths", [])),
                    is_write=True,
                    call_id=str(ctx.get("callId") or ""),
                )
                ledger.unresolved_failures, newly_recovered = _reconcile_recovered_write_failures(
                    ledger.unresolved_failures,
                    tool_name=d.tool,
                    op_target=op_target,
                    data=data,
                    write_intent_digest=op_write_intent,
                    project_id=pid,
                    studio_id=str(ctx.get("studioId") or ""),
                    call_id=str(ctx.get("callId") or ""),
                    write_ok=bool(r.get("ok")),
                    write_mutated=bool(r.get("mutated")),
                    write_verified=bool(r.get("verified")),
                    session_id=sid,
                    run_id=rid,
                    args=d.args,
                    observations=results,
                    base_version=r.get("baseVersion"),
                )
                if newly_recovered:
                    recovered_failures.extend(newly_recovered)
                cross_turn_recovered: list[dict] = []
                if isinstance(active_task, dict):
                    prior_failed = [
                        f
                        for f in (active_task.get("failedOps") or [])
                        if isinstance(f, dict) and f.get("runId") and f.get("runId") != rid
                    ]
                    if prior_failed:
                        _, cross_turn_recovered = _reconcile_recovered_write_failures(
                            prior_failed,
                            tool_name=d.tool,
                            op_target=op_target,
                            data=data,
                            write_intent_digest=op_write_intent,
                            project_id=pid,
                            studio_id=str(ctx.get("studioId") or ""),
                            call_id=str(ctx.get("callId") or ""),
                            write_ok=bool(r.get("ok")),
                            write_mutated=bool(r.get("mutated")),
                            write_verified=bool(r.get("verified")),
                            require_non_empty_studio_id=True,
                            session_id=sid,
                            args=d.args,
                        )
                if cross_turn_recovered:
                    recovered_failures.extend([{**f, "crossTurn": True} for f in cross_turn_recovered])
                    agent.journal.event(
                        rid,
                        "task.cross_turn_failure_recovered",
                        {
                            "taskId": task_id,
                            "verifiedCallId": ctx.get("callId"),
                            "recovered": [
                                {
                                    "runId": f.get("runId"),
                                    "callId": f.get("callId"),
                                    "target": f.get("target"),
                                    "writeIntentDigest": f.get("writeIntentDigest"),
                                }
                                for f in cross_turn_recovered
                            ],
                        },
                    )
                if ensure_task("active") and hasattr(agent.journal, "record_task_progress"):
                    active_task = agent.journal.record_task_progress(
                        task_id,
                        goals=ledger.turn_goals or None,
                        verified_op={
                            **op_entry,
                            "projectId": pid,
                            "studioId": str(ctx.get("studioId") or ""),
                            "writeIntentDigest": op_write_intent,
                            **({"casRetryDigest": _cas_retry_digest(d.tool, d.args)}
                               if d.tool == "godot.patch_scene" and newly_recovered else {}),
                            **({"localSaved": True} if data.get("localSaved") is True else {}),
                            **(
                                {"compensatesOperationId": r.get("compensatesOperationId") or data.get("compensatesOperationId")}
                                if d.tool == "operation.recover" and (r.get("compensatesOperationId") or data.get("compensatesOperationId"))
                                else {}
                            ),
                            **(
                                {"undoneOperationIds": list(data.get("undoneOperationIds") or ())}
                                if d.tool == "operation.undo" and isinstance(data.get("undoneOperationIds"), list)
                                else {}
                            ),
                            "recoveredCallIds": [
                                f["callId"] for f in newly_recovered
                                if f.get("runId") == rid and f.get("callId")
                            ],
                            **(
                                {
                                    "recoveredRefs": [
                                        {"runId": f["runId"], "callId": f["callId"]}
                                        for f in cross_turn_recovered
                                        if f.get("runId") and f.get("callId")
                                    ]
                                }
                                if cross_turn_recovered
                                else {}
                            ),
                        },
                        run_id=rid,
                    )
                active_pending = ctx.get("activePendingPlan")
                if (
                    active_pending
                    and not plan_consumed
                    and hasattr(agent.journal, "consume_pending_plan")
                ):
                    agent.journal.consume_pending_plan(active_pending["id"], rid)
                    plan_consumed = True
                if r.get("mutated") and r.get("verified"):
                    await _maybe_emit_steer_applied(d.tool, r)
                if asyncio.current_task().cancelling():
                    # A shielded writer can settle after Stop. Keep its receipt but
                    # don't finalize the model's optimistic message or ask again.
                    raise asyncio.CancelledError
                if d.final and r.get("ok") and not agent.steer_broker.has_pending(sid):
                    exit_kind = "final"
                    reply = d.message.strip()
                    if reply:
                        turn_tel.mark_first_user_visible("text")
                    break
            elif not r.get("ok"):
                r_fail_data = r.get("data") if isinstance(r.get("data"), dict) else {}
                fail_cand_id = str(
                    r_fail_data.get("candidateId")
                    or r.get("candidateId")
                    or r_fail_data.get("recoveredFromCandidateId")
                    or (d.args.get("candidateId") if isinstance(d.args, dict) else "")
                    or ""
                ).strip()
                fail_title = (
                    str(d.args.get("title") or d.args.get("name") or "").strip()[:80]
                    if isinstance(d.args, dict)
                    else ""
                )
                failure_diag = r.get("conflictDiagnostics") or r_fail_data.get("conflictDiagnostics")
                fail_entry = dict(
                    exploratory=(d.tool == "operation.recover" and op_effect == "read"
                                 and r.get("mutated") is False and r.get("code") == "non_single_text_patch"),
                    conflictOperationId=failure_diag.get("operationId") if isinstance(failure_diag, dict) else None,
                    tool=d.tool,
                    target=op_target,
                    assetTitle=fail_title,
                    queryKey=op_qkey,
                    queryText=op_qtext,
                    writeIntentDigest=op_write_intent,
                    casRetryDigest=_cas_retry_digest(d.tool, d.args),
                    observationOffset=len(results),
                    expectKey=ledger._verify_expect_key(d.args) if d.tool == "web.verify" else "",
                    errorCode=str(r.get("errorCode") or r.get("code") or ""),
                    effect=op_effect,
                    status=str(r.get("status") or "rejected"),
                    mutated=bool(r.get("mutated", False)),
                    projectId=pid,
                    sessionId=sid,
                    candidateId=fail_cand_id,
                    studioId=str(ctx.get("studioId") or ""),
                    summary=summary,
                    reason=summary,
                    callId=ctx.get("callId"),
                    runId=rid,
                    **{
                        fk: (r[fk] if fk in r else r_fail_data[fk])
                        for fk in (
                            "staleBatchQuery",
                            "staleReason",
                            "expectedBatchAfterVersion",
                            "currentVersion",
                            "applicableScope",
                            "needsReverify",
                        )
                        if fk in r or fk in r_fail_data
                    },
                )
                if not any(
                    f.get("tool") == fail_entry["tool"]
                    and str(f.get("queryKey") or "") == fail_entry["queryKey"]
                    and str(f.get("writeIntentDigest") or "") == fail_entry["writeIntentDigest"]
                    and normalize_target(f.get("target", ""))
                    == normalize_target(fail_entry["target"])
                    and f.get("summary") == fail_entry["summary"]
                    for f in ledger.unresolved_failures
                ):
                    ledger.unresolved_failures.append(fail_entry)
                if op_effect != "read" and ensure_task("partial" if ledger.verified_writes else "active") and hasattr(
                    agent.journal, "record_task_progress"
                ):
                    active_task = agent.journal.record_task_progress(
                        task_id,
                        goals=ledger.turn_goals or None,
                        failed_op=fail_entry,
                        run_id=rid,
                    )
            if d.tool.startswith("task.") and r.get("ok"):
                task_data = (r.get("data") or {}).get("task")
                if d.tool in ("task.create", "task.resume"):
                    candidate_task = ctx.get("activeTask") if isinstance(ctx.get("activeTask"), dict) else None
                    if (
                        not tasks_mod.is_same_session_task(candidate_task, pid, sid)
                        and isinstance(task_data, dict)
                        and task_data.get("id")
                        and hasattr(agent.journal, "get_task")
                    ):
                        candidate_task = agent.journal.get_task(task_data["id"], session=sid, project=pid)
                    rebuilt = tasks_mod.build_session_task_context(
                        agent,
                        pid,
                        sid,
                        active_task=candidate_task,
                        include_project_continuity=False,
                    )
                    active_task = rebuilt["activeTask"]
                    task_id = str(rebuilt["taskId"] or "")
                    ctx["taskId"] = task_id
                    ledger.prior_verified = list(rebuilt["priorVerified"])
                    ledger.turn_goals = list(rebuilt["turnGoals"])
                elif d.tool == "task.revise" and isinstance(task_data, dict):
                    ledger.goal_validation_issues.clear()
                    candidate_task = ctx.get("activeTask") if isinstance(ctx.get("activeTask"), dict) else None
                    if (
                        not tasks_mod.is_same_session_task(candidate_task, pid, sid)
                        and task_data.get("id")
                        and hasattr(agent.journal, "get_task")
                    ):
                        candidate_task = agent.journal.get_task(task_data["id"], session=sid, project=pid)
                    rebuilt = tasks_mod.build_session_task_context(
                        agent,
                        pid,
                        sid,
                        active_task=candidate_task,
                        include_project_continuity=False,
                    )
                    if rebuilt["activeTask"] is not None:
                        active_task = rebuilt["activeTask"]
                        task_id = str(rebuilt["taskId"] or "")
                        ctx["taskId"] = task_id
                        ledger.turn_goals = list(rebuilt["turnGoals"])
                        ledger.prior_verified = list(rebuilt["priorVerified"])
                elif (d.tool in ("task.pause", "task.cancel", "task.complete")
                      and isinstance(task_data, dict) and task_data.get("id") == task_id):
                    active_task = None
                    task_id = ""
                    ctx["taskId"] = ""
                    # Closing a task must not discard its goal coverage from the final receipt.
                    if d.tool != "task.complete":
                        ledger.prior_verified = []
                        ledger.turn_goals = []
                if active_task:
                    base["task"] = _task_prompt_view(active_task)
                else:
                    base.pop("task", None)
            if d.tool.startswith(("stage.", "model.")) and r.get("ok"):
                base.pop("preview", None)
            if r.get("ok") and d.tool == "evidence.compare":
                cmp_data = r.get("data") if isinstance(r.get("data"), dict) else {}
                ctx["lastVisualComparison"] = dict(cmp_data)
            if r.get("ok") and d.tool in ("evidence.read", "scene.capture"):
                vs = _visual_state(ctx)
                if d.tool == "scene.capture":
                    vs["imageCaptured"] = True
                vis_att = r.get("_visualAttachment")
                if vis_att is None and d.tool == "scene.capture":
                    cap_data = r.get("data") if isinstance(r.get("data"), dict) else {}
                    cap_path = str(cap_data.get("path") or "")
                    if cap_path:
                        vis_att = {
                            "evidenceId": cap_data.get("evidenceId"),
                            "path": cap_path,
                            "sha256": cap_data.get("sha256") or "",
                            "bytes": int(cap_data.get("bytes") or 0),
                            "mimeType": cap_data.get("mimeType") or "image/png",
                        }
                if isinstance(vis_att, dict) and vis_att.get("path"):
                    vp = Path(str(vis_att["path"])).resolve()
                    ev_root = (Path(ctx["dataDir"]) / "evidence").resolve()
                    if vp.is_file() and vp.is_relative_to(ev_root) and vp.stat().st_size <= 10 * 1024 * 1024:
                        if _client_supports_images(client):
                            vs["imagePrepared"] = True
                            queue = ctx.setdefault("_pendingVisualAttachments", [])
                            sha = vis_att.get("sha256") or ""
                            if not sha or not any(q.get("sha256") == sha for q in queue):
                                queue.append(dict(vis_att, path=str(vp)))
                                if len(queue) > 4:
                                    queue.pop(0)
                            if isinstance(r.get("data"), dict):
                                r["data"]["visualAttachedForNextTurn"] = True
                        else:
                            ctx["visualInputUnsupported"] = True
                            ctx["visualUnsupportedCode"] = "VISION_UNAVAILABLE"
                            if isinstance(r.get("data"), dict):
                                r["data"]["visualAttachedForNextTurn"] = False
                                r["data"]["visualStatus"] = "VISION_UNAVAILABLE"
                                r["data"]["visualChannelLimitation"] = "当前模型通道不支持图像输入（VISION_UNAVAILABLE），仅返回元数据摘要，未向模型发送像素图像。"
            results.append(dict(tool=d.tool, **_summarize_with_tel(r, turn_tel)))
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
            if event["ok"]:
                failure_streak_sigs.clear()
                if r.get("mutated") and r.get("verified"):
                    seen_write_fail_sigs.clear()
            else:
                fail_sig = _failure_progress_signature(d.tool, d.args, r, summary)
                fail_code = str(r.get("errorCode") or r.get("code") or "").strip().upper()
                is_write_call = op_effect != "read"
                is_fatal_fail = (
                    r.get("status") == "unknown"
                    or fail_code in _FATAL_CONVERGENCE_CODES
                )
                is_repeat_or_osc = (
                    fail_sig in failure_streak_sigs
                    or (is_write_call and fail_sig in seen_write_fail_sigs)
                )
                failure_streak_sigs.append(fail_sig)
                if is_write_call:
                    seen_write_fail_sigs.add(fail_sig)
                if is_fatal_fail or is_repeat_or_osc:
                    exit_kind = "error"
                    error_reason = summary
                    reply = summary
                    break
    except (asyncio.CancelledError, Exception) as exc:
        if hasattr(client, "discard_planner"):
            await client.discard_planner()
        exit_kind, state, reply, error_reason = await handle_interruption(exc, ledger, emit, status)
    finally:
        if finish_compaction:
            try:
                await finish_compaction()
            except Exception as exc:
                ctx["_compaction"].update(fallback=type(exc).__name__)
        if exit_kind not in ("finish", "final", "clarify", "propose") and hasattr(client, "discard_planner"):
            await client.discard_planner()
        if studio_probe is not None:
            studio_probe.cancel()
            await asyncio.gather(studio_probe, return_exceptions=True)
        agent.running.pop(sid, None)
        vp_cleanup = getattr(agent, "viewport_stream", None)
        if vp_cleanup is not None and hasattr(vp_cleanup, "release_pinned_frames"):
            vp_cleanup.release_pinned_frames(owner=rid)
        if exit_kind in ("cancelled", "timeout", "error", "budget", "partial"):
            try:
                await playtest.cleanup_agent_playtest(agent, rid)
            except Exception:
                pass
    model_total_sec = ctx.pop("_nativeModelSec", model_total_sec)
    compact_stats = ctx.get("_compaction", {})
    model_total_sec += compact_stats.get("foregroundMs", compact_stats.get("modelMs", 0)) / 1000
    tool_total_sec = ctx.pop("_nativeToolSec", tool_total_sec)
    timing = ctx.get("timing") or {}
    first_preview_ack_sec = (
        round(timing["firstPreviewAckMonotonic"] - start, 3)
        if timing.get("firstPreviewAckMonotonic") is not None
        else None
    )
    first_visible_sec = (
        round(timing["firstVisibleMonotonic"] - start, 3)
        if timing.get("firstVisibleMonotonic") is not None
        else None
    )
    saved_at_sec = (
        round(timing["savedAtMonotonic"] - start, 3)
        if timing.get("savedAtMonotonic") is not None
        else None
    )
    delivered_at_sec = round(time.monotonic() - start, 3)
    milestones = {
        "requestId": ctx["requestId"],
        "runId": rid,
        "callId": timing.get("firstPreviewAckCallId") or ctx.get("callId"),
        "seq": timing.get("firstPreviewAckSeq"),
        "acceptedAtMs": accepted_at_ms,
        "firstPreviewAckSec": first_preview_ack_sec,
        "firstVisibleSec": first_visible_sec,
        "savedAtSec": saved_at_sec,
        "deliveredAtSec": delivered_at_sec,
    }
    total_turn_sec = round(time.monotonic() - start, 3)
    host_overhead_sec = round(max(0.0, total_turn_sec - model_total_sec - tool_total_sec), 3)
    timing_breakdown = {
        "totalSec": total_turn_sec,
        "modelTotalSec": round(model_total_sec, 3),
        "toolTotalSec": round(tool_total_sec, 3),
        "hostOverheadSec": host_overhead_sec,
    }
    native_prompt_steps = int(ctx.pop("_nativePromptSteps", 0) or 0)
    native_prompt_sum_chars = int(ctx.pop("_nativePromptSumChars", 0) or 0)
    native_prompt_max_chars = int(ctx.pop("_nativePromptMaxChars", 0) or 0)
    native_last_wire = ctx.pop("_nativeLastWireBudget", None)
    if prompt_steps == 0 and native_prompt_steps > 0:
        prompt_steps = native_prompt_steps
        prompt_sum_chars = native_prompt_sum_chars
        prompt_max_chars = native_prompt_max_chars
        if isinstance(native_last_wire, dict) and native_last_wire:
            last_prompt_breakdown = dict(native_last_wire)
    native_first_write = ctx.pop("_nativeFirstWriteSec", None)
    native_first_build = ctx.pop("_nativeFirstBuildSec", None)
    native_first_verify = ctx.pop("_nativeFirstVerifySec", None)
    if ledger.first_write_sec is None and native_first_write is not None:
        ledger.first_write_sec = native_first_write
    if ledger.first_build_sec is None and native_first_build is not None:
        ledger.first_build_sec = native_first_build
    if ledger.first_interaction_verified_sec is None and native_first_verify is not None:
        ledger.first_interaction_verified_sec = native_first_verify
    prompt_profile = {
        "steps": prompt_steps,
        "avgPromptChars": round(prompt_sum_chars / prompt_steps) if prompt_steps else 0,
        "maxPromptChars": prompt_max_chars,
        "lastBreakdown": last_prompt_breakdown,
        "outboundPrefixMatchRatios": ctx.get("_outboundRatios", []),
    }
    post_reject_wait_out = round(post_reject_model_wait_ms, 2) if ledger.first_reject_at is not None else None
    post_reject_tokens_out = post_reject_known_tokens if post_reject_has_known_tokens else None
    ctx["_observedProjectRows"] = [r for r in results if str(r.get("tool", "")).startswith("project.read") or r.get("tool") == "project.search"]
    obs_metrics = obs_ledger.metrics()
    turn_tel.record_observation_metrics(
        duplicate_calls=obs_metrics.get("duplicateCalls", 0),
        covered_calls=obs_metrics.get("coveredCalls", 0),
        batch_has_new_info=obs_metrics.get("batchHasNewInfo"),
        enabled=obs_ledger.enabled,
    )
    turn_tel.record_loop_metrics(
        max_no_new_info_streak=ledger.max_no_new_info_streak,
        post_reject_model_wait_ms=post_reject_wait_out,
        post_reject_decisions=post_reject_decisions,
        post_reject_tool_calls=post_reject_tool_calls,
        post_reject_known_tokens=post_reject_tokens_out,
    )
    turn_tel.mark_completed()
    turn_tel_summary = turn_tel.summary()
    if "_nativeRecovery" in ctx:
        turn_tel_summary.update(ctx["_nativeRecovery"])
    timing_breakdown["channelTiming"] = turn_tel_summary.get("channelTiming")
    metrics = acc.finalize(duration_sec=round(total_turn_sec, 2))
    if ctx.get("_compaction"):
        metrics["compaction"] = dict(ctx["_compaction"])
    if ctx.get("_wireBudget"):
        metrics["wireBudget"] = ctx["_wireBudget"]
    transport_stats = getattr(client, "transport_stats", None)
    if isinstance(transport_stats, dict) and transport_stats.get("sentChars"):
        metrics["transportStats"] = dict(transport_stats)

    ratio = transport_stats.get("outboundPrefixMatchRatio") if isinstance(transport_stats, dict) else None
    if native_last_wire:
        ratio = native_last_wire.get("outboundPrefixMatchRatio")
    prompt_profile["outboundPrefixMatchRatio"] = turn_tel_summary["outboundPrefixMatchRatio"] = ratio

    def _seconds(ms: float | None, fallback: float | None = None) -> float | None:
        return round(ms / 1000, 3) if ms is not None else fallback

    first_user_visible_sec = _seconds(turn_tel_summary.get("firstUserVisibleMs"), first_visible_sec)
    milestones["firstUserVisibleSec"] = first_user_visible_sec

    efficiency_profile = {
        "firstUserVisibleSec": first_user_visible_sec,
        "firstWriteSec": ledger.first_write_sec,
        "firstBuildSec": ledger.first_build_sec,
        "firstRenderSec": _seconds(turn_tel_summary["firstRenderMs"], first_visible_sec),
        "firstInteractionVerifiedSec": ledger.first_interaction_verified_sec,
        "firstPlayableSec": _seconds(turn_tel_summary["firstPlayableMs"]),
        "postVerifyWaitSec": round(max(0.0, total_turn_sec - ledger.last_verify_ok_sec), 3) if ledger.last_verify_ok_sec is not None else None,
        "postExportWaitSec": round(max(0.0, total_turn_sec - ledger.last_export_ok_sec), 3) if ledger.last_export_ok_sec is not None else None,
        "reusedObservations": ledger.reused_observations_count,
        "repeatedToolCalls": ledger.repeated_tool_calls,
        "duplicateCalls": obs_metrics.get("duplicateCalls", 0),
        "coveredCalls": obs_metrics.get("coveredCalls", 0),
        "batchHasNewInfo": obs_metrics.get("batchHasNewInfo"),
        "maxNoNewInfoStreak": ledger.max_no_new_info_streak,
        "postRejectModelWaitMs": post_reject_wait_out,
        "postRejectDecisions": post_reject_decisions,
        "postRejectToolCalls": post_reject_tool_calls,
        "postRejectKnownTokens": post_reject_tokens_out,
        "cacheReadStatus": metrics.get("cacheReadStatus") or turn_tel_summary.get("cacheReadStatus") or "unknown",
        "verificationAttempted": turn_tel_summary.get("verificationAttempted", False),
        "verificationId": turn_tel_summary.get("verificationId"),
        "verificationResult": turn_tel_summary.get("verificationResult"),
        "verificationErrorCode": turn_tel_summary.get("verificationErrorCode"),
        "browserExitCode": turn_tel_summary.get("browserExitCode"),
        "cleanupStatus": turn_tel_summary.get("cleanupStatus"),
        "browserSpawnSec": turn_tel_summary.get("browserSpawnSec"),
        "cdpDiscoverSec": turn_tel_summary.get("cdpDiscoverSec"),
    }
    metrics.update(
        firstUserVisibleSec=first_user_visible_sec,
        validResponses=valid,
        attempts=metrics["modelRequests"],
        firstPreviewSec=first_preview_ack_sec,
        milestones=milestones,
        timingBreakdown=timing_breakdown,
        promptProfile=prompt_profile,
        efficiencyProfile=efficiency_profile,
        turnTelemetry=turn_tel_summary,
        duplicateCalls=obs_metrics.get("duplicateCalls", 0),
        coveredCalls=obs_metrics.get("coveredCalls", 0),
        batchHasNewInfo=obs_metrics.get("batchHasNewInfo"),
        maxNoNewInfoStreak=ledger.max_no_new_info_streak,
        postRejectModelWaitMs=post_reject_wait_out,
        postRejectDecisions=post_reject_decisions,
        postRejectToolCalls=post_reject_tool_calls,
        postRejectKnownTokens=post_reject_tokens_out,
    )
    if pending_approval:
        approval_context = {k: pending_approval.get(k) for k in
                            ("id", "project", "session", "tool", "target", "targetVersion", "argsDigest", "expiresAt")}
        approval_context.update(runId=rid, taskId=task_id)
        pending_approval = dict(pending_approval, approvalContext=approval_context)
        agent.journal.event(rid, "awaiting_approval", {"approvalContext": approval_context})
    commentary.dedupe_terminal_reply(ctx, reply)
    result = await finish_turn(
        agent, ctx, ledger, task_id=task_id, active_task=active_task, outcome=outcome, exit_kind=exit_kind,
        recovered_failures=recovered_failures, state=state, reply=reply, events=events, metrics=metrics,
        user_msg=user_msg, error_reason=error_reason, pending_approval=pending_approval, budget_report=budget_report,
    )
    wf_metrics = (result.get("workflow") or {}).get("metrics") if isinstance(result.get("workflow"), dict) else None
    if isinstance(wf_metrics, dict):
        wf_metrics.setdefault("codeWriteVerified", result.get("codeWriteVerified"))
        wf_metrics.setdefault("playtestVerified", result.get("playtestVerified"))
        wf_metrics.setdefault("missingEvidenceDetails", result.get("missingEvidenceDetails") or [])
        wf_metrics.setdefault("cacheReadStatus", metrics.get("cacheReadStatus") or "unknown")
        wf_metrics.setdefault("cacheFieldStatus", metrics.get("cacheFieldStatus") or "unknown")
        wf_metrics.setdefault("usageFieldStatus", metrics.get("usageFieldStatus") or {})
        wf_metrics.setdefault("duplicateCalls", obs_metrics.get("duplicateCalls", 0))
        wf_metrics.setdefault("coveredCalls", obs_metrics.get("coveredCalls", 0))
        wf_metrics.setdefault("batchHasNewInfo", obs_metrics.get("batchHasNewInfo"))
        wf_metrics.setdefault("maxNoNewInfoStreak", ledger.max_no_new_info_streak)
        wf_metrics.setdefault("postRejectModelWaitMs", post_reject_wait_out)
        wf_metrics.setdefault("postRejectDecisions", post_reject_decisions)
        wf_metrics.setdefault("postRejectToolCalls", post_reject_tool_calls)
        wf_metrics.setdefault("postRejectKnownTokens", post_reject_tokens_out)
    if task_id and hasattr(agent.journal, "record_task_progress"):
        final_status = result.get("status") or "active"
        if final_status == "completed":
            agent.journal.record_task_progress(task_id, status="completed", open_question="", run_id=rid)
        elif final_status in ("waiting_user", "awaiting_approval", "partial"):
            agent.journal.record_task_progress(task_id, status=final_status, run_id=rid)
        # Preserve active_task and its openQuestion on recoverable errors/offline/timeout/cancel.
    try:
        from .capability_profile import record_turn_outcome

        batch_attempted = any(
            isinstance(ev, dict) and ev.get("tool") == "project.commit_stage" for ev in events
        )
        batch_succeeded = (
            any(
                isinstance(ev, dict) and ev.get("tool") == "project.commit_stage" and ev.get("ok")
                for ev in events
            )
            if batch_attempted
            else None
        )
        real_bytes_list = [
            w["writtenBytes"]
            for w in ledger.verified_writes
            if isinstance(w, dict) and isinstance(w.get("writtenBytes"), int) and not isinstance(w.get("writtenBytes"), bool) and w["writtenBytes"] > 0
        ]
        written_bytes_total = sum(real_bytes_list) if real_bytes_list else None
        has_any_write = bool(ledger.verified_writes) or any(
            isinstance(ev, dict) and ev.get("effect") in ("create", "modify", "patch", "write", "edit", "delete")
            for ev in events
        )
        has_visual_op = any(
            isinstance(ev, dict) and str(ev.get("tool") or "").startswith(("scene.capture", "evidence.", "web.observe_frame"))
            for ev in events
        )
        has_protocol_err = bool(invalid) or any(
            isinstance(ev, dict) and not ev.get("ok") and ev.get("errorCode") in ("INVALID_ARGS", "DECISION_SCHEMA")
            for ev in events
        )
        final_status_str = str(result.get("status") or exit_kind or "")
        if has_protocol_err and not ledger.verified_writes:
            cap_dim, cap_fixture, cap_task_kind = "tool_protocol", "tool_protocol_check", "tool_protocol_check"
        elif batch_attempted:
            cap_dim, cap_fixture, cap_task_kind = "code", "code_batch_commit", "code_batch_commit"
        elif any(isinstance(w, dict) and w.get("tool") == "project.create" for w in ledger.verified_writes):
            cap_dim, cap_fixture, cap_task_kind = "code", "code_single_create", "code_single_create"
        elif any(isinstance(w, dict) and w.get("tool") in ("project.patch", "project.replace_file") for w in ledger.verified_writes):
            cap_dim, cap_fixture, cap_task_kind = "code", "code_single_edit", "code_single_edit"
        elif any(isinstance(w, dict) and str(w.get("tool") or "").startswith("scene.") for w in ledger.verified_writes):
            cap_dim, cap_fixture, cap_task_kind = "spatial", "studio_scene_edit", "studio_scene_edit"
        elif any(isinstance(ev, dict) and ev.get("tool") == "web.verify" for ev in events):
            cap_dim, cap_fixture, cap_task_kind = "visual", "web_build_verify", "web_build_verify"
        elif has_any_write:
            cap_dim, cap_fixture, cap_task_kind = "code", "code_single_edit", "code_single_edit"
        elif has_visual_op:
            cap_dim, cap_fixture, cap_task_kind = "visual", "qa_readonly", "qa_readonly"
        elif final_status_str == "answered" or not has_any_write:
            cap_dim, cap_fixture, cap_task_kind = "qa_readonly", "qa_readonly", "qa_readonly"
        else:
            cap_dim, cap_fixture, cap_task_kind = "code", "turn", "turn"
        readback_verified_val = (
            all(bool(w.get("version") or w.get("tool") == "project.commit_stage") for w in ledger.verified_writes if isinstance(w, dict))
            if ledger.verified_writes
            else None
        )
        has_readback_val = any(
            isinstance(w, dict) and (w.get("version") or w.get("tool") == "project.commit_stage")
            for w in ledger.verified_writes
        ) if ledger.verified_writes else False

        record_turn_outcome(
            {
                **ctx,
                "provider": binding.provider,
                "model": binding.model,
                "effort": binding.effort,
                "protocol": (
                    getattr(client, "channel", {}).get("protocol", "")
                    if isinstance(getattr(client, "channel", None), dict)
                    else ""
                ),
            },
            {
                "runId": rid,
                "turnId": rid,
                "status": final_status_str,
                "exitKind": exit_kind,
                "errorCode": str(result.get("errorCode") or ""),
                "dimension": cap_dim,
                "fixtureId": cap_fixture,
                "taskKind": cap_task_kind,
                "toolArgsValid": not has_protocol_err,
                "readbackVerified": readback_verified_val,
                "hasReadback": has_readback_val,
                "operationVerified": bool(result.get("operationVerified")),
                "toolCalls": len(events),
                "toolFailures": sum(1 for ev in events if isinstance(ev, dict) and not ev.get("ok")),
                "verifiedWrites": len(ledger.verified_writes),
                "invalidResponses": invalid,
                "reworkCount": max(
                    0,
                    len(ledger.verified_writes)
                    - len({normalize_target(w.get("target", "")) for w in ledger.verified_writes if isinstance(w, dict)}),
                ),
                "elapsedSec": total_turn_sec,
                "batchAttempted": batch_attempted,
                "batchSucceeded": batch_succeeded,
                "successfulPayloadBytes": written_bytes_total,
            },
            data_dir=ctx.get("dataDir"),
        )
    except Exception:
        pass
    delivered = await send_done(result)
    if (binding.provider == "cli_agy" and hasattr(client, "settle")
            and exit_kind in ("finish", "final", "clarify", "propose")
            and not pending_approval and not error_reason and not ledger.unresolved_failures
            and not result.get("error") and not result.get("pendingApproval")
            and result.get("mutationStatus") not in ("unknown", "partial")
            and not ctx.get("_compaction") and ctx["context_ok"]()
            and not (cancel_event is not None and cancel_event.is_set())):
        client.settle(result.get("status"), history=_history_stamp(agent.db.list_messages(sid, limit=16)))
    return delivered
