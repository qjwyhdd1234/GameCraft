"""Guarded host execution with write-ahead records, readback and scoped undo."""

import asyncio
from contextlib import AsyncExitStack
import json
from pathlib import Path
from .. import editor_tasks as tasks
from . import authz, write_continuity
from .contracts import digest, infer_operation_effect, infer_operation_target, uid
from .journal import needs_reconciliation
from .tools import READS


def _min_steer_seq(*values: int | None) -> int | None:
    valid = [v for v in values if isinstance(v, int) and not isinstance(v, bool)]
    return min(valid) if valid else None


def _steer_advanced_since(agent, ctx: dict, baseline_seq: int | None) -> bool:
    sid = ctx.get("sessionId")
    steer_broker = getattr(agent, "steer_broker", None)
    if sid and steer_broker is not None and hasattr(steer_broker, "has_pending"):
        try:
            if steer_broker.has_pending(sid):
                return True
        except Exception:
            pass
    cur_seq = tasks.read_steering_seq(ctx)
    if baseline_seq is not None and cur_seq is not None and cur_seq > baseline_seq:
        return True
    return False


def _extract_latest_version(result: dict | None) -> str | None:
    if not isinstance(result, dict):
        return None
    for key in ("draftVersionId", "afterVersion", "version", "versionId", "revision"):
        val = result.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return None


def validate_target_ref_boundary(
    agent,
    ctx: dict,
    args: dict | None = None,
    *,
    target: str = "",
    effect: str = "",
    studio_id: str | None = None,
    scene_identity: dict | None = None,
) -> dict | None:
    """Single source of truth for validating a bound targetRef against current stream generation, studio, and scene."""
    tref = args.get("targetRef") if isinstance(args, dict) else None
    if not (isinstance(tref, str) and tref.strip()):
        return None
    trefs = ctx.get("_targetRefs")
    entry = trefs.get(tref) if isinstance(trefs, dict) else None
    if not isinstance(entry, dict):
        return None
    vp_stream = getattr(agent, "viewport_stream", None)
    cur_gen = getattr(vp_stream, "_generation", None) if vp_stream is not None else None
    bound_gen = entry.get("streamGeneration")
    if cur_gen is not None and bound_gen is not None and cur_gen != bound_gen:
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "status": "stale_target",
            "code": "TARGET_GENERATION_CHANGED",
            "summary": "视口流代次已变化，targetRef 已失效，已放弃旧写入并交由模型重新观察。",
            "target": target,
            "effect": effect,
        }
    eff_studio_id = studio_id if studio_id is not None else ctx.get("studioId")
    if eff_studio_id and entry.get("studioId") and entry.get("studioId") != eff_studio_id:
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "status": "stale_target",
            "code": "TARGET_GENERATION_CHANGED",
            "summary": "Studio 实例已切换，targetRef 已失效，已放弃旧写入并交由模型重新观察。",
            "target": target,
            "effect": effect,
        }
    eff_scene_id = scene_identity if scene_identity is not None else ctx.get("sceneIdentity")
    if eff_scene_id and entry.get("sceneIdentityKey"):
        if digest(eff_scene_id or {}) != entry.get("sceneIdentityKey"):
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "status": "stale_target",
                "code": "TARGET_GENERATION_CHANGED",
                "summary": "Studio 场景已切换，targetRef 已失效，已放弃旧写入并交由模型重新观察。",
                "target": target,
                "effect": effect,
            }
    return None


async def _enter_write_lock(stack, lock, cancel):
    """Cancel only lock acquisition. Never interrupt an in-flight mutation."""
    if cancel is None:
        await stack.enter_async_context(lock)
        return True
    if cancel.is_set():
        return False
    # Preserve FIFO order and release even if cancellation races acquisition.
    waiter = asyncio.create_task(stack.enter_async_context(lock))
    try:
        while not waiter.done():
            if cancel.is_set():
                return False
            await asyncio.wait((waiter,), timeout=.02)
        waiter.result()
        return not cancel.is_set()
    finally:
        if not waiter.done():
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)


def _cancelled_write(target, effect):
    return dict(ok=False, verified=False, mutated=False, status="cancelled", code="CANCELLED",
                summary="已取消，未提交写入。", target=target, effect=effect)


def check_write_commit_boundary(
    agent,
    ctx: dict,
    *,
    target: str = "",
    effect: str = "",
    args: dict | None = None,
    initial_steering_seq: int | None = None,
) -> dict | None:
    """Re-verify context, pending user steer, steeringSeq, pending pick, highlight version, and bound targetRef generation right before write commit."""
    cancel = ctx.get("_cancelEvent")
    if cancel is not None and cancel.is_set():
        return _cancelled_write(target, effect)
    cur_steer_seq = tasks.read_steering_seq(ctx)
    baseline_steer_seq = _min_steer_seq(
        initial_steering_seq,
        ctx.get("_initialSteeringSeq") if isinstance(ctx.get("_initialSteeringSeq"), int) and not isinstance(ctx.get("_initialSteeringSeq"), bool) else None,
        ctx.get("initialSteeringSeq") if isinstance(ctx.get("initialSteeringSeq"), int) and not isinstance(ctx.get("initialSteeringSeq"), bool) else None,
    )
    sid = ctx.get("sessionId")
    steer_broker = getattr(agent, "steer_broker", None)
    if sid and steer_broker is not None and hasattr(steer_broker, "has_pending") and steer_broker.has_pending(sid):
        return {
            "ok": False,
            "status": "stale_target",
            "code": "USER_STEER_PENDING",
            **tasks.classify_steer_dispatch_outcome(
                dispatched=False,
                verified_committed=False,
                interrupted_by_steer=True,
                steering_seq=cur_steer_seq,
                initial_steering_seq=baseline_steer_seq,
            ),
            "summary": "收到用户追加指令，已放弃旧写入并交由模型重新决策。",
            "target": target,
            "effect": effect,
        }
    if baseline_steer_seq is not None and cur_steer_seq is not None and cur_steer_seq > baseline_steer_seq:
        return {
            "ok": False,
            "status": "stale_target",
            "code": "USER_STEER_PENDING",
            **tasks.classify_steer_dispatch_outcome(
                dispatched=False,
                verified_committed=False,
                interrupted_by_steer=True,
                steering_seq=cur_steer_seq,
                initial_steering_seq=baseline_steer_seq,
            ),
            "summary": f"检测到用户纠偏（steeringSeq {baseline_steer_seq} -> {cur_steer_seq}），已拦截旧决策写入。",
            "target": target,
            "effect": effect,
        }
    ctx_ok = ctx.get("context_ok")
    if callable(ctx_ok) and not ctx_ok():
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "status": "rejected",
            "code": "CONTEXT_CHANGED",
            "outcomeUnknown": False,
            "requiresReconcile": False,
            "summary": "工程、会话或指令已改变，已取消本次写入。",
            "target": target,
            "effect": effect,
        }
    vp_stream = getattr(agent, "viewport_stream", None)
    if vp_stream is not None:
        if hasattr(vp_stream, "is_pick_pending") and vp_stream.is_pick_pending():
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "status": "stale_target",
                "code": "TARGET_PENDING",
                "outcomeUnknown": False,
                "requiresReconcile": False,
                "summary": "用户正在更新目标点选，已放弃旧写入并交由模型按最新目标重新决策。",
                "target": target,
                "effect": effect,
            }
        expected_hl_ver = ctx.get("expectedHighlightVersion")
        if (
            expected_hl_ver is not None
            and hasattr(vp_stream, "get_highlight_version")
            and vp_stream.get_highlight_version() != expected_hl_ver
        ):
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "status": "stale_target",
                "code": "TARGET_CHANGED",
                "outcomeUnknown": False,
                "requiresReconcile": False,
                "summary": "用户已更新目标高亮，已放弃旧写入并交由模型按最新目标重新决策。",
                "target": target,
                "effect": effect,
            }
    return validate_target_ref_boundary(agent, ctx, args, target=target, effect=effect)


async def execute(agent, ctx, decision, registry, step, *, approval=None):
    tool, args = decision.tool, decision.args
    journal = agent.journal
    target = authz.operation_target(tool, args) or infer_operation_target(tool, args)
    effect = authz.operation_effect(tool) if tool in READS else infer_operation_effect(tool, args)
    if tool not in registry or (decision.kind == "observe" and tool not in READS):
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "status": "rejected",
            "target": target,
            "effect": effect,
            "summary": "工具不可用或观察请求包含写操作，请检查工具清单。",
        }
    fn = registry[tool][1]
    resource = (write_continuity.resource_key(ctx, tool, args)
                if hasattr(journal, "pending_fence") else None)
    if tool in READS:
        fence = journal.pending_fence(resource) if resource else None
        ctx["callId"] = uid("observe")
        r = await fn(agent, tool, args, ctx)
        if isinstance(r, dict):
            if fence:
                write_continuity.observe(journal, resource, fence, tool, r, ctx)
            return dict(
                r,
                target=str(r.get("target") or infer_operation_target(tool, args, r) or target),
                effect="read",
            )
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "status": "rejected",
            "target": target,
            "effect": "read",
            "summary": f"工具返回无效结果：{type(r).__name__}",
        }

    pre_lock_steer_seq = tasks.read_steering_seq(ctx)
    cancel = ctx.get("_cancelEvent") or getattr(decision, "cancel_event", None)
    async with AsyncExitStack() as stack:
        if not await _enter_write_lock(stack, agent.write_lock, cancel):
            return _cancelled_write(target, effect)
        is_task_op = tool.startswith("task.")
        if not is_task_op:
            abort = check_write_commit_boundary(
                agent,
                ctx,
                target=target,
                effect=effect,
                args=args,
                initial_steering_seq=pre_lock_steer_seq,
            )
            if abort is not None:
                return abort
        approval_id = "" if is_task_op else str(ctx.get("approvalId") or "").strip()
        effective_approval = None if is_task_op else (approval if approval is not None else ctx.get("approval"))
        verdict = authz.authorize_operation(ctx, tool, args, approval=effective_approval)
        target = verdict.get("target") or target
        effect = verdict.get("effect") or effect
        if verdict.get("requiresApproval"):
            approval_record = None
            if approval_id:
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "status": "rejected",
                    "code": verdict.get("code", "approval_invalid"),
                    "summary": verdict.get("reason") or "审批记录无效或已过期。",
                    "target": target,
                    "effect": effect,
                }
            if hasattr(journal, "create_approval") and ctx.get("sessionId") and ctx.get("projectId"):
                target_ver = ""
                if isinstance(args, dict):
                    target_ver = str(
                        args.get("baseVersion") or args.get("baseRevision") or args.get("expectedVersion") or args.get("versionId") or ""
                    )
                approval_record = journal.create_approval(
                    ctx["sessionId"],
                    ctx["projectId"],
                    tool,
                    digest([tool, args]),
                    task_id=str(ctx.get("taskId") or ""),
                    target=target,
                    target_version=target_ver,
                )
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "status": "awaiting_approval",
                "requiresApproval": True,
                "code": verdict.get("code", "approval_required"),
                "summary": verdict.get("reason") or f"操作 {tool} 需要用户明确审批。",
                "target": target,
                "effect": effect,
                "approval": approval_record,
            }
        if not verdict.get("allowed"):
            return {
                "ok": False,
                "verified": False,
                "mutated": False,
                "status": "rejected",
                "code": verdict.get("code", "denied"),
                "summary": verdict.get("reason") or "当前权限不允许执行该操作。",
                "target": target,
                "effect": effect,
            }
        if approval_id and hasattr(journal, "verify_and_consume_approval"):
            target_ver = ""
            if isinstance(args, dict):
                target_ver = str(
                    args.get("baseVersion") or args.get("baseRevision") or args.get("expectedVersion") or args.get("versionId") or ""
                )
            consumed = journal.verify_and_consume_approval(
                approval_id,
                session=ctx.get("sessionId"),
                project=ctx.get("projectId"),
                tool=tool,
                args_digest=digest([tool, args]),
                target_version=target_ver,
                run_id=ctx.get("runId", ""),
            )
            if not consumed.get("ok"):
                return {
                    "ok": False,
                    "verified": False,
                    "mutated": False,
                    "status": "rejected",
                    "code": consumed.get("code", "approval_invalid"),
                    "summary": consumed.get("reason") or "审批记录无效或已过期。",
                    "target": target,
                    "effect": effect,
                }
            ctx["approvalId"] = ""
            ctx["approval"] = None
        rid = ctx["runId"]
        if authz.operation_effect(tool) == "read":
            # A fresh host observation still needs authorization and the lock.
            op_fp = digest([tool, uid("observe")])
        elif tool == "playtest.control":
            op_fp = digest([tool, args, step])
        elif tool in ("web.build", "web.export", "web.verify", "web.preview", "mini.export", "memory.remember"):
            rev_token = str(ctx.get("sourceRevision") or "")
            root_raw = ctx.get("projectRoot") or ctx.get("root")
            if root_raw:
                try:
                    from ...engines.web.builder import _compute_source_revision

                    p_root = Path(root_raw).resolve()
                    if p_root.is_dir():
                        rev_token = _compute_source_revision(p_root)
                        ctx["sourceRevision"] = rev_token
                        ctx["_sourceRevisionDirty"] = False
                except Exception:
                    pass
            if tool == "web.preview":
                try:
                    from . import web as web_tools

                    st = web_tools.get_preview_manager().status(project_id=str(ctx.get("projectId") or ""))
                    preview_state = (bool(st.get("running")), str(st.get("artifactId") or ""), int(st.get("lifecycleGen") or 0))
                except Exception:
                    preview_state = ()
                op_fp = digest([tool, args, rev_token, preview_state])
            elif tool == "web.export":
                req_aid = str(args.get("artifactId") or "").strip() if isinstance(args, dict) else ""
                # A pinned export is independent of live edits. An ordinary export belongs to one revision.
                base_fp = digest([tool, "pinned", req_aid] if req_aid else [tool, "current", rev_token])
                recovery_tag = None
                try:
                    from ...engines.web.builder import verify_artifact_integrity, verify_export_zip_integrity

                    prior_exports = [
                        op for op in journal.writes(rid) if op.get("tool") == "web.export"
                    ]
                    # Never allow recovery if any prior export is still pending/ambiguous.
                    has_ambiguous = any(op.get("state") in ("prepared", "sent", "unknown", "partial") for op in prior_exports)
                    if prior_exports and not has_ambiguous:
                        matching_verified = []
                        for op in prior_exports:
                            if op.get("state") != "verified":
                                continue
                            res_obj = json.loads(op.get("result") or "{}")
                            if res_obj.get("exportRequestFingerprint") == base_fp:
                                matching_verified.append((op, res_obj))
                        if matching_verified:
                            # Inspect the newest verified export for this artifact/request.
                            latest_op, latest_res = matching_verified[0]
                            zpath_str = str(latest_res.get("exportZipPath") or "")
                            zsha = str(latest_res.get("zipSha256") or "")
                            zip_ok, _, _ = verify_export_zip_integrity(
                                Path(zpath_str) if zpath_str else Path(""),
                                expected_sha256=zsha,
                            )
                            if not zip_ok:
                                snap_ok = True
                                if req_aid and root_raw:
                                    snap_dir = Path(root_raw).resolve() / ".gamecraft" / "builds" / req_aid
                                    snap_ok, _, _ = verify_artifact_integrity(snap_dir)
                                if snap_ok:
                                    recovery_tag = ("export_recovery", str(latest_op.get("id") or ""), step)
                except Exception:
                    recovery_tag = None
                op_fp = digest([base_fp, recovery_tag]) if recovery_tag else base_fp
            else:
                op_fp = digest([tool, args, rev_token])
        else:
            op_fp = digest([tool, args])
        if resource:
            key = journal.reserve(rid, tool, op_fp, step, resource=resource)
            if key is None:
                return write_continuity.blocked(tool, target, effect)
            ctx["_recordWriteProof"] = lambda proof: journal.record_write_proof(key, resource, proof)
        else:
            key = journal.reserve(rid, tool, op_fp, step)
        stage_resources = {}
        if tool == "project.commit_stage" and hasattr(journal, "claim_stage_resources"):

            def claim_stage_paths(stage_id, paths):
                targets = [(write_continuity.resource_key(ctx, "project.patch", {"path": path}), path)
                           for path in paths]
                blocked = journal.claim_stage_resources(key, stage_id, targets)
                if not blocked:
                    stage_resources.update((path, resource_id) for resource_id, path in targets)
                return blocked

            ctx["_claimStagePaths"] = claim_stage_paths
            ctx["_recordStageProof"] = lambda path, proof: journal.record_write_proof(key, stage_resources[path], proof)
        ctx["callId"] = key
        ctx["operationKey"] = key

        def _persist_progress(progress: dict) -> None:
            if hasattr(journal, "record_progress"):
                journal.record_progress(key, progress)

        ctx["persistProgress"] = _persist_progress
        prev_boundary_cb = ctx.get("_checkCommitBoundary")
        prev_lock_held = ctx.get("_writeLockHeld")
        prev_allow_internal = ctx.get("_allowInternalUndoToken")
        ctx["_writeLockHeld"] = True
        if tool == "operation.recover":
            ctx["_allowInternalUndoToken"] = True
        if not is_task_op:
            ctx["_checkCommitBoundary"] = lambda: check_write_commit_boundary(
                agent,
                ctx,
                target=target,
                effect=effect,
                args=args,
                initial_steering_seq=pre_lock_steer_seq,
            )
        if tool in ("model.create", "model.patch"):
            _persist_progress(
                {
                    "projectId": ctx.get("projectId"),
                    "taskId": ctx.get("taskId") or ctx.get("turnId") or rid,
                    "operationId": ctx.get("operationId") or rid,
                    "target": target,
                    "effect": effect,
                }
            )
        try:
            invoke_ctx = ctx
            if tool == "exec.run":
                # Use the same public correlation ID as tool_start/end. Keep
                # the journal's callId private to the transaction.
                invoke_ctx = dict(ctx, toolCallId=getattr(decision, "tool_event_id", None) or f"{rid}_{step}")
            r = await fn(agent, tool, args, invoke_ctx)
            if not isinstance(r, dict):
                state = "unknown"
                r = {"ok": False, "verified": False, "summary": f"工具返回无效结果：{type(r).__name__}"}
            elif r.get("status") in ("unknown", "partial", "stale_target"):
                state = r["status"]
            elif (tool == "mini.export" and r.get("ok") is True and r.get("mutated") is True
                  and r.get("status") == r.get("verifiedLevel") == "static_export"
                  and r.get("verified") is False):
                # The artifact exists. Device verification is a separate, unperformed step.
                state = "static_export"
            elif r.get("ok") is True and r.get("verified") is True:
                state = "verified" if r.get("mutated") else "no_change"
            else:
                state = "unknown" if r.get("mutated") or needs_reconciliation(r) else "rejected"
            op_target = str(infer_operation_target(tool, args, r) or target)
            internal_undo_token = r.get("_internalUndoToken") if tool == "operation.recover" else None
            report = {
                k: v
                for k, v in r.items()
                if k not in ("content", "before", "after", "candidateContent", "_internalUndoToken")
            }
            if tool == "web.export":
                report["exportRequestFingerprint"] = base_fp
            if stage_resources:
                report["stageId"] = args["stageId"]
            if tool == "operation.undo":
                report.pop("undoToken", None)
                r = {k: v for k, v in r.items() if k not in ("undoToken", "_internalUndoToken", "candidateContent")}
            elif tool == "operation.recover":
                # Preview still uses the normal authorization and lock, but cannot be a failed write.
                if str(args.get("mode", "")).strip().lower() == "preview" and r.get("mutated") is False:
                    effect = "read"
                report.pop("undoToken", None)
                if isinstance(internal_undo_token, str) and internal_undo_token.startswith("project_") and r.get("mutated") is True:
                    report["undoToken"] = internal_undo_token
                    r["undoable"] = True
                r = {k: v for k, v in r.items() if k not in ("undoToken", "_internalUndoToken", "candidateContent")}
            report.setdefault("target", op_target)
            report.setdefault("effect", effect)
            if state in ("partial", "unknown", "static_export"):
                mutation_status = state
            elif state == "verified" and r.get("mutated"):
                mutation_status = "verified"
            elif r.get("status") == "rolled_back":
                mutation_status = "rolled_back"
            else:
                mutation_status = "unknown" if r.get("mutated") else "none"
            report.setdefault("mutationStatus", mutation_status)

            # Classify 3-state steer/dispatch outcome without turning pre-dispatch aborts into blocking "unknown" failures.
            steer_arrived_during_exec = bool(
                r.get("interruptedBySteer") is True
                or _steer_advanced_since(agent, ctx, pre_lock_steer_seq)
            )
            cur_steer_seq = tasks.read_steering_seq(ctx)
            is_steer_abort = bool(
                state == "stale_target"
                and r.get("mutated") is not True
                and (
                    r.get("code") == "USER_STEER_PENDING"
                    or r.get("errorCode") == "USER_STEER_PENDING"
                    or r.get("steerDispatchState") == tasks.STEER_DISPATCH_PRE_ABORTED
                    or steer_arrived_during_exec
                )
            )
            steer_meta: dict = {}
            if is_steer_abort:
                steer_meta = tasks.classify_steer_dispatch_outcome(
                    dispatched=False,
                    verified_committed=False,
                    interrupted_by_steer=True,
                    steering_seq=cur_steer_seq,
                    initial_steering_seq=pre_lock_steer_seq,
                )
                mutation_status = "none"
                report["mutationStatus"] = "none"
                report["mutated"] = False
                report["verified"] = False
                r = dict(r, mutated=False, verified=False)
            elif state == "unknown":
                steer_meta = tasks.classify_steer_dispatch_outcome(
                    dispatched=True,
                    verified_committed=False,
                    interrupted_by_steer=steer_arrived_during_exec,
                    steering_seq=cur_steer_seq,
                    initial_steering_seq=pre_lock_steer_seq,
                )
            elif state == "verified" and r.get("mutated") is True and steer_arrived_during_exec:
                steer_meta = tasks.classify_steer_dispatch_outcome(
                    dispatched=True,
                    verified_committed=True,
                    interrupted_by_steer=True,
                    latest_version=_extract_latest_version(r),
                    steering_seq=cur_steer_seq,
                    initial_steering_seq=pre_lock_steer_seq,
                )
            if steer_meta:
                report.update(steer_meta)
                r = {**r, **steer_meta}

            if (
                (r.get("ok") is True and r.get("mutated") is True)
                or state in ("partial", "unknown")
                or r.get("status") == "rolled_back"
            ) and tool in (
                "project.create",
                "project.patch",
                "project.replace_file",
                "project.commit_stage",
                "project.undo",
                "operation.undo",
                "operation.recover",
                "archive.extract",
                "web.initialize",
            ):
                ctx["_sourceRevisionDirty"] = True
            journal.mark(key, state, report)
            return dict(r, status=state, mutationStatus=mutation_status, target=op_target, effect=effect)
        except tasks.StageOutcomeUnknownError as exc:
            steer_arrived_during_exec = bool(
                exc.interrupted_by_steer
                or _steer_advanced_since(agent, ctx, pre_lock_steer_seq)
            )
            unknown_report = {
                "ok": False,
                "verified": False,
                "status": "unknown",
                "mutationStatus": "unknown",
                "code": exc.code,
                "target": target,
                "effect": effect,
                "summary": str(exc),
                **tasks.classify_steer_dispatch_outcome(
                    dispatched=True,
                    verified_committed=False,
                    interrupted_by_steer=steer_arrived_during_exec,
                    steering_seq=tasks.read_steering_seq(ctx),
                    initial_steering_seq=pre_lock_steer_seq,
                ),
            }
            journal.mark(key, "unknown", unknown_report)
            raise
        except BaseException:
            journal.mark(key, "unknown")
            raise
        finally:
            if tool == "project.commit_stage":
                ctx.pop("_claimStagePaths", None)
                ctx.pop("_recordStageProof", None)
            if resource:
                ctx.pop("_recordWriteProof", None)
            if prev_boundary_cb is None:
                ctx.pop("_checkCommitBoundary", None)
            else:
                ctx["_checkCommitBoundary"] = prev_boundary_cb
            if prev_lock_held is None:
                ctx.pop("_writeLockHeld", None)
            else:
                ctx["_writeLockHeld"] = prev_lock_held
            if prev_allow_internal is None:
                ctx.pop("_allowInternalUndoToken", None)
            else:
                ctx["_allowInternalUndoToken"] = prev_allow_internal


def _bound(agent, project, session, token, *, allow_current_run_id=None):
    if not isinstance(token, str) or not token.startswith("run_"):
        raise ValueError("无效撤销凭据")
    j = agent.journal
    row = j.lookup(session, project, token)
    scope = json.loads(row["scope"])
    active = agent.config_store.get_project(project)

    def current():
        s = agent.db.get_session(session)
        return bool(
            s
            and s["project_id"] == project
            and active
            and agent.config_store.load().get("activeProjectId") == project
            and agent.config_store.get_project(project) == active
            and digest(active) == scope["projectBinding"]
            and getattr(agent, "get_active_session", lambda: None)() in (None, "", session)
        )

    is_allowed_current = bool(allow_current_run_id and token == allow_current_run_id)
    if (row["state"] == "running" and not is_allowed_current) or not current() or scope.get("worker"):
        raise ValueError("任务运行中或目标工程已变化。")
    from pathlib import Path

    ctx = dict(
        projectId=project,
        sessionId=session,
        dataDir=agent.db.path.parent.resolve(),
        root=Path(active["root"]).resolve(),
        runId=token,
        context_ok=current,
        control=getattr(agent, "control_plane", None),
        selection=[],
        **scope["studio"],
    )
    ctx["engineKind"] = active.get("engineKind") or active.get("engine_kind") or active.get("kind") or "roblox"
    return ctx


def _recover_model_draft(ctx, op):
    from ..creator_workbench_tools import AssetWorkbenchManager, workbench_service

    try:
        existing = json.loads(op.get("result") or "{}")
    except (TypeError, ValueError):
        existing = {}
    if not isinstance(existing, dict):
        existing = {}
    store = workbench_service(AssetWorkbenchManager, ctx["dataDir"])
    store.reload_state()
    project_id = ctx["projectId"]
    draft = None
    draft_id = str(existing.get("draftId") or "").strip()
    if draft_id:
        candidate = store.get_draft(draft_id)
        if candidate and candidate.get("status") == "ready" and candidate.get("parts"):
            cand_pid = str(candidate.get("projectId") or "").strip()
            if not cand_pid or cand_pid == project_id:
                draft = candidate
    if draft is None:
        op_id = str(existing.get("operationId") or "").strip()
        if op_id:
            draft = store.find_draft_by_operation(op_id, project_id=project_id)
    if not draft:
        return None
    task_id = str(draft.get("taskId") or existing.get("taskId") or "")
    operation_id = str(draft.get("operationId") or existing.get("operationId") or ctx["runId"])
    bind_error = existing.get("bindError") or "任务中断，草稿已保存，请重新打开或重试显示。"
    deliverable = {
        "turnId": ctx["runId"],
        "sessionId": ctx["sessionId"],
        "type": "model_3d",
        "name": draft["name"],
        "status": "saved_unbound",
        "previewType": "interactive_3d",
        "targetPanel": "modeling_editor",
        "draftSaved": True,
        "previewBound": False,
        "canvasVisible": existing.get("canvasVisible"),
        "placedInStudio": False,
        "bindError": bind_error,
        "recoveryAvailable": True,
        "partCount": len(draft.get("parts") or []),
        "draftId": draft["draftId"],
        "draftVersionId": draft["versionId"],
        "projectId": project_id,
        "taskId": task_id,
        "operationId": operation_id,
        "autoOpen": False,
    }
    receipt = {
        **existing,
        "ok": False,
        "mutated": True,
        "verified": False,
        "status": "partial",
        "summary": f"已核对恢复本地草稿「{draft['name']}」（{draft['draftId']}），画布待重新显示。",
        "projectId": project_id,
        "taskId": task_id,
        "operationId": operation_id,
        "draftId": draft["draftId"],
        "draftVersionId": draft["versionId"],
        "draftSaved": True,
        "previewBound": False,
        "canvasVisible": existing.get("canvasVisible"),
        "placedInStudio": False,
        "bindError": bind_error,
        "recoveryAvailable": True,
        "deliverable": deliverable,
    }
    return receipt, deliverable


async def reconcile(agent, project, session, token):
    from . import project as files, scene

    j = agent.journal
    recovered_drafts = []
    stage_reconcile: list[dict] = []
    async with agent.write_lock:
        ctx = _bound(agent, project, session, token)
        for op in j.writes(token):
            if op["tool"] == "project.commit_stage":
                if op["state"] not in ("sent", "unknown", "partial", "rolling_back", "undoing"):
                    continue
                try:
                    existing_res = json.loads(op.get("result") or "{}")
                except (TypeError, ValueError):
                    existing_res = {}
                if not isinstance(existing_res, dict):
                    existing_res = {}
                stage_id = existing_res.get("stageId", "")
                if "stageId" in existing_res and (not isinstance(stage_id, str) or not stage_id):
                    continue
                reports = files.reconcile_pending_stage_journals(
                    ctx["dataDir"],
                    ctx["root"],
                    project_id=project,
                    session_id=session,
                    run_id=token,
                    stage_id=stage_id,
                    operation_id=op["id"],
                    fingerprint=op["fingerprint"],
                    engine_kind=str(ctx.get("engineKind") or "web"),
                )
                for rep in reports:
                    stage_reconcile.append(rep)
                    new_state = str(rep.get("state") or "unknown")
                    mutated_flag = new_state in ("partial", "unknown")
                    updated_report = {
                        **existing_res,
                        "ok": False,
                        "verified": False,
                        "mutated": mutated_flag,
                        "status": new_state,
                        "mutationStatus": new_state,
                        "stageId": rep.get("stageId") or stage_id,
                        "rolledBack": rep.get("rolledBack") or [],
                        "conflicts": rep.get("conflicts") or [],
                        "readErrors": rep.get("readErrors") or [],
                        "affectedFiles": rep.get("affectedFiles") or [],
                        "retryable": bool(rep.get("retryable")),
                        "undoable": False,
                    }
                    j.mark(op["id"], new_state, updated_report)
                    j.event(
                        token,
                        "reconciled",
                        dict(
                            callId=op["id"],
                            tool="project.commit_stage",
                            stageId=rep.get("stageId") or stage_id,
                            status=new_state,
                        ),
                    )
            elif op["tool"].startswith("scene."):
                if op["state"] not in ("sent", "unknown", "undoing"):
                    continue
                receipt = await scene.recover(agent, ctx, op)
                if receipt:
                    j.mark(op["id"], receipt["status"], receipt)
                    j.event(token, "reconciled", dict(callId=op["id"], status=receipt["status"]))
            elif op["tool"] in ("model.create", "model.patch"):
                if op["state"] not in ("sent", "unknown", "undoing", "partial"):
                    continue
                recovered = _recover_model_draft(ctx, op)
                if recovered:
                    receipt, deliverable = recovered
                    j.mark(op["id"], "partial", receipt)
                    j.event(
                        token,
                        "reconciled",
                        dict(
                            callId=op["id"],
                            status="partial",
                            draftId=deliverable["draftId"],
                            draftVersionId=deliverable["draftVersionId"],
                        ),
                    )
                    recovered_drafts.append(deliverable)
        if recovered_drafts and hasattr(j, "update_run_recovery"):
            j.update_run_recovery(
                token,
                deliverable=recovered_drafts[0],
                session=session,
                project=project,
                state="partial",
            )
        ops_out = []
        affected_files = set()
        stage_conflicts = []
        for r in j.writes(token):
            item = {"id": r["id"], "tool": r["tool"], "state": r["state"]}
            if r.get("result"):
                try:
                    res_data = json.loads(r["result"])
                except (TypeError, ValueError):
                    res_data = None
                # A repeated check must still expose terminal conflicts, without
                # rerunning a rollback or emitting another recovery event.
                if (r["tool"] == "project.commit_stage" and r["state"] in ("partial", "unknown")
                        and isinstance(res_data, dict)):
                    affected_files.update(p for p in res_data.get("affectedFiles") or [] if isinstance(p, str))
                    stage_conflicts.extend(c for c in res_data.get("conflicts") or [] if isinstance(c, dict))
                if isinstance(res_data, dict) and res_data.get("draftId"):
                    item["draftId"] = res_data.get("draftId")
                    item["draftVersionId"] = res_data.get("draftVersionId")
                    item["draftSaved"] = bool(res_data.get("draftSaved", True))
                    item["recoveryAvailable"] = bool(res_data.get("recoveryAvailable", True))
            ops_out.append(item)
        out = {
            "runId": token,
            "operations": ops_out,
        }
        # Include still-unmatched batches in the aggregate, not just successful
        # recoveries. The HTTP endpoint consumes these flattened fields.
        stage_states = {o["state"] for o in ops_out if o["tool"] == "project.commit_stage"}
        unresolved = bool(stage_states & {"sent", "unknown", "rolling_back", "undoing"})
        if unresolved or stage_states & {"partial", "rolled_back"}:
            final_stage_state = "unknown" if unresolved else ("partial" if "partial" in stage_states else "rolled_back")
            out.update(stageStatus=final_stage_state, retryable=unresolved,
                       affectedFiles=sorted(affected_files), conflicts=stage_conflicts)
        if stage_reconcile:
            out["stageReconcile"] = stage_reconcile
            if hasattr(j, "update_run_recovery"):
                other_states = {o["state"] for o in ops_out if o["tool"] != "project.commit_stage"}
                run_state = final_stage_state
                if other_states & {"sent", "unknown", "undoing"}:
                    run_state = "unknown"
                elif run_state == "rolled_back" and ("verified" in stage_states or other_states & {"verified", "partial"}):
                    run_state = "partial"
                j.update_run_recovery(
                    token,
                    deliverable={
                        "type": "stage_reconcile",
                        "status": final_stage_state,
                        "stageReconcile": stage_reconcile,
                        "projectId": project,
                        "sessionId": session,
                        "runId": token,
                    },
                    session=session,
                    project=project,
                    state=run_state,
                )
        if recovered_drafts:
            primary = recovered_drafts[0]
            out["recoveredDrafts"] = recovered_drafts
            out["deliverable"] = primary
            out["savedDraft"] = {
                "projectId": primary.get("projectId"),
                "taskId": primary.get("taskId"),
                "operationId": primary.get("operationId"),
                "draftId": primary.get("draftId"),
                "draftVersionId": primary.get("draftVersionId"),
            }
        return out


_UNSET = object()


_FILE_WRITE_TOOLS = frozenset(
    {
        "project.create",
        "project.patch",
        "project.replace_file",
        "project.commit_stage",
        "operation.recover",
    }
)


def _norm_rel_target(value: str) -> str:
    raw = str(value or "").strip().replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    return raw.lstrip("/")


def find_subsequent_ai_write_conflict(
    journal,
    project_id: str,
    session_id: str,
    source_run_id: str,
    source_op_id: str,
    target_path: str,
) -> dict | None:
    """Return the first later non-undone/ambiguous AI file write touching target_path, if any."""
    norm_target = _norm_rel_target(target_path)
    if not (journal and project_id and session_id and source_op_id and norm_target):
        return None
    connect_fn = getattr(journal, "connect", None)
    if not callable(connect_fn):
        return None
    try:
        with connect_fn() as conn:
            src_row = conn.execute(
                "SELECT op.id, op.run, op.sequence, op.rowid AS op_rowid, r.updated AS run_updated "
                "FROM agent_operations op JOIN agent_runs r ON r.run = op.run "
                "WHERE op.id=? AND r.project=? AND r.session=? LIMIT 1",
                (source_op_id, project_id, session_id),
            ).fetchone()
            if not src_row:
                return None
            src_updated = float(src_row["run_updated"] or 0.0)
            src_seq = int(src_row["sequence"] or 0)
            src_rowid = int(src_row["op_rowid"] or 0)
            rows = conn.execute(
                "SELECT op.id, op.run, op.tool, op.state, op.result, op.sequence, "
                "op.rowid AS op_rowid, r.updated AS run_updated "
                "FROM agent_operations op JOIN agent_runs r ON r.run = op.run "
                "WHERE r.project=? AND r.session=? AND op.id != ? "
                "AND op.tool IN ('project.create','project.patch','project.replace_file','project.commit_stage','operation.recover') "
                "AND op.state IN ('verified','partial','unknown','sent','undoing') "
                "ORDER BY r.updated ASC, op.sequence ASC, op.rowid ASC",
                (project_id, session_id, source_op_id),
            ).fetchall()
    except Exception:
        return None
    for row in rows:
        r_upd = float(row["run_updated"] or 0.0)
        r_seq = int(row["sequence"] or 0)
        r_rid = int(row["op_rowid"] or 0)
        is_same_run = str(row["run"] or "") == str(src_row["run"] or "")
        is_after = (r_seq, r_rid) > (src_seq, src_rowid) if is_same_run else (r_upd, r_rid) > (src_updated, src_rowid)
        if not is_after:
            continue
        try:
            res = json.loads(row["result"] or "{}")
        except (TypeError, ValueError):
            res = {}
        if not isinstance(res, dict):
            res = {}
        if row["tool"] == "operation.recover" and res.get("mutated") is False:
            continue
        touched: set[str] = set()
        raw_target = _norm_rel_target(str(res.get("target") or res.get("path") or ""))
        if raw_target:
            for part in raw_target.split(","):
                p = _norm_rel_target(part)
                if p:
                    touched.add(p)
        for ch in res.get("changes") or ():
            if isinstance(ch, dict) and ch.get("path"):
                touched.add(_norm_rel_target(str(ch["path"])))
        if norm_target in touched:
            return {
                "operationId": str(row["id"] or ""),
                "turnId": str(row["run"] or ""),
                "tool": str(row["tool"] or ""),
                "state": str(row["state"] or ""),
            }
    return None


def _parse_undo_args(operation_id, scope):
    op_provided = operation_id is not _UNSET
    if op_provided:
        if not isinstance(operation_id, str) or not operation_id.strip():
            raise ValueError("显式传入的 operationId 不能为空、null 或非字符串，已拒绝扩大为整轮撤销。")
        target_op_id = operation_id.strip()
    else:
        target_op_id = None

    if scope is _UNSET:
        norm_scope = None
    elif isinstance(scope, str):
        stripped_scope = scope.strip().lower()
        if stripped_scope not in ("turn", "operation"):
            raise ValueError(f"不支持的撤销范围：{scope!r}（仅支持 'turn' 或 'operation'）。")
        norm_scope = stripped_scope
    else:
        raise ValueError("显式传入的 scope 不能为 null 或非字符串（仅支持 'turn' 或 'operation'），已拒绝扩大为整轮撤销。")

    if norm_scope == "operation" and target_op_id is None:
        raise ValueError("单步撤销（scope=operation）必须指定 operationId，已拒绝扩大为整轮撤销。")
    if norm_scope == "turn" and op_provided:
        raise ValueError("整轮撤销（scope=turn）不能同时指定 operationId。")
    effective_scope = norm_scope or ("operation" if op_provided else "turn")
    return target_op_id, effective_scope


async def undo_in_lock(
    agent,
    project,
    session,
    token,
    *,
    operation_id=_UNSET,
    scope=_UNSET,
    current_run_id=None,
):
    """Execute scoped undo while caller already holds agent.write_lock."""
    from . import editors, project as files

    target_op_id, effective_scope = _parse_undo_args(operation_id, scope)
    is_current_run = bool(current_run_id and token == current_run_id)
    if is_current_run and effective_scope != "operation":
        raise ValueError("不能对正在运行的当前轮次执行整轮撤销，请改用单步撤销。")

    j = agent.journal
    ctx = _bound(
        agent,
        project,
        session,
        token,
        allow_current_run_id=current_run_id if effective_scope == "operation" else None,
    )
    current = ctx["context_ok"]
    undone = []
    undone_tools = []
    restored_files = []
    deleted_files: list[str] = []
    undone_asset_ids: list[str] = []
    undone_export_dirs: list[str] = []

    ops = j.writes(token)

    def _is_current_undo_self(op):
        return bool(is_current_run and op["tool"] == "operation.undo" and op["state"] == "sent")

    if any(
        op["state"] in ("unknown", "sent", "undoing") and not _is_current_undo_self(op)
        for op in ops
    ):
        raise ValueError("存在结果未确认的操作，请先核对现场。")

    def _op_result_dict(op_row):
        try:
            parsed = json.loads(op_row["result"] or "{}")
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _op_matches_alias(item_dict, op_id_val):
        return any(
            isinstance(item_dict.get(field), str) and item_dict.get(field).strip() == op_id_val
            for field in ("callId", "operationId")
        )

    candidates = []
    for op in ops:
        if op["tool"] == "operation.undo" or op["state"] not in ("verified", "partial"):
            continue
        item = _op_result_dict(op)
        key = item.get("undoToken")
        if not key:
            continue
        candidates.append((op, item, key))

    if effective_scope == "operation":
        # Resolve identity before filtering by state. Never redirect a replay
        # of an already undone operation to a still-live sibling.
        rows = [op for op in ops if op["tool"] != "operation.undo"]
        matches = [op for op in rows if op["id"] == target_op_id]
        if not matches:
            matches = [
                op for op in rows
                if op["state"] in ("verified", "partial", "undone")
                and (item := _op_result_dict(op)).get("undoToken")
                and (item["undoToken"] == target_op_id or _op_matches_alias(item, target_op_id))
            ]
        if len(matches) > 1:
            raise ValueError("操作标识匹配到多条可撤销记录或历史记录，存在歧义，未执行撤回。")
        if matches and matches[0]["state"] == "undone":
            raise ValueError("操作已撤回，无需重复撤回。")
        selected = [row for row in candidates if matches and row[0]["id"] == matches[0]["id"]]
        if len(selected) != 1:
            raise ValueError("未找到指定的可撤销单步操作或该操作已撤销。")
        target_op_id = selected[0][0]["id"]
        work_list = selected
    else:
        work_list = candidates

    def _persist_partial_undo() -> list[str]:
        rem_ops = [
            row_op
            for row_op in j.writes(token)
            if row_op["tool"] != "operation.undo"
            and row_op["state"] in ("verified", "partial", "unknown")
            and json.loads(row_op["result"] or "{}").get("undoToken")
        ]
        rem_ids = [row_op["id"] for row_op in rem_ops]
        if undone:
            if hasattr(j, "record_partial_undo"):
                j.record_partial_undo(token, undone_ids=set(undone), remaining_ids=rem_ids)
            if hasattr(j, "mark_task_undone"):
                j.mark_task_undone(session, project, token, call_ids=set(undone))
        return rem_ids

    prev_boundary_cb = ctx.get("_checkCommitBoundary")
    ctx["_checkCommitBoundary"] = lambda: check_write_commit_boundary(
        agent, ctx, target=target_op_id or token, effect="undo"
    )
    try:
        for op, item, key in work_list:
            boundary_err = ctx["_checkCommitBoundary"]()
            if boundary_err is not None:
                raise ValueError(boundary_err.get("summary") or "工程或会话已变化，停止撤销。")
            if not current():
                raise ValueError("工程已变化，停止撤销。")
            if op["tool"].startswith("scene."):
                from . import scene

                latest = await scene.bind(agent.studio_bridge)
                if not scene.studio_binding_compatible(ctx, latest):
                    raise ValueError("原实机工程或实例已切换。")
                fn, name = scene.invoke, "scene.undo"
            elif op["tool"].startswith("script."):
                from . import scene, scripts

                latest = await scene.bind(agent.studio_bridge)
                if not scene.studio_binding_compatible(ctx, latest):
                    raise ValueError("原实机工程或实例已切换。")
                fn, name = scripts.invoke, "script.undo"
            elif op["tool"].startswith("vfx."):
                from . import scene, vfx_entities

                latest = await scene.bind(agent.studio_bridge)
                if not scene.studio_binding_compatible(ctx, latest):
                    raise ValueError("原实机工程或实例已切换。")
                fn, name = vfx_entities.invoke, "vfx.undo"
            elif op["tool"].startswith("entity."):
                from . import scene, vfx_entities

                latest = await scene.bind(agent.studio_bridge)
                if not scene.studio_binding_compatible(ctx, latest):
                    raise ValueError("原实机工程或实例已切换。")
                fn, name = vfx_entities.invoke, "entity.undo"
            elif op["tool"].startswith("project.") or op["tool"] == "operation.recover":
                fn, name = files.invoke, "project.undo"
            elif op["tool"] == "archive.extract":
                from . import archive_commit

                fn, name = archive_commit.undo, "archive.undo"
            elif op["tool"] == "godot.patch_scene":
                from . import godot4

                fn, name = godot4.invoke, "godot.undo"
            elif op["tool"] in authz.SPRITE_WRITES or (isinstance(key, str) and key.startswith("spriteundo:")):
                from . import sprite2d

                fn, name = sprite2d.invoke, "sprite.undo"
            elif op["tool"] in authz.PROGRESS_WRITES or (isinstance(key, str) and key.startswith("progundo:")):
                from . import progress_tools

                fn, name = progress_tools.invoke, "progress.undo"
            elif op["tool"] in authz.SFX_WRITES or (isinstance(key, str) and key.startswith("sfxundo:")):
                from . import sfx2d

                fn, name = sfx2d.invoke, "sfx.undo"
            elif op["tool"] in ("mesh.generate", "material.patch"):
                from . import mesh as mesh_tools

                fn, name = mesh_tools.invoke, "mesh.undo"
            elif (
                op["tool"] in ("effect.create", "effect.patch_layer", "effect.timeline")
                or (isinstance(key, str) and key.startswith("effectundo:"))
            ):
                from . import effect as effect_tools

                fn, name = effect_tools.invoke, "effect.undo"
            else:
                fn, name = editors.invoke, "stage.undo"
            ctx["callId"] = uid("undo")
            j.mark(op["id"], "undoing")
            try:
                res = await fn(agent, name, {"undoToken": key}, ctx)
            except BaseException:
                j.mark(op["id"], "unknown")
                raise
            if not res.get("ok") or not res.get("verified"):
                j.mark(
                    op["id"],
                    "unknown" if res.get("status") == "unknown" or res.get("mutated") else op["state"],
                )
                remaining_ids = _persist_partial_undo()
                err_text = res.get("summary") or "撤销未确认"
                failed_target = item.get("target") or op["tool"]
                conflict_diag = None
                if op["tool"].startswith("project.") or op["tool"] == "operation.recover":
                    sub_conflict = find_subsequent_ai_write_conflict(
                        j, project, session, token, op["id"], str(item.get("target") or "")
                    )
                    raw_diag = res.get("conflictDiagnostics")
                    if isinstance(raw_diag, dict):
                        conflict_diag = dict(raw_diag)
                    else:
                        conflict_diag = files.diagnose_undo_conflict(
                            ctx,
                            key,
                            operation_id=op["id"],
                            scope=effective_scope,
                            subsequent_write_conflict=sub_conflict,
                        )
                    conflict_diag["operationId"] = str(op["id"] or "")
                    conflict_diag["scope"] = effective_scope
                    if sub_conflict and conflict_diag.get("partialRecoveryEligible"):
                        conflict_diag["partialRecoveryEligible"] = False
                        conflict_diag["cannotRecoverReason"] = "subsequent_ai_write_conflict"
                        conflict_diag["reason"] = "subsequent_ai_write_conflict"
                        conflict_diag["needsReread"] = True
                        conflict_diag["requiresUserConfirmation"] = False
                        conflict_diag["subsequentWriteConflict"] = {
                            "operationId": str(sub_conflict.get("operationId") or ""),
                            "tool": str(sub_conflict.get("tool") or ""),
                            "state": str(sub_conflict.get("state") or ""),
                        }
                        conflict_diag.pop("proposedDiffPreview", None)
                        conflict_diag.pop("suggestedNextAction", None)
                out_conflict = dict(
                    ok=False,
                    error=err_text,
                    summary=(
                        f"已撤回 {len(undone)} 项改动，但撤回「{failed_target}」时遇到冲突并已保留现场：{err_text}"
                        if undone
                        else err_text
                    ),
                    scope=effective_scope,
                    operationId=target_op_id,
                    failedOperationId=op["id"],
                    failedTarget=failed_target,
                    undone=undone,
                    undoneOperationIds=list(undone),
                    remainingOperationIds=remaining_ids,
                    partialUndo=bool(undone and remaining_ids),
                    remainingCount=len(remaining_ids),
                )
                if op["tool"] == "godot.patch_scene":
                    out_conflict["code"] = res.get("code")
                if conflict_diag is not None:
                    out_conflict["conflictDiagnostics"] = conflict_diag
                return out_conflict
            j.mark(op["id"], "undone")
            undone.append(op["id"])
            undone_tools.append(op["tool"])
            res_data = res.get("data") if isinstance(res.get("data"), dict) else {}
            if isinstance(res.get("readback"), dict):
                restored_files.append(
                    {
                        "operationId": op["id"],
                        "tool": op["tool"],
                        **dict(res["readback"]),
                    }
                )
            elif res.get("path"):
                restored_files.append(
                    {
                        "operationId": op["id"],
                        "tool": op["tool"],
                        "path": res.get("path"),
                        "version": res.get("version"),
                    }
                )
            for rf in res_data.get("restoredFiles") or ():
                if isinstance(rf, str) and rf.strip():
                    restored_files.append(
                        {
                            "operationId": op["id"],
                            "tool": op["tool"],
                            "path": rf.strip(),
                            "version": res_data.get("versionId"),
                        }
                    )
            for df in res_data.get("deletedFiles") or ():
                if isinstance(df, str) and df.strip() and df.strip() not in deleted_files:
                    deleted_files.append(df.strip())
            aid_val = str(res_data.get("assetId") or "").strip()
            if aid_val and aid_val not in undone_asset_ids:
                undone_asset_ids.append(aid_val)
            edir_val = str(res_data.get("exportDir") or "").strip()
            if edir_val and edir_val not in undone_export_dirs:
                undone_export_dirs.append(edir_val)
            j.event(token, "undone", dict(callId=op["id"], summary=res.get("summary")))
    except BaseException:
        _persist_partial_undo()
        raise
    finally:
        if prev_boundary_cb is None:
            ctx.pop("_checkCommitBoundary", None)
        else:
            ctx["_checkCommitBoundary"] = prev_boundary_cb

    if not undone:
        raise ValueError("没有可撤回的改动或已经撤回。")

    remaining_ops = [
        op
        for op in j.writes(token)
        if op["tool"] != "operation.undo"
        and op["state"] in ("verified", "partial")
        and json.loads(op["result"] or "{}").get("undoToken")
    ]
    remaining_ids = [op["id"] for op in remaining_ops]
    if is_current_run or (effective_scope == "operation" and remaining_ops):
        if hasattr(j, "record_partial_undo"):
            j.record_partial_undo(token, undone_ids=set(undone), remaining_ids=remaining_ids)
        if hasattr(j, "mark_task_undone"):
            j.mark_task_undone(session, project, token, call_ids=set(undone))
        if remaining_ops:
            summary_text = (
                f"已核对撤回单步改动（{', '.join(undone_tools)}），"
                f"其余 {len(remaining_ops)} 项改动与独立保存的草稿仍保留。"
            )
        else:
            summary_text = (
                f"已核对撤回单步改动（{', '.join(undone_tools)}）。独立保存的草稿仍保留。"
            )
        return dict(
            ok=True,
            scope=effective_scope,
            operationId=target_op_id,
            undone=undone,
            undoneOperationIds=list(undone),
            remainingOperationIds=remaining_ids,
            partialUndo=bool(remaining_ops),
            remainingCount=len(remaining_ops),
            **({"restoredFiles": restored_files} if restored_files else {}),
            **({"deletedFiles": deleted_files} if deleted_files else {}),
            **({"undoneAssetIds": undone_asset_ids} if undone_asset_ids else {}),
            **({"undoneExportDirs": undone_export_dirs} if undone_export_dirs else {}),
            summary=summary_text,
        )

    j.record_undo(token)
    if hasattr(j, "mark_task_undone"):
        j.mark_task_undone(session, project, token)
    return dict(
        ok=True,
        scope=effective_scope,
        operationId=target_op_id,
        undone=undone,
        undoneOperationIds=list(undone),
        remainingOperationIds=[],
        partialUndo=False,
        remainingCount=0,
        **({"restoredFiles": restored_files} if restored_files else {}),
        **({"deletedFiles": deleted_files} if deleted_files else {}),
        **({"undoneAssetIds": undone_asset_ids} if undone_asset_ids else {}),
        **({"undoneExportDirs": undone_export_dirs} if undone_export_dirs else {}),
        summary=f"已核对撤回 {len(undone)} 批改动。独立保存的草稿仍保留。",
    )


async def undo_map_in_lock(
    agent,
    ctx: dict,
    *,
    scope: str,
    item_object_id: str = "",
    batch_id: str | None = None,
    atmosphere_op_id: str | None = None,
) -> dict:
    """Controlled map single-item or atmosphere undo reusing MapEditorEngine safely."""
    from ..creator_workbench_tools import workbench_service
    from ...engines.map_editor import MapEditorEngine
    from pathlib import Path

    ctx_ok = ctx.get("context_ok")
    if callable(ctx_ok) and not ctx_ok():
        raise ValueError("目标工程或会话已改变，停止地图撤销。")
    boundary_cb = ctx.get("_checkCommitBoundary")
    if callable(boundary_cb):
        abort = boundary_cb()
        if abort is not None:
            raise ValueError(abort.get("summary") or "提交边界校验未通过，停止地图撤销。")
    pid = str(ctx.get("projectId") or "").strip()
    data_dir = Path(ctx["dataDir"]) if ctx.get("dataDir") else None
    if not pid or data_dir is None:
        raise ValueError("缺少工程或数据目录标识，无法执行地图撤销。")
    if not ctx.get("allowStudio", True) or not ctx.get("studioId"):
        raise ValueError("没有可写的实机目标，未执行地图撤销。")
    if ctx.get("studioEditBound") is False or ctx.get("studioMode", "Edit") != "Edit":
        raise ValueError("Studio 当前不在可编辑 Edit 模式，未执行地图撤销。")
    engine = workbench_service(MapEditorEngine, data_dir)
    bridge = getattr(agent, "studio_bridge", None)
    if bridge is None:
        raise ValueError("Studio 未连接，无法撤回地图实机物件或氛围。")
    if scope == "map_item":
        if not item_object_id:
            raise ValueError("地图单项撤销（scope='map_item'）必须指定 itemObjectId。")
        return await engine.undo_batch_item(
            bridge,
            item_object_id,
            batch_id=batch_id,
            project_id=pid,
            check_commit_boundary=boundary_cb if callable(boundary_cb) else ctx_ok,
        )
    if scope == "atmosphere":
        return await engine.undo_atmosphere_op(
            bridge,
            op_id=atmosphere_op_id,
            project_id=pid,
            check_commit_boundary=boundary_cb if callable(boundary_cb) else ctx_ok,
        )
    raise ValueError(f"不支持的地图撤销范围：{scope!r}。")


async def undo(agent, project, session, token, *, operation_id=_UNSET, scope=_UNSET):
    _parse_undo_args(operation_id, scope)
    async with agent.write_lock:
        return await undo_in_lock(
            agent,
            project,
            session,
            token,
            operation_id=operation_id,
            scope=scope,
        )
