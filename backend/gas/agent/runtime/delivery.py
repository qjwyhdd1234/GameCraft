"""Only confirmed host operations establish a mutation, never model or CLI text."""

from datetime import datetime, timezone
import json
from ..diagnostics import record_turn_diagnostic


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


def finish(agent, ctx, state, reply, events, metrics, user_msg):
    rid, sid, pid = ctx["runId"], ctx["sessionId"], ctx["projectId"]
    writes, unknown, partial = brief(agent.journal, rid)
    changed = any(json.loads(op.get("result") or "{}").get("mutated") for op in writes)
    if unknown:
        state = "unknown"
        reply = "已停止。存在未确认的写入，请先核对现场，勿重复提交。" + reply
    elif partial or changed and state in ("blocked", "failed"):
        state = "partial"
    reversible = (
        changed
        and not unknown
        and not ctx["worker"]
        and all(json.loads(op.get("result") or "{}").get("undoToken") for op in writes)
    )
    ok = state in ("completed", "answered", "waiting_user")
    if state == "waiting_user":
        receipt_status = "awaiting_confirmation"
        gate_passed = False
        gate_required = "user_confirmation"
    else:
        receipt_status = "committed" if changed and ok else state
        gate_passed = ok and not partial
        gate_required = "readback" if changed else ("none" if state == "answered" else "execution")
    host_receipts = list(ctx.get("hostReceipts") or [])
    host_summary = " ".join(
        str(item.get("summary") if isinstance(item, dict) else item).strip()
        for item in host_receipts
        if str(item.get("summary") if isinstance(item, dict) else item).strip()
    )
    receipt = dict(
        operationId=ctx["operationId"],
        turnId=rid,
        projectId=pid,
        sessionId=sid,
        status=receipt_status,
        mutated=changed,
        undoKind="runtime" if reversible else "none",
        undoToken=rid if reversible else None,
        checkpointId=None,
        pendingOperationId=None,
        hostSummary=host_summary,
        reason="" if ok else reply[:220],
        createdAt=datetime.now(timezone.utc).isoformat(),
    )
    targets = sorted({op["tool"].split(".")[0] for op in writes})
    gate = dict(
        passed=gate_passed,
        required=gate_required,
        deliveryTargets=targets,
        visualReviewed=False,
        verifiedOperations=[op["id"] for op in writes if op["state"] == "verified"],
    )
    data = dict(
        runId=rid,
        status=state,
        gate=gate,
        route={"lane": "agent_runtime", "domain": "agent_runtime"},
        changesRecorded=changed,
        mutated=changed,
        mutationConfirmed=changed,
        metrics=metrics,
        operationReceipt=receipt,
        hostReceipt={"summary": host_summary, "items": host_receipts} if host_receipts else None,
    )
    artifact = {}
    saved = ctx.get("modelDraft")
    if saved and state == "completed":
        artifact["deliverable"] = dict(
            turnId=rid,
            sessionId=sid,
            type="model_3d",
            name=saved["name"],
            status="ready",
            previewType="interactive_3d",
            targetPanel="modeling_editor",
            previewBound=ctx.get("previewBound", False),
            placedInStudio=False,
            partCount=len(saved["parts"]),
            draftId=saved["draftId"],
            draftVersionId=saved["versionId"],
        )
    msg = agent.db.add_message(
        sid,
        "assistant",
        reply,
        tool_events=events,
        meta={
            "metrics": metrics,
            "workflow": data,
            "operationReceipt": receipt,
            "runId": rid,
            "runtimeRefs": ctx.get("refs", {}),
            **artifact,
        },
    )
    result = dict(
        runId=rid,
        status=state,
        receipts=[receipt],
        ok=ok,
        reply=reply,
        userMessage=user_msg,
        assistantMessage=msg,
        workflow=data,
        snapshot=None,
        operationReceipt=receipt,
        mutated=changed,
        **artifact,
    )
    if not ok:
        result["error"] = reply
    agent.journal.finish(rid, state, result)
    try:
        agent.usage_ledger.record_turn(metrics, session_id=sid, tool_calls=len(events))
        record_turn_diagnostic(
            session_id=sid,
            project_id=pid,
            message_id=msg["id"],
            user_text=user_msg["content"],
            provider=metrics["provider"],
            model=metrics["model"],
            mode=ctx["mode"],
            lane="agent_runtime",
            status="ok" if ok else state,
            metrics=metrics,
            tool_events=events,
            gate=gate,
            reply_text=reply,
            error=result.get("error", ""),
        )
    except Exception:
        import logging

        logging.getLogger(__name__).exception("Runtime diagnostics unavailable")
    return result
