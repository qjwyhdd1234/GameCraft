"""Unified ToolBridge routing both native and JSON tool calls through one guarded host path (Batch R2)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from . import authz, tools as runtime_tools, transactions
from .journal import retryable_rejection
from .readonly_worker import run_read_batch
from .contracts import infer_operation_effect, infer_operation_target
from .provider_contracts import (
    ToolCallEnvelope,
    ToolResultEnvelope,
    classify_runtime_error,
    strip_sensitive_payload,
)

_STALE_OR_CONFLICT_CODES: frozenset[str] = frozenset(
    {
        "VERSION_CONFLICT",
        "STALE_VERSION",
        "STALE_REVISION",
        "STALE_FRAME",
        "MANUAL_EDIT_CONFLICT",
        "TARGET_GENERATION_CHANGED",
        "SCOPE_CHANGED",
        "USER_STEER_PENDING",
        "WRONG_PROJECT",
    }
)


def _envelope_error(
    call: ToolCallEnvelope,
    *,
    error_code: str,
    status: str,
    summary: str,
    data: dict[str, Any] | None = None,
) -> ToolResultEnvelope:
    return ToolResultEnvelope(
        call_id=call.call_id,
        ok=False,
        verified=False,
        mutated=False,
        status=status,
        summary=strip_sensitive_payload(summary),
        data=strip_sensitive_payload(data or {}),
        error_code=error_code,
        operation_id=None,
        undoable=False,
        receipt=None,
    )


def _result_from_dict(call: ToolCallEnvelope, raw: Any) -> ToolResultEnvelope:
    if not isinstance(raw, dict):
        return _envelope_error(
            call,
            error_code="TOOL_EXECUTION_FAILED",
            status="rejected",
            summary=f"工具返回无效结果：{type(raw).__name__}",
        )
    ok = bool(raw.get("ok"))
    verified = bool(raw.get("verified"))
    mutated = bool(raw.get("mutated"))
    status = str(raw.get("status") or ("completed" if ok else "rejected"))
    summary = str(raw.get("summary") or raw.get("error") or "")
    raw_code = str(raw.get("code") or raw.get("errorCode") or "").strip() or None
    err_code = None if ok else classify_runtime_error(summary, code=raw_code)
    op_id = str(raw.get("operationId") or "").strip() or None
    # Transactions persist the private token in the host journal. Only project
    # the capability bit, never the token itself, to a provider.
    undoable = bool(raw.get("undoable") or (mutated and verified and raw.get("undoToken")))
    receipt_raw = raw.get("receipt") or raw.get("operationReceipt")
    receipt = strip_sensitive_payload(receipt_raw) if isinstance(receipt_raw, dict) else None
    # Same bounded model projection as the JSON path. Redact before forming any excerpt.
    from .loop import summarize

    view = summarize(strip_sensitive_payload(raw))
    data = dict(view["data"]) if isinstance(view.get("data"), dict) else {}
    for key in (
        "content", "version", "path", "items", "entries", "matches", "fileVersions", "files",
        "lineCount", "byteCount", "startLine", "endLine", "eof", "nextCursor", "truncated",
        "excerpt", "returned", "total", "hasMore", "cursor", "code", "errorCode", "hint",
        "stageId", "manifestDigest", "changes", "conflicts", "changedPaths", "totalBytes",
        "state", "discarded", "staged", "expiresAt", "totalFiles", "totalLines", "nextStartLine",
        "totalMatches", "filesScanned", "writtenBytes", "changedLines", "changeSummary",
        "tools", "operations", "evidenceId", "sourceRevision", "targetRef", "scopeVersion",
    ):
        if key in view:
            data.setdefault(key, view[key])
    return ToolResultEnvelope(
        call_id=call.call_id,
        ok=ok,
        verified=verified,
        mutated=mutated,
        status=status,
        summary=strip_sensitive_payload(summary),
        data=data,
        error_code=err_code,
        operation_id=op_id,
        undoable=undoable,
        receipt=receipt,
    )


def _read_error(call, code):
    return _envelope_error(call, error_code=code, status="cancelled" if code == "CANCELLED" else "rejected",
                           summary="只读任务超时。" if code == "READ_TIMEOUT" else "只读任务未完成。")


class ToolBridge:
    """Single guarded execution bridge for native tool calls and JSON fallback calls."""

    def __init__(self, *, max_parallel_reads: int = 4) -> None:
        self.max_parallel_reads = max(1, int(max_parallel_reads))
        self.pending_approval = None
        self._seen_call_ids: set[str] = set()
        self._write_results_by_idem: dict[str, ToolResultEnvelope] = {}

    def reset_turn_state(self) -> None:
        self.pending_approval = None
        self._seen_call_ids.clear()
        self._write_results_by_idem.clear()

    def _is_read_tool(self, tool_name: str) -> bool:
        return tool_name in runtime_tools.READS

    async def execute(
        self,
        agent: Any,
        ctx: dict[str, Any],
        call: ToolCallEnvelope,
        *,
        step: int = 1,
        cancel_event: asyncio.Event | None = None,
        approval: dict[str, Any] | None = None,
        allow_duplicate_call_id: bool = False,
    ) -> ToolResultEnvelope:
        # 1. Cancellation check before anything starts.
        if cancel_event is not None and cancel_event.is_set():
            return _envelope_error(
                call,
                error_code="CANCELLED",
                status="cancelled",
                summary="任务已取消，未执行工具调用。",
            )

        # 2. Strict scope / session / epoch verification (never trust model-supplied identity).
        expected_pid = str(ctx.get("projectId") or "").strip()
        expected_sid = str(ctx.get("sessionId") or "").strip()
        expected_epoch = str(ctx.get("scopeEpoch") or "").strip()
        if not expected_pid or str(call.project_id or "").strip() != expected_pid:
            return _envelope_error(
                call,
                error_code="TOOL_SCOPE_DENIED",
                status="rejected",
                summary="工具调用工程身份不匹配，已拒绝执行。",
                data={"code": "WRONG_PROJECT"},
            )
        if not expected_sid or str(call.session_id or "").strip() != expected_sid:
            return _envelope_error(
                call,
                error_code="TOOL_SCOPE_DENIED",
                status="rejected",
                summary="工具调用会话身份不匹配，已拒绝执行。",
                data={"code": "WRONG_SESSION"},
            )
        if str(call.scope_epoch or "").strip() != expected_epoch:
            return _envelope_error(
                call,
                error_code="TOOL_SCOPE_DENIED",
                status="stale_target",
                summary="作用域代次（scopeEpoch）已过期，已拒绝旧调用。",
                data={"code": "SCOPE_CHANGED"},
            )
        context_ok = ctx.get("context_ok")
        if callable(context_ok) and not context_ok():
            return _envelope_error(
                call,
                error_code="TOOL_SCOPE_DENIED",
                status="stale_target",
                summary="工程或会话上下文已变更，已拒绝执行。",
                data={"code": "SCOPE_CHANGED"},
            )

        # 3. Duplicate call_id check.
        if not allow_duplicate_call_id and call.call_id in self._seen_call_ids:
            return _envelope_error(
                call,
                error_code="TOOL_ARGUMENT_INVALID",
                status="rejected",
                summary=f"重复的工具调用 ID：{call.call_id}",
                data={"code": "DUPLICATE_CALL_ID"},
            )

        # 4. Arguments must be a dict.
        if not isinstance(call.arguments, dict):
            return _envelope_error(
                call,
                error_code="TOOL_ARGUMENT_INVALID",
                status="rejected",
                summary="工具参数必须为 JSON 对象。",
                data={"code": "INVALID_ARGUMENT"},
            )

        # 5. Catalog availability check (single source of truth).
        reg = runtime_tools.registry(ctx)
        if call.name not in reg:
            return _envelope_error(
                call,
                error_code="TOOL_SCOPE_DENIED",
                status="rejected",
                summary=f"工具不可用或未注册：{call.name}",
                data={"code": "TOOL_UNAVAILABLE", "tool": call.name},
            )

        is_read = self._is_read_tool(call.name)

        # 6. Write idempotency guard (never replay an already-executed write in this turn).
        # Host-gated observations must still enter transactions, with fresh data.
        observation = is_read or authz.operation_effect(call.name) == "read"
        idem_key = "" if observation else str(call.idempotency_key or "").strip()
        if idem_key and idem_key in self._write_results_by_idem:
            prev = self._write_results_by_idem[idem_key]
            return ToolResultEnvelope(
                call_id=call.call_id,
                ok=prev.ok,
                verified=prev.verified,
                mutated=False,
                status="duplicate_ignored" if prev.ok else prev.status,
                summary=prev.summary or "已忽略重复的幂等写调用。",
                data={**prev.data, "idempotentReplay": True},
                error_code=prev.error_code,
                operation_id=prev.operation_id,
                undoable=prev.undoable,
                receipt=prev.receipt,
            )

        # 7. Authorization gate (runs for both reads and writes before execution).
        verdict = authz.authorize_operation(ctx, call.name, call.arguments, approval=approval)
        # The transaction lock owns creation and one-shot consumption of approvals.
        if not verdict.get("allowed") and not (not is_read and verdict.get("requiresApproval")):
            raw_code = str(verdict.get("code") or "CAPABILITY_DENIED")
            err_cat = classify_runtime_error(verdict.get("reason") or raw_code, code=raw_code)
            return _envelope_error(
                call,
                error_code=err_cat,
                status="rejected",
                summary=str(verdict.get("reason") or "权限校验未通过。"),
                data={"code": raw_code},
            )

        # Re-check cancellation right before dispatching.
        if cancel_event is not None and cancel_event.is_set():
            return _envelope_error(
                call,
                error_code="CANCELLED",
                status="cancelled",
                summary="任务已取消，已放弃工具执行。",
            )

        self._seen_call_ids.add(call.call_id)

        # 8. Dispatch through transactions.execute (write_lock, CAS, readback, journal, undo).
        # Call isolated shallow context copy for parallel reads to avoid callId races.
        exec_ctx = dict(ctx) if is_read else ctx
        decision = SimpleNamespace(
            kind="observe" if is_read else "call",
            tool=call.name,
            args=call.arguments,
            tool_event_id=f"{ctx.get('runId')}_{step}_{call.call_id}",
            cancel_event=cancel_event,
        )
        try:
            raw_res = await transactions.execute(
                agent,
                exec_ctx,
                decision,
                reg,
                step,
                approval=approval,
            )
        except asyncio.CancelledError:
            if exec_ctx.get("_parallelFileRead"):
                raise  # Let the worker distinguish timeout from host cancellation.
            return _envelope_error(
                call,
                error_code="CANCELLED",
                status="cancelled",
                summary="工具执行已取消。",
            )
        except Exception as exc:
            err_cat = classify_runtime_error(exc)
            return _envelope_error(
                call,
                error_code=err_cat,
                status="rejected" if is_read else "unknown",
                summary=str(exc),
                data={"code": err_cat},
            )

        if not is_read and isinstance(raw_res, dict) and raw_res.get("mutated") and exec_ctx.get("callId"):
            # The public operation identifier must match the journal key. The
            # provider's call ID only correlates tool calls inside its transcript.
            raw_res = {**raw_res, "operationId": exec_ctx["callId"]}
        if isinstance(raw_res, dict) and raw_res.get("requiresApproval"):
            self.pending_approval = raw_res.get("approval")
            # Approval IDs and credentials never enter the provider transcript.
            return _envelope_error(
                call, status="awaiting_approval", error_code="APPROVAL_REQUIRED",
                summary=str(raw_res.get("summary") or "等待用户审批。"),
            )
        if (call.name in ("scene.capture", "evidence.read") and isinstance(raw_res, dict)
                and raw_res.get("ok")):
            visual = raw_res.get("_visualAttachment")
            if visual is None and call.name == "scene.capture":
                visual = raw_res.get("data")
            if isinstance(visual, dict) and visual.get("path"):
                queue = ctx.setdefault("_pendingVisualAttachments", [])
                if len(queue) < 16:
                    queue.append({k: visual.get(k) for k in ("path", "sha256", "evidenceId", "mimeType")})
        envelope = _result_from_dict(call, raw_res)
        if idem_key and not retryable_rejection(envelope.status, raw_res):
            self._write_results_by_idem[idem_key] = envelope
        return envelope

    async def execute_batch(
        self,
        agent: Any,
        ctx: dict[str, Any],
        calls: list[ToolCallEnvelope],
        *,
        step: int = 1,
        cancel_event: asyncio.Event | None = None,
        approval: dict[str, Any] | None = None,
    ) -> list[ToolResultEnvelope]:
        """Execute a batch of tool calls: parallel for contiguous reads, serial for writes.

        Preserves model return order and halts subsequent write calls after cancellation,
        scope change, version conflict, or stale frame errors.
        """
        if not calls:
            return []

        results: list[ToolResultEnvelope | None] = [None] * len(calls)
        initial_epoch = str(ctx.get("scopeEpoch") or "").strip()
        stop_remaining = False
        stop_reason = ""
        stop_code = "TOOL_SCOPE_DENIED"
        stop_status = "stale_target"

        broker = getattr(agent, "steer_broker", None)
        sid = ctx.get("sessionId")
        idx = 0
        while idx < len(calls):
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
                for rest in range(idx, len(calls)):
                    results[rest] = _envelope_error(
                        calls[rest],
                        error_code=stop_code,
                        status=stop_status,
                        summary=stop_reason,
                    )
                break

            # Gather a maximal contiguous run of read-only calls for bounded parallelism.
            if self._is_read_tool(calls[idx].name):
                end = idx
                while end < len(calls) and self._is_read_tool(calls[end].name):
                    end += 1
                read_slice = calls[idx:end]
                async def _run_read(i, read_ctx):
                    return await self.execute(agent, read_ctx, read_slice[i], step=step,
                                              cancel_event=cancel_event, approval=approval)

                results[idx:end] = await run_read_batch(
                    agent, ctx, [(c.name, c.arguments) for c in read_slice], _run_read,
                    lambda i, code, start: _read_error(read_slice[i], code),
                    max_workers=self.max_parallel_reads, cancel_event=cancel_event,
                )
                idx = end
                continue

            # Write calls execute strictly serially in model order.
            res = await self.execute(
                agent,
                ctx,
                calls[idx],
                step=step,
                cancel_event=cancel_event,
                approval=approval,
            )
            results[idx] = res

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

        return [
            r
            if r is not None
            else _envelope_error(
                calls[i],
                error_code="TOOL_EXECUTION_FAILED",
                status="rejected",
                summary="未执行工具调用。",
            )
            for i, r in enumerate(results)
        ]
