"""Only confirmed host operations establish a mutation, never model or CLI text."""

from datetime import datetime, timezone
import json
from ..diagnostics import record_turn_diagnostic
from .contracts import effect_matches, normalize_target


def brief(journal, rid):
    operations = journal.writes(rid)
    writes = [op for op in operations if op["state"] in ("verified", "partial")]
    unknown = any(op["state"] in ("sent", "unknown", "undoing") for op in operations)
    partial = any(op["state"] == "partial" for op in operations)
    return writes, unknown, partial


def confirmed(name, summary, data, args):
    if name == "stage.edit" and data.get("editor") == "map":
        return f"{summary}共 {data.get('placementCount', 0)} 个落点。"
    if name == "stage.edit" and isinstance(args.get("patch"), dict):
        values = data.get("values", {})
        details = "、".join(f"{key} = {values[key]}" for key in args["patch"] if key in values)
        return summary + details[:240]
    if name.startswith("project."):
        return f"已回读核对项目文件 {args.get('path', '')}。"
    return summary


def _build_host_summary(writes, failures, host_receipts, recovered_failures=None, warnings=None):
    parts = []
    if writes:
        target_labels = []
        for w in writes:
            tgt = str(w.get("target") or "").strip()
            eff = str(w.get("effect") or "").strip()
            if tgt and eff:
                target_labels.append(f"{tgt}（{eff}）")
            elif tgt:
                target_labels.append(tgt)
            elif w.get("tool"):
                target_labels.append(str(w["tool"]))
        if target_labels:
            parts.append(f"已核验 {len(writes)} 项修改：{'、'.join(target_labels)}。")
        elif host_receipts:
            parts.append(
                " ".join(
                    str(item.get("summary") if isinstance(item, dict) else item).strip()
                    for item in host_receipts
                    if str(item.get("summary") if isinstance(item, dict) else item).strip()
                )
            )
    if failures:
        fail_labels = []
        for f in failures:
            tgt = str(f.get("target") or f.get("tool") or "").strip()
            if tgt:
                fail_labels.append(tgt)
        if fail_labels:
            parts.append(f"未解决失败 {len(failures)} 项：{'、'.join(fail_labels)}。")
    if warnings:
        warn_labels = []
        for w in warnings:
            tgt = str(w.get("target") or w.get("tool") or "").strip()
            if tgt:
                warn_labels.append(tgt)
        if warn_labels:
            parts.append(f"探索性只读提醒 {len(warnings)} 项：{'、'.join(warn_labels)}。")
    if recovered_failures:
        parts.append(f"已自动恢复 {len(recovered_failures)} 次失败尝试。")
    return " ".join(p for p in parts if p).strip()


def summarize_turn(
    *,
    exit_kind: str,
    reply: str,
    outcome: str = "",
    verified_writes: list[dict] | None = None,
    prior_verified_writes: list[dict] | None = None,
    unresolved_failures: list[dict] | None = None,
    recovered_failures: list[dict] | None = None,
    goals: list[dict] | None = None,
    unknown: bool = False,
    has_partial_op: bool = False,
    worker: bool = False,
    error_reason: str = "",
    prior_state: str = "",
    host_receipts: list | None = None,
    has_verified_reads: bool = False,
) -> dict:
    """Single pure, side-effect-free turn summary shared by all exit paths."""
    writes = list(verified_writes or [])
    all_verified = list(prior_verified_writes or []) + writes
    failures = list(unresolved_failures or [])
    goals_list = list(goals or [])
    changed = len(writes) > 0
    failed_write_targets = {
        normalize_target(f.get("target", ""))
        for f in failures
        if f.get("effect", "modify") != "read" and f.get("target")
    }
    has_failure = len(failures) > 0
    has_failed_write = any(f.get("effect", "modify") != "read" for f in failures)

    def _write_target_set(w: dict) -> set[str]:
        ts = set()
        t0 = normalize_target(w.get("target", ""))
        if t0:
            ts.add(t0)
        for alias in (w.get("targetAliases") or []):
            na = normalize_target(alias)
            if na:
                ts.add(na)
        return ts

    if not goals_list:
        goal_coverage = "unlisted"
    else:
        all_matched = True
        for g in goals_list:
            g_target = normalize_target(g.get("target", ""))
            g_effect = str(g.get("effect") or "").strip().lower()
            if not g_target or g_target in failed_write_targets:
                all_matched = False
                break
            matched = any(
                g_target in _write_target_set(w)
                and effect_matches(g_effect, w.get("effect", "modify"))
                for w in all_verified
            )
            if not matched:
                all_matched = False
                break
        goal_coverage = "satisfied" if all_matched else "incomplete"

    ek = str(exit_kind or "").strip()

    def _is_optional_exploratory_read(f: dict) -> bool:
        return (
            f.get("effect") == "read"
            and (
                f.get("optional") is True
                or f.get("exploratory") is True
                or f.get("superseded") is True
            )
        )

    exploratory_read_failures = (
        [f for f in failures if _is_optional_exploratory_read(f)]
        if (
            changed
            and not unknown
            and not has_partial_op
            and not has_failed_write
            and goal_coverage in ("satisfied", "unlisted")
        )
        else []
    )
    blocking_failures = (
        [f for f in failures if not _is_optional_exploratory_read(f)]
        if exploratory_read_failures
        else list(failures)
    )
    has_blocking_failure = len(blocking_failures) > 0

    if unknown:
        mutation_status = "unknown"
    elif has_partial_op or (
        changed
        and (
            has_failed_write
            or goal_coverage == "incomplete"
            or outcome in ("cannot_complete", "declined")
        )
    ):
        mutation_status = "partial"
    elif changed:
        mutation_status = "verified"
    else:
        mutation_status = "none"

    if unknown:
        status = "unknown"
    elif ek == "cancelled":
        status = "cancelled"
    elif ek == "awaiting_approval":
        status = "awaiting_approval"
    elif ek in ("clarify", "propose"):
        status = "waiting_user"
    elif ek == "partial":
        status = "partial"
    elif ek in ("final", "finish"):
        if outcome in ("cannot_complete", "declined"):
            status = "partial" if (changed or has_partial_op) else "blocked"
        elif has_partial_op:
            status = "partial"
        elif changed:
            status = "partial" if (has_blocking_failure or goal_coverage == "incomplete") else "completed"
        else:
            if has_blocking_failure:
                status = "blocked"
            elif outcome == "completed":
                status = "blocked"
            else:
                status = "answered"
    elif ek in ("timeout", "budget", "error") or prior_state in ("blocked", "failed"):
        status = "partial" if (changed or has_partial_op) else "blocked"
    else:
        # Backward compatibility when legacy callers pass prior_state directly.
        if prior_state in ("completed", "answered", "waiting_user", "awaiting_approval", "partial", "blocked", "cancelled", "unknown"):
            status = prior_state
            if status in ("completed", "answered") and not changed and has_failure:
                status = "blocked"
            elif status == "completed" and changed and (has_blocking_failure or goal_coverage == "incomplete"):
                status = "partial"
            elif status == "completed" and not changed and outcome == "completed":
                status = "blocked"
        else:
            status = "partial" if changed else "blocked"

    verified_targets = [
        str(w.get("target") or w.get("tool") or "").strip()
        for w in writes
        if str(w.get("target") or w.get("tool") or "").strip()
    ]
    verified_count = len(writes)
    operation_verified = bool(changed and not unknown and not has_partial_op)
    all_goals_verified = goal_coverage == "satisfied"

    undoable = bool(changed and not unknown and not worker and any(w.get("undoToken") for w in writes))
    ok = status in ("completed", "answered", "waiting_user", "awaiting_approval")
    if status == "waiting_user":
        receipt_status = "awaiting_confirmation"
        gate_passed = False
        gate_required = "user_confirmation"
    elif status == "awaiting_approval":
        receipt_status = "awaiting_approval"
        gate_passed = False
        gate_required = "approval"
    elif status == "completed":
        receipt_status = "committed"
        gate_passed = True
        gate_required = "readback"
    elif status == "answered":
        receipt_status = "answered"
        gate_passed = True
        gate_required = "none"
    else:
        receipt_status = status
        gate_passed = False
        gate_required = "readback" if changed else "execution"

    # Never fabricate assistant prose or keep a conditional final message when verification failed.
    clean_reply = str(reply or "").strip()
    if ek == "final" and status != "completed":
        final_reply = ""
    elif unknown and ek not in ("finish", "clarify", "propose"):
        prefix = "已停止。存在未确认的写入，请先核对现场，勿重复提交。"
        final_reply = prefix + clean_reply if clean_reply and not clean_reply.startswith(prefix) else (clean_reply or prefix)
    else:
        final_reply = clean_reply

    host_summary = _build_host_summary(
        writes,
        blocking_failures,
        host_receipts or [],
        recovered_failures=recovered_failures,
        warnings=exploratory_read_failures,
    )
    if ok:
        reason = ""
    elif error_reason:
        reason = str(error_reason)[:220]
    elif blocking_failures:
        reason = str(blocking_failures[-1].get("summary") or blocking_failures[-1].get("target") or "操作未通过。")[:220]
    elif outcome == "completed" and not changed:
        reason = "没有已验证的写入回执，无法确认修改。"
    elif goal_coverage == "incomplete":
        reason = "部分已登记目标尚未完成。"
    else:
        reason = final_reply[:220]

    return dict(
        status=status,
        conversationStatus=status,
        mutationStatus=mutation_status,
        goalCoverage=goal_coverage,
        operationVerified=operation_verified,
        allGoalsVerified=all_goals_verified,
        verifiedCount=verified_count,
        verifiedTargets=verified_targets,
        undoable=undoable,
        ok=ok,
        reply=final_reply,
        receiptStatus=receipt_status,
        gatePassed=gate_passed,
        gateRequired=gate_required,
        reason=reason,
        hostSummary=host_summary,
        changed=changed,
        blockingFailures=blocking_failures,
        warnings=exploratory_read_failures,
    )


def finish(
    agent,
    ctx,
    state,
    reply,
    events,
    metrics,
    user_msg,
    *,
    exit_kind="",
    outcome="",
    goals=None,
    verified_writes=None,
    prior_verified_writes=None,
    unresolved_failures=None,
    recovered_failures=None,
    error_reason="",
    pending_approval=None,
    model_authored=None,
    budget_report=None,
):
    rid, sid, pid = ctx["runId"], ctx["sessionId"], ctx["projectId"]
    writes, unknown, partial = brief(agent.journal, rid)
    if verified_writes is None:
        verified_writes = []
        for op in writes:
            item = json.loads(op.get("result") or "{}")
            if item.get("mutated"):
                verified_writes.append(
                    dict(
                        id=op["id"],
                        tool=op["tool"],
                        target=str(item.get("target") or item.get("path") or ""),
                        effect=str(item.get("effect") or ""),
                        undoToken=item.get("undoToken"),
                    )
                )
    host_receipts = list(ctx.get("hostReceipts") or [])
    effective_ek = exit_kind or ctx.get("exitKind", "")
    recovered_list = list(recovered_failures or [])
    has_verified_reads = any(
        isinstance(ev, dict) and ev.get("ok") is True and ev.get("verified") is True and ev.get("effect") == "read"
        for ev in (events or [])
    )
    summary = summarize_turn(
        exit_kind=effective_ek,
        reply=reply,
        outcome=outcome,
        verified_writes=verified_writes,
        prior_verified_writes=prior_verified_writes,
        unresolved_failures=unresolved_failures,
        recovered_failures=recovered_list,
        goals=goals,
        unknown=unknown,
        has_partial_op=partial,
        worker=bool(ctx.get("worker")),
        error_reason=error_reason,
        prior_state=state,
        host_receipts=host_receipts,
        has_verified_reads=has_verified_reads,
    )
    status = summary["status"]
    changed = summary["changed"]
    undoable = summary["undoable"]
    ok = summary["ok"]
    host_summary = summary["hostSummary"]
    failures_list = list(summary.get("blockingFailures") or [])
    warnings_list = list(summary.get("warnings") or [])
    approval_payload = pending_approval if isinstance(pending_approval, dict) else None

    if model_authored is None:
        if effective_ek in ("finish", "clarify", "propose", "final"):
            is_model_authored = True
        elif effective_ek in ("error", "timeout", "budget", "cancelled", "awaiting_approval", "partial"):
            is_model_authored = False
        else:
            is_model_authored = status in ("completed", "answered", "waiting_user")
    else:
        is_model_authored = bool(model_authored)

    system_error_text = ""
    if not ok:
        system_error_text = str(error_reason or summary["reason"] or summary["reply"] or "")
    elif not is_model_authored:
        system_error_text = str(error_reason or summary["reply"] or "")

    final_reply = summary["reply"] if is_model_authored else ""

    receipt = dict(
        operationId=ctx["operationId"],
        turnId=rid,
        projectId=pid,
        sessionId=sid,
        status=summary["receiptStatus"],
        mutated=changed,
        mutationStatus=summary["mutationStatus"],
        goalCoverage=summary["goalCoverage"],
        operationVerified=summary["operationVerified"],
        allGoalsVerified=summary["allGoalsVerified"],
        verifiedCount=summary["verifiedCount"],
        verifiedTargets=summary["verifiedTargets"],
        conversationStatus=summary["conversationStatus"],
        undoable=undoable,
        undoKind="runtime" if undoable else "none",
        undoToken=rid if undoable else None,
        checkpointId=None,
        pendingOperationId=approval_payload.get("id") if approval_payload else None,
        pendingApproval=approval_payload,
        hostSummary=host_summary,
        recoveredFailureCount=len(recovered_list),
        recoveredFailures=recovered_list,
        reason=summary["reason"],
        createdAt=datetime.now(timezone.utc).isoformat(),
    )
    undoable_writes = [
        w
        for w in verified_writes
        if w.get("undoToken") and w.get("id") and not ctx.get("worker") and not unknown
    ]
    undo_recoveries = [
        {
            "kind": "undo",
            "operationId": str(w.get("id")),
            "tool": w.get("tool"),
            "target": w.get("target"),
            "effect": w.get("effect"),
            "undoToken": rid,
            "undoable": True,
            "undone": False,
        }
        for w in undoable_writes
    ]
    if undo_recoveries:
        receipt["recoveries"] = list(undo_recoveries)

    targets = sorted({op["tool"].split(".")[0] for op in writes})
    provider_images = list(ctx.get("providerReceivedImages") or ())
    raw_vs = ctx.get("visualState") if isinstance(ctx.get("visualState"), dict) else {}
    visual_state = {
        "imageCaptured": bool(raw_vs.get("imageCaptured", False)),
        "imagePrepared": bool(raw_vs.get("imagePrepared", False)),
        "imageSubmitted": bool(raw_vs.get("imageSubmitted", False)),
        "imageResponseReceived": bool(raw_vs.get("imageResponseReceived", False)),
        "visualReviewed": bool(raw_vs.get("visualReviewed", False)),
        "resultVisible": ctx.get("canvasVisible", raw_vs.get("resultVisible", None)),
    }
    if raw_vs.get("reviewStatus") is not None:
        visual_state["reviewStatus"] = raw_vs["reviewStatus"]
    if isinstance(raw_vs.get("visualAssessment"), dict):
        visual_state["visualAssessment"] = dict(raw_vs["visualAssessment"])
    if warnings_list:
        receipt["warnings"] = warnings_list
    if isinstance(budget_report, dict) and budget_report:
        receipt["budgetReport"] = dict(budget_report)
    vis_cmp_receipt = ctx.get("visualComparison") if isinstance(ctx.get("visualComparison"), dict) else None
    if vis_cmp_receipt is None and isinstance(ctx.get("lastVisualComparison"), dict):
        raw_cmp = ctx["lastVisualComparison"]
        try:
            from . import evidence as _ev

            if hasattr(_ev, "build_visual_comparison_receipt"):
                vis_cmp_receipt = _ev.build_visual_comparison_receipt(
                    ctx,
                    before_id=str(raw_cmp.get("beforeEvidenceId") or ""),
                    after_id=str(raw_cmp.get("afterEvidenceId") or ""),
                    operation_id=str(ctx["operationId"]),
                    compare_result=raw_cmp,
                    before_image_url=raw_cmp.get("beforeImageUrl"),
                    after_image_url=raw_cmp.get("afterImageUrl"),
                    diff_score=raw_cmp.get("diffScore"),
                )
        except Exception:
            vis_cmp_receipt = None
        if vis_cmp_receipt is None:
            before_id = str(raw_cmp.get("beforeEvidenceId") or "")
            after_id = str(raw_cmp.get("afterEvidenceId") or "")
            before_url = raw_cmp.get("beforeImageUrl") or (f"/api/evidence/{before_id}/image" if before_id else None)
            after_url = raw_cmp.get("afterImageUrl") or (f"/api/evidence/{after_id}/image" if after_id else None)
            vis_cmp_receipt = {
                "comparable": bool(raw_cmp.get("comparable") is True),
                "validAsVisualProof": bool(raw_cmp.get("validAsVisualProof") is True),
                "comparabilityReason": str(raw_cmp.get("comparabilityReason") or ""),
                "comparabilityReasons": list(raw_cmp.get("comparabilityReasons") or ()),
                "beforeEvidenceId": before_id,
                "afterEvidenceId": after_id,
                "beforeImageUrl": before_url,
                "afterImageUrl": after_url,
                "operationId": str(ctx["operationId"]),
                "diffScore": raw_cmp.get("diffScore"),
            }
    if isinstance(vis_cmp_receipt, dict):
        receipt["visualComparison"] = dict(vis_cmp_receipt)
        if vis_cmp_receipt.get("beforeImageUrl"):
            receipt["beforeImageUrl"] = vis_cmp_receipt["beforeImageUrl"]
        if vis_cmp_receipt.get("afterImageUrl"):
            receipt["afterImageUrl"] = vis_cmp_receipt["afterImageUrl"]
    gate = dict(
        passed=summary["gatePassed"],
        required=summary["gateRequired"],
        deliveryTargets=targets,
        visualReviewed=visual_state["visualReviewed"],
        visualState=visual_state,
        verifiedOperations=[op["id"] for op in writes if op["state"] == "verified"],
        unresolvedFailures=[f.get("target") or f.get("tool") for f in failures_list],
        warnings=[w.get("target") or w.get("tool") for w in warnings_list],
        recoveredFailureCount=len(recovered_list),
        recoveredFailures=recovered_list,
        goalCoverage=summary["goalCoverage"],
        operationVerified=summary["operationVerified"],
        allGoalsVerified=summary["allGoalsVerified"],
    )
    data = dict(
        runId=rid,
        status=status,
        conversationStatus=summary["conversationStatus"],
        mutationStatus=summary["mutationStatus"],
        goalCoverage=summary["goalCoverage"],
        operationVerified=summary["operationVerified"],
        allGoalsVerified=summary["allGoalsVerified"],
        verifiedCount=summary["verifiedCount"],
        verifiedTargets=summary["verifiedTargets"],
        undoable=undoable,
        gate=gate,
        visualState=visual_state,
        route={"lane": "agent_runtime", "domain": "agent_runtime"},
        changesRecorded=changed,
        mutated=changed,
        mutationConfirmed=changed,
        metrics=metrics,
        operationReceipt=receipt,
        hostReceipt={"summary": host_summary, "items": host_receipts} if (host_receipts or host_summary) else None,
        pendingApproval=approval_payload,
        **({"providerReceivedImages": provider_images} if provider_images else {}),
        **({"visualInputUnsupported": True} if ctx.get("visualInputUnsupported") else {}),
        **({"visualStatus": ctx["visualUnsupportedCode"]} if ctx.get("visualUnsupportedCode") else {}),
        **({"budgetReport": dict(budget_report)} if isinstance(budget_report, dict) and budget_report else {}),
        **({"error": system_error_text} if (not ok and system_error_text) else {}),
    )
    artifact = {}
    saved = ctx.get("modelDraft")
    saved_link = ctx.get("savedDraft") or {}
    placed = ctx.get("placedModel")
    if saved:
        preview_bound = bool(ctx.get("previewBound", False))
        canvas_visible = ctx.get("canvasVisible", None)
        placed_in_studio = bool(ctx.get("placedInStudio", False) or placed)
        bind_error = ctx.get("bindError") or (
            None if (preview_bound or status == "completed") else (error_reason or summary["reason"] or None)
        )
        is_saved_unbound = (not preview_bound) and (status != "completed" or bool(bind_error))
        deliv_status = "saved_unbound" if is_saved_unbound else "ready"
        artifact["deliverable"] = dict(
            turnId=rid,
            sessionId=sid,
            type="model_3d",
            name=saved["name"],
            status=deliv_status,
            previewType="interactive_3d",
            targetPanel="modeling_editor",
            draftSaved=True,
            previewBound=preview_bound,
            canvasVisible=canvas_visible,
            placedInStudio=placed_in_studio,
            bindError=bind_error,
            recoveryAvailable=True,
            partCount=len(saved.get("parts") or []),
            draftId=saved["draftId"],
            draftVersionId=saved["versionId"],
            projectId=pid,
            taskId=ctx.get("taskId") or saved_link.get("taskId") or "",
            operationId=ctx["operationId"],
            autoOpen=(deliv_status == "ready"),
            **({"modelId": placed.get("modelId"), "placement": placed.get("placement")} if placed else {}),
        )
        receipt.update(
            draftSaved=True,
            draftId=saved["draftId"],
            draftVersionId=saved["versionId"],
            previewBound=preview_bound,
            canvasVisible=canvas_visible,
            placedInStudio=placed_in_studio,
            bindError=bind_error,
            recoveryAvailable=True,
            deliverable=artifact["deliverable"],
            **({"modelId": placed.get("modelId"), "placement": placed.get("placement")} if placed else {}),
        )
        if is_saved_unbound:
            recoveries = [
                {
                    "kind": "open_draft",
                    "target": saved["draftId"],
                    "draftId": saved["draftId"],
                    "draftVersionId": saved["versionId"],
                    "label": "重新打开已保存草稿",
                },
                *undo_recoveries,
            ]
            receipt["recoveries"] = recoveries
            if undoable_writes:
                receipt["undoable"] = True
                receipt["undoKind"] = "runtime"
                receipt["undoToken"] = rid
                receipt["mixedRecovery"] = True
                receipt["partialUndo"] = len(undoable_writes) < len(verified_writes)
                data["undoable"] = True
                undoable = True
            else:
                receipt["undoable"] = False
                receipt["undoKind"] = "none"
                receipt["undoToken"] = None
            unbound_note = "草稿已保存，画布连接失败"
            if bind_error and unbound_note not in str(bind_error):
                unbound_summary = f"{unbound_note}（{str(bind_error)[:140]}）"
            else:
                unbound_summary = unbound_note
            receipt["hostSummary"] = (
                f"{unbound_summary} {host_summary}".strip() if host_summary else unbound_summary
            )
            data["hostReceipt"] = {"summary": receipt["hostSummary"], "items": host_receipts}
    elif placed:
        artifact["deliverable"] = dict(
            turnId=rid,
            sessionId=sid,
            type="model_3d",
            name=placed["name"],
            status="ready",
            previewType="interactive_3d",
            targetPanel="modeling_editor",
            draftSaved=True,
            previewBound=bool(ctx.get("previewBound", False)),
            canvasVisible=ctx.get("canvasVisible", None),
            placedInStudio=True,
            bindError=None,
            recoveryAvailable=True,
            partCount=int(placed.get("partCount") or 0),
            draftId=placed["draftId"],
            draftVersionId=placed["draftVersionId"],
            modelId=placed.get("modelId"),
            placement=placed.get("placement"),
            projectId=pid,
            taskId=ctx.get("taskId") or "",
            operationId=ctx["operationId"],
            autoOpen=False,
        )
        receipt.update(
            draftSaved=True,
            draftId=placed["draftId"],
            draftVersionId=placed["draftVersionId"],
            placedInStudio=True,
            modelId=placed.get("modelId"),
            placement=placed.get("placement"),
            deliverable=artifact["deliverable"],
        )
    msg_meta = {
        "metrics": metrics,
        "workflow": data,
        "operationReceipt": receipt,
        "runId": rid,
        "runtimeRefs": ctx.get("refs", {}),
        **({"pendingApproval": approval_payload} if approval_payload else {}),
        **({"systemError": system_error_text} if (not is_model_authored and system_error_text) else {}),
        **artifact,
    }
    if is_model_authored:
        assistant_msg = agent.db.add_message(
            sid,
            "assistant",
            final_reply,
            tool_events=events,
            meta=msg_meta,
        )
        system_msg = None
    else:
        assistant_msg = None
        system_msg = agent.db.add_message(
            sid,
            "system",
            system_error_text,
            tool_events=events,
            meta=msg_meta,
        )
    result = dict(
        runId=rid,
        status=status,
        conversationStatus=summary["conversationStatus"],
        mutationStatus=summary["mutationStatus"],
        goalCoverage=summary["goalCoverage"],
        operationVerified=summary["operationVerified"],
        allGoalsVerified=summary["allGoalsVerified"],
        verifiedCount=summary["verifiedCount"],
        verifiedTargets=summary["verifiedTargets"],
        undoable=undoable,
        receipts=[receipt],
        ok=ok,
        reply=final_reply,
        userMessage=user_msg,
        assistantMessage=assistant_msg,
        systemMessage=system_msg,
        workflow=data,
        snapshot=None,
        operationReceipt=receipt,
        mutated=changed,
        pendingApproval=approval_payload,
        **artifact,
    )
    if not ok:
        result["error"] = system_error_text
    agent.journal.finish(rid, status, result)
    try:
        agent.usage_ledger.record_turn(metrics, session_id=sid, tool_calls=len(events))
        diag_msg = assistant_msg or system_msg or {}
        record_turn_diagnostic(
            session_id=sid,
            project_id=pid,
            message_id=str(diag_msg.get("id") or ""),
            user_text=str((user_msg or {}).get("content") or ""),
            provider=str(metrics.get("provider") or ctx.get("provider") or ""),
            model=str(metrics.get("model") or ctx.get("model") or ""),
            mode=str(ctx.get("mode") or ""),
            lane="agent_runtime",
            status="ok" if ok else status,
            metrics=metrics,
            tool_events=events,
            gate=gate,
            reply_text=final_reply,
            error=result.get("error", ""),
        )
    except Exception:
        import logging

        logging.getLogger(__name__).exception("Runtime diagnostics unavailable")
    return result
