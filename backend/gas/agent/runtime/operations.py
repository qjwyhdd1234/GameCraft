"""Controlled model-driven operation history inspection and undo (never exposes undoToken)."""

from __future__ import annotations

from collections import ChainMap
from typing import Any

SCHEMAS: dict[str, str] = {
    "operation.history": (
        "{limit?:number, undoableOnly?:boolean} list recent operations and committedPaths. "
        "Alternatively {operationId,path} reads one unchanged project.commit_stage member's bounded "
        "before-to-current diff and current version, for a selective edit without undoing the whole batch. "
        "Only in this "
        "session and project with public operationId and turnId (never exposes internal undo tokens)."
    ),
    "operation.undo": (
        '{operationId?:string, turnId?:string, scope?:"operation"|"turn"|"map_item"|"atmosphere", '
        'itemObjectId?:string, batchId?:string, atmosphereOpId?:string} undo a specific verified '
        'operation (scope="operation" requires operationId), an entire prior turn (scope="turn" '
        'requires turnId), one object inside a map batch (scope="map_item" requires itemObjectId), '
        'or the last/specified atmosphere preset (scope="atmosphere") via host safety & conflict checks. '
        "If target is ambiguous, clarify with user first. On manual-edit conflict returns structured conflictDiagnostics."
    ),
    "operation.recover": (
        '{mode:"preview"|"apply", operationId?:string, recoveryPlanId?:string} '
        "three-way safe partial recovery (X/Y/Z) for a single-file text project.patch whose direct "
        "operation.undo hit a manual-edit conflict. First call mode='preview' with operationId to "
        "verify non-overlapping edits and receive diffPreview plus a single-use recoveryPlanId "
        "(no file mutation). Present the diff to the user and obtain confirmation before calling "
        "mode='apply' with recoveryPlanId to write an independent undoable compensation operation "
        "preserving all manual edits byte-for-byte. Refuses overlapping edits, ambiguous locations, "
        "encoding/newline mismatches, missing files, legacy records without baseline, multi-file "
        "batches, subsequent AI write conflicts, stale previews, and cross-session/project calls."
    ),
}


def _reject(summary: str, *, data: dict[str, Any] | None = None, code: str = "rejected") -> dict[str, Any]:
    return {
        "ok": False,
        "verified": False,
        "mutated": False,
        "status": "rejected",
        "code": code,
        "error": summary,
        "data": data or {},
        "summary": summary,
    }


_HIDDEN_KEYS = frozenset({"undoToken", "_internalUndoToken", "candidateContent", "sourceUndoToken"})


_QUERY_SCOPE_CURRENT = "current_project_and_session"
_HISTORY_SCOPE_NOTE = "仅反映当前工程与当前会话授权范围内的操作记录，不推断整个工程未修改，也不涉及其他会话。"


def _inspect_current_session_history_scope(
    journal: Any,
    sid: str,
    pid: str,
    *,
    returned_count: int,
    limit: int,
    undoable_only: bool,
    fallback_undoable_count: int,
) -> tuple[bool, int]:
    """Compute exact (has_more, current_session_undoable_count) strictly inside (sid, pid).

    Never queries or reveals existence, counts, contents, or IDs of other sessions.
    """
    connect = getattr(journal, "connect", None)
    if not callable(connect):
        return False, fallback_undoable_count
    try:
        from .journal import Journal

        with connect() as conn:
            rows = conn.execute(
                "SELECT op.id, op.run, op.tool, op.state, op.result, op.sequence, "
                "r.state AS run_state, r.updated AS updated "
                "FROM agent_operations op "
                "JOIN agent_runs r ON r.run = op.run "
                "WHERE r.session=? AND r.project=?",
                (sid, pid),
            ).fetchall()
    except Exception:
        return False, fallback_undoable_count

    total_matching = 0
    total_undoable = 0
    for row in rows:
        pub = Journal._public_operation_row(row)
        is_undoable = bool(pub.get("undoable"))
        if is_undoable:
            total_undoable += 1
        if not undoable_only or is_undoable:
            total_matching += 1
    has_more = total_matching > returned_count
    if not undoable_only and returned_count == limit and total_matching <= limit:
        has_more = False
    return has_more, total_undoable


def _strip_tokens(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip_tokens(v) for k, v in value.items() if k not in _HIDDEN_KEYS}
    if isinstance(value, list):
        return [_strip_tokens(v) for v in value]
    return value


def _build_project_op_ctx(agent: Any, sid: str, pid: str, ctx: dict[str, Any]) -> ChainMap[str, Any] | None:
    from pathlib import Path
    from .contracts import digest

    cfg_store = getattr(agent, "config_store", None)
    db = getattr(agent, "db", None)
    if not (cfg_store and db):
        return None
    active = cfg_store.get_project(pid)
    if not active or not active.get("root"):
        return None
    root_path = Path(active["root"]).resolve()
    data_dir = Path(ctx["dataDir"]).resolve() if ctx.get("dataDir") else db.path.parent.resolve()
    active_digest = digest(active)
    parent_ctx_ok = ctx.get("context_ok")

    def _current() -> bool:
        if callable(parent_ctx_ok) and not parent_ctx_ok():
            return False
        s = db.get_session(sid)
        return bool(
            s
            and s["project_id"] == pid
            and cfg_store.load().get("activeProjectId") == pid
            and cfg_store.get_project(pid) == active
            and digest(active) == active_digest
            and getattr(agent, "get_active_session", lambda: None)() in (None, "", sid)
        )

    # Pin the project binding, but keep the caller's permissions live while
    # waiting for the write lock and through the final commit boundary.
    out = ChainMap({}, ctx)
    out["projectId"] = pid
    out["sessionId"] = sid
    out["root"] = root_path
    out["dataDir"] = data_dir
    out["engineKind"] = active.get("engineKind") or active.get("engine_kind") or active.get("kind") or "roblox"
    out["context_ok"] = _current
    return out


def _lookup_internal_undo_token(journal: Any, turn_id: str, op_id: str) -> str:
    import json

    for row in journal.writes(turn_id):
        if row.get("id") != op_id:
            continue
        try:
            parsed = json.loads(row.get("result") or "{}")
        except (TypeError, ValueError):
            return ""
        tok = parsed.get("undoToken") if isinstance(parsed, dict) else ""
        return tok if isinstance(tok, str) and tok.startswith("project_") else ""
    return ""


def _find_current_turn_verified_write(
    journal: Any,
    run_id: str,
    target_path: str,
    current_version: str,
    expected_batch_after_version: str = "",
) -> dict[str, str] | None:
    """Return matching verified write metadata if the current turn wrote target_path to current_version."""
    import json
    from .contracts import normalize_target

    if not run_id or not target_path or not current_version:
        return None
    writes_fn = getattr(journal, "writes", None)
    if not callable(writes_fn):
        return None
    norm_target = normalize_target(target_path)
    if not norm_target:
        return None
    if expected_batch_after_version and current_version == expected_batch_after_version:
        return None
    try:
        rows = writes_fn(run_id)
    except Exception:
        return None
    for row in reversed(list(rows or ())):
        if not isinstance(row, dict) or row.get("state") != "verified":
            continue
        try:
            parsed = json.loads(row.get("result") or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(parsed, dict):
            continue
        if parsed.get("ok") is not True or parsed.get("verified") is not True or parsed.get("mutated") is not True:
            continue
        tool_name = str(row.get("tool") or "").strip()
        if tool_name == "project.commit_stage":
            changes = parsed.get("changes")
            if not isinstance(changes, list):
                continue
            for ch in changes:
                if not isinstance(ch, dict):
                    continue
                if ch.get("committed") is False or ch.get("verified") is False or ch.get("ok") is False:
                    continue
                ch_status = str(ch.get("status") or "").strip().lower()
                if ch_status and ch_status not in ("committed", "verified", "completed"):
                    continue
                if normalize_target(ch.get("path") or "") != norm_target:
                    continue
                ch_ver = str(ch.get("version") or ch.get("afterVersion") or "").strip()
                if ch_ver and ch_ver == current_version:
                    return {
                        "operationId": str(row.get("id") or ""),
                        "tool": tool_name,
                        "baseVersion": str(ch.get("beforeVersion") or ch.get("baseVersion") or ""),
                        "version": ch_ver,
                    }
        else:
            row_target = normalize_target(parsed.get("target") or parsed.get("path") or "")
            if row_target != norm_target:
                continue
            row_ver = str(parsed.get("version") or parsed.get("versionId") or parsed.get("afterVersion") or "").strip()
            if row_ver and row_ver == current_version:
                return {
                    "operationId": str(row.get("id") or ""),
                    "tool": tool_name,
                    "baseVersion": str(parsed.get("baseVersion") or parsed.get("beforeVersion") or ""),
                    "version": row_ver,
                }
    return None


async def _invoke_recover(agent: Any, args: dict[str, Any], ctx: dict[str, Any], sid: str, pid: str) -> dict[str, Any]:
    from . import authz, project as files, transactions
    from .contracts import uid

    if ctx.get("worker"):
        return _reject("后台工作任务无权执行局部恢复。", code="worker_forbidden")

    unknown = sorted(set(args) - {"mode", "operationId", "recoveryPlanId"})
    if unknown:
        return _reject(f"operation.recover 包含不支持的参数：{', '.join(unknown)}。", code="invalid_arguments")
    if any(value is None for value in args.values()):
        return _reject("operation.recover 参数不能为 null。", code="invalid_arguments")

    raw_mode = args.get("mode")
    if not isinstance(raw_mode, str) or raw_mode.strip().lower() not in ("preview", "apply"):
        return _reject("mode 必须为 'preview' 或 'apply'。", code="invalid_arguments")
    mode = raw_mode.strip().lower()

    raw_op_id = args.get("operationId")
    op_id = ""
    if raw_op_id is not None:
        if not isinstance(raw_op_id, str) or not raw_op_id.strip():
            return _reject("operationId 必须为非空字符串。", code="invalid_arguments")
        op_id = raw_op_id.strip()

    raw_plan_id = args.get("recoveryPlanId")
    plan_id = ""
    if raw_plan_id is not None:
        if not isinstance(raw_plan_id, str) or not raw_plan_id.strip():
            return _reject("recoveryPlanId 必须为非空字符串。", code="invalid_arguments")
        plan_id = raw_plan_id.strip()

    op_ctx = _build_project_op_ctx(agent, sid, pid, ctx)
    if op_ctx is None:
        return _reject("当前工程上下文不可用，未执行局部恢复。", code="context_unavailable")
    if not op_ctx["context_ok"]():
        return _reject("工程或会话已变化，未执行局部恢复。", code="context_changed")

    journal = agent.journal
    if mode == "preview":
        if not op_id:
            return _reject("mode='preview' 必须提供 operationId。", code="missing_operation_id")
        if plan_id:
            return _reject("mode='preview' 不能同时传入 recoveryPlanId。", code="conflicting_arguments")
        found = journal.find_operation_for_undo(sid, pid, operation_id=op_id)
        if found and found.get("ambiguous"):
            return _reject("操作标识不唯一，请先调用 operation.history 核对。", code="ambiguous_operation")
        if not found:
            return _reject(f"未找到当前会话与工程下的操作 {op_id}，未生成恢复预览。", code="operation_not_found")
        if not found.get("undoable"):
            return _reject(
                f"操作 {found['operationId']} 当前无可用恢复基线（状态：{found.get('state')}）。",
                code="not_undoable",
                data={"operation": _strip_tokens(found)},
            )
        undo_token = _lookup_internal_undo_token(journal, found["turnId"], found["operationId"])
        if not undo_token:
            return _reject(
                "仅支持存在受保护本地事务记录的单文件文本补丁（project.patch）局部恢复。",
                code="non_single_text_patch",
            )
        sub_conflict = transactions.find_subsequent_ai_write_conflict(
            journal, pid, sid, found["turnId"], found["operationId"], str(found.get("target") or "")
        )
        res = files.preview_partial_recovery(
            op_ctx,
            undo_token,
            operation_id=found["operationId"],
            subsequent_write_conflict=sub_conflict,
        )
        clean = _strip_tokens(res)
        if clean.get("ok") is True:
            return {
                "ok": True,
                "verified": True,
                "mutated": False,
                "status": "verified",
                "effect": "read",
                "target": str(clean.get("target") or found.get("target") or op_id),
                "data": clean,
                "summary": str(clean.get("summary") or "已生成局部恢复预览。"),
            }
        diag = clean.get("conflictDiagnostics")
        out = {
            "ok": False,
            "verified": False,
            "mutated": False,
            "status": "rejected",
            "code": str(clean.get("code") or "recovery_not_eligible"),
            "error": str(clean.get("summary") or "无法安全执行局部恢复。"),
            "target": str(clean.get("target") or found.get("target") or op_id),
            "effect": "read",
            "data": clean,
            "summary": str(clean.get("summary") or "无法安全执行局部恢复。"),
        }
        if isinstance(diag, dict):
            out["conflictDiagnostics"] = diag
        return out

    # mode == "apply"
    if authz.is_read_only(ctx) or ctx.get("readOnly") is True:
        return _reject("当前为只读模式，禁止应用局部恢复。", code="read_only")
    if not plan_id:
        return _reject("mode='apply' 必须提供 preview 签发的 recoveryPlanId。", code="missing_recovery_plan_id")
    op_ctx["runId"] = op_ctx.get("runId") or uid("run")
    op_ctx["callId"] = op_ctx.get("callId") or uid("recover")

    def _check_subsequent(path: str, source_op_id: str) -> dict | None:
        lookup_id = source_op_id or op_id
        if not lookup_id:
            return None
        found_src = journal.find_operation_for_undo(sid, pid, operation_id=lookup_id)
        if not found_src or found_src.get("ambiguous"):
            return None
        return transactions.find_subsequent_ai_write_conflict(
            journal, pid, sid, found_src["turnId"], found_src["operationId"], path
        )

    async def _do_apply() -> dict[str, Any]:
        return files.apply_partial_recovery(
            op_ctx,
            plan_id,
            expected_operation_id=op_id,
            check_subsequent_conflict=_check_subsequent,
        )

    if ctx.get("_writeLockHeld"):
        res = await _do_apply()
    else:
        write_lock = getattr(agent, "write_lock", None)
        if write_lock is not None:
            async with write_lock:
                res = await _do_apply()
        else:
            res = await _do_apply()

    allow_internal = bool(ctx.get("_allowInternalUndoToken"))
    internal_tok = res.get("_internalUndoToken") if (allow_internal and isinstance(res, dict)) else None
    clean = _strip_tokens(res if isinstance(res, dict) else {})
    if clean.get("ok") is True:
        out = {
            "ok": True,
            "verified": True,
            "mutated": bool(clean.get("mutated")),
            "status": "verified",
            "target": str(clean.get("target") or op_id or plan_id),
            "effect": "patch",
            "data": clean,
            "summary": str(clean.get("summary") or "已完成局部恢复。"),
        }
        if isinstance(clean.get("changedLines"), str):
            out["changedLines"] = clean["changedLines"]
        if isinstance(clean.get("compensatesOperationId"), str) and clean["compensatesOperationId"]:
            out["compensatesOperationId"] = clean["compensatesOperationId"]
        if isinstance(clean.get("recoveryPlanId"), str) and clean["recoveryPlanId"]:
            out["recoveryPlanId"] = clean["recoveryPlanId"]
        if isinstance(internal_tok, str) and internal_tok.startswith("project_") and clean.get("mutated") is True:
            out["_internalUndoToken"] = internal_tok
        return out
    return {
        "ok": False,
        "verified": False,
        "mutated": bool(clean.get("mutated")),
        "status": str(clean.get("status") or "rejected"),
        "code": str(clean.get("code") or "recovery_apply_rejected"),
        "error": str(clean.get("summary") or "局部恢复写入被拒绝。"),
        "target": str(clean.get("target") or op_id or plan_id),
        "effect": "patch",
        "data": clean,
        "summary": str(clean.get("summary") or "局部恢复写入被拒绝。"),
    }


async def recover_from_ui(agent: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """Use the original run binding and the same write transaction as the agent."""
    from . import delivery, tools, transactions
    from .contracts import Decision, digest, uid

    mode = payload.get("mode")
    expected = {"projectId", "sessionId", "operationId", "mode"}
    if mode == "apply":
        expected.update(("recoveryPlanId", "confirmed"))
        if payload.get("confirmed") is not True:
            return _reject("请先预览差异并明确确认。", code="confirmation_required")
    if (mode not in ("preview", "apply") or set(payload) != expected or
            any(not isinstance(payload[k], str) or not payload[k].strip()
                or payload[k] != payload[k].strip() for k in expected - {"confirmed"})):
        return _reject("恢复请求的字段无效。", code="invalid_arguments")

    sid, pid, op_id = payload["sessionId"], payload["projectId"], payload["operationId"]
    journal = agent.journal
    source = journal.find_operation_for_undo(sid, pid, operation_id=op_id)
    if (not source or source.get("operationId") != op_id or not source.get("undoable")
            or source.get("tool") != "project.patch"):
        return _reject("当前会话没有对应的可恢复补丁。", code="operation_not_found")
    try:
        ctx = transactions._bound(agent, pid, sid, source["turnId"])
    except (ValueError, KeyError, RuntimeError):
        return _reject("当前工程或会话已变化。", code="scope_mismatch")

    check = ctx["context_ok"]
    ctx["context_ok"] = lambda: check() and sid not in agent.running
    if not ctx["context_ok"]():
        return _reject("请等待当前任务结束，再核对文件。", code="busy")
    args = {"mode": mode, "operationId": op_id}
    if mode == "preview":
        result = await invoke(agent, "operation.recover", args, ctx)
        if not result.get("ok"):
            return result
        data = result["data"]
        return {"ok": True, "verified": True, "mutated": False,
                **{k: data[k] for k in ("sourceOperationId", "target", "recoveryPlanId",
                                        "diffPreview", "preservedManualEdits", "revertedLineRange",
                                        "expiresAt", "requiresUserConfirmation")}}

    args["recoveryPlanId"] = payload["recoveryPlanId"]
    scope = {"projectBinding": digest(agent.config_store.get_project(pid)), "studio": {},
             "worker": False, "source": "user_recovery"}
    rid, _ = journal.accept(sid, pid, uid("request"), digest(args), scope)
    ctx.update(runId=rid, turnId=rid, operationId=uid("op"), mode="agent", worker=False)
    try:
        result = await transactions.execute(
            agent, ctx, Decision(kind="call", tool="operation.recover", args=args, message=""),
            tools.registry(ctx), 1,
        )
        if not (result.get("ok") and result.get("verified") and result.get("mutated")):
            clean = _strip_tokens(result)
            if clean.get("ok"):
                clean = _reject("该计划已处理，没有重复修改文件。", code="already_applied")
            journal.finish(rid, "unknown" if result.get("mutated") else "rejected", clean)
            return clean
        ctx["recoverySource"] = {"operationId": op_id, "turnId": source["turnId"], "target": result["target"]}
        text = "已局部恢复 " + str(result["target"]) + "，保留了其他修改。"
        ctx["hostReceipts"] = [dict(tool="operation.recover", callId=ctx["callId"],
                                    target=result["target"], effect="patch", summary=text)]
        delivered = delivery.finish(agent, ctx, "completed", text, [], {}, None,
                                    exit_kind="finish", outcome="completed", model_authored=False)
        return {**{k: delivered[k] for k in ("ok", "status", "mutated", "systemMessage", "operationReceipt")},
                "verified": True, "compensatesOperationId": op_id}
    except BaseException:
        journal.finish(rid, "unknown", {"ok": False, "status": "unknown", "runId": rid})
        raise


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if name not in SCHEMAS or not isinstance(args, dict):
        return _reject("未知操作管理工具或无效参数。")
    journal = getattr(agent, "journal", None)
    if not journal:
        return _reject("操作日志不可用。")
    sid = str(ctx.get("sessionId") or "").strip()
    pid = str(ctx.get("projectId") or "").strip()
    if not sid or not pid:
        return _reject("缺少会话或工程标识。")

    if name == "operation.history":
        if "operationId" in args or "path" in args:
            if set(args) != {"operationId", "path"} or not all(
                isinstance(x, str) and x.strip() for x in args.values()
            ):
                return _reject("请单独提供 operationId 和 path。", code="invalid_arguments")
            from . import project as files
            found = journal.find_operation_for_undo(sid, pid, operation_id=args["operationId"])
            op_ctx = _build_project_op_ctx(agent, sid, pid, ctx)
            if (not op_ctx or ctx.get("worker") or not found or not found.get("undoable")
                    or found.get("tool") != "project.commit_stage" or found.get("state") != "verified"
                    or found.get("operationId") != args["operationId"]):
                return _reject("当前会话没有可核验的批量提交。", code="batch_unavailable")
            token = _lookup_internal_undo_token(journal, found["turnId"], found["operationId"])
            detail = (
                files.verified_batch_diff_detail(op_ctx, token, args["path"])
                if token
                else {"ok": False, "code": "batch_diff_unavailable", "staleBatchQuery": False, "diff": None}
            )
            if not detail.get("ok"):
                if detail.get("staleBatchQuery") is True:
                    expected_ver = str(detail.get("expectedBatchAfterVersion") or "")
                    current_ver = str(detail.get("currentVersion") or "")
                    run_id = str(ctx.get("runId") or "").strip()
                    matched_write = _find_current_turn_verified_write(
                        journal,
                        run_id,
                        args["path"],
                        current_ver,
                        expected_batch_after_version=expected_ver,
                    )
                    if matched_write is not None:
                        error_code = "STALE_BATCH_AFTER_LOCAL_WRITE"
                        needs_reverify = False
                        summary_msg = (
                            f"旧批次差异仅适用于本次写入前的历史版本（{expected_ver or 'unknown'}）；"
                            f"本轮已核验写入 {matched_write['operationId']} 将 {args['path']} 更新为当前版本 "
                            f"{current_ver}，因此已拒绝复用旧批次差异。若需查看最新内容请直接读取当前文件；"
                            "仅因该过期历史查询无需重复核验。"
                        )
                    else:
                        error_code = "STALE_BATCH_VERSION_MISMATCH"
                        needs_reverify = True
                        summary_msg = (
                            f"旧批次差异仅适用于历史版本（{expected_ver or 'unknown'}），"
                            f"当前文件 {args['path']} 已变更为 {current_ver or 'unknown'}（本轮无匹配的已核验本地写入）。"
                            "已拒绝复用旧批次差异，请直接读取当前文件重新核验。"
                        )
                    stale_meta: dict[str, Any] = {
                        "queryScope": _QUERY_SCOPE_CURRENT,
                        "path": args["path"],
                        "operationId": args["operationId"],
                        "staleBatchQuery": True,
                        "errorCode": error_code,
                        "staleReason": "superseded_by_newer_version",
                        "expectedBatchAfterVersion": expected_ver,
                        "currentVersion": current_ver,
                        "applicableScope": "historical_batch_pre_current_write",
                        "needsReverify": needs_reverify,
                    }
                    if matched_write is not None:
                        stale_meta["supersededByOperationId"] = matched_write["operationId"]
                        stale_meta["supersededByBaseVersion"] = matched_write["baseVersion"]
                        stale_meta["supersededByVersion"] = matched_write["version"]
                    return {
                        "ok": False,
                        "verified": False,
                        "mutated": False,
                        "status": "rejected",
                        "effect": "read",
                        "target": args["path"],
                        "code": "batch_diff_stale",
                        "errorCode": error_code,
                        "staleBatchQuery": True,
                        "staleReason": "superseded_by_newer_version",
                        "expectedBatchAfterVersion": expected_ver,
                        "currentVersion": current_ver,
                        "applicableScope": "historical_batch_pre_current_write",
                        "needsReverify": needs_reverify,
                        "error": summary_msg,
                        "summary": summary_msg,
                        "data": stale_meta,
                    }
                return {
                    **_reject(
                        "无法安全读取差异，文件可能已变更或不在该批次中。请核对当前文件。",
                        data={"queryScope": _QUERY_SCOPE_CURRENT, "staleBatchQuery": False},
                        code="batch_diff_unavailable",
                    ),
                    "effect": "read",
                    "target": args["path"],
                    "errorCode": "batch_diff_unavailable",
                    "staleBatchQuery": False,
                }
            delta = detail["diff"]
            return {"ok": True, "verified": True, "mutated": False, "status": "verified",
                    "effect": "read", "target": args["path"], "resultState": "non_empty",
                    "data": {**delta, "queryScope": _QUERY_SCOPE_CURRENT, "resultState": "non_empty"},
                    "summary": "已核实提交前（-）到当前版本（+）的差异。整批撤回会同时影响其他文件。"}
        unknown = sorted(set(args) - {"limit", "undoableOnly"})
        if unknown:
            return _reject(f"operation.history 包含不支持的参数：{', '.join(unknown)}。")
        raw_limit = args.get("limit", 20)
        if isinstance(raw_limit, bool) or not isinstance(raw_limit, int) or not 1 <= raw_limit <= 50:
            return _reject("limit 必须为 1 到 50 之间的整数。")
        undoable_only = args.get("undoableOnly", False)
        if type(undoable_only) is not bool:
            return _reject("undoableOnly 必须为布尔值。")
        items = _strip_tokens(
            journal.list_recent_operations(sid, pid, limit=raw_limit, undoable_only=undoable_only)
        )
        undoable_count = sum(1 for item in items if isinstance(item, dict) and item.get("undoable"))
        has_more, current_session_undoable_count = _inspect_current_session_history_scope(
            journal,
            sid,
            pid,
            returned_count=len(items),
            limit=raw_limit,
            undoable_only=undoable_only,
            fallback_undoable_count=undoable_count,
        )
        scope_exhausted = not has_more
        if items:
            result_state = "non_empty"
            summary = (
                f"已读取当前会话最近 {len(items)} 条操作记录"
                f"（其中 {undoable_count} 条可撤回"
                f"{'，还有更多记录' if has_more else ''}；仅反映当前会话授权范围，不推断整个工程未修改）。"
            )
        elif scope_exhausted:
            result_state = "empty_authorized_scope"
            summary = (
                "在本会话的当前授权查询范围内未找到可撤回的操作记录（仅反映当前会话授权范围，不推断整个工程未修改）。"
                if undoable_only
                else "在本会话的当前授权查询范围内未找到符合条件的操作记录（仅反映当前会话授权范围，不推断整个工程未修改）。"
            )
        else:
            result_state = "empty_page"
            summary = "当前查询页未返回操作记录，本会话授权范围内仍有更多记录可扩大 limit 核对（仅反映当前会话授权范围，不推断整个工程未修改）。"
        return {
            "ok": True,
            "verified": True,
            "mutated": False,
            "status": "verified",
            "effect": "read",
            "resultState": result_state,
            "data": {
                "operations": items,
                "count": len(items),
                "undoableCount": undoable_count,
                "queryScope": _QUERY_SCOPE_CURRENT,
                "filterApplied": {"undoableOnly": undoable_only, "limit": raw_limit},
                "hasMore": has_more,
                "scopeExhausted": scope_exhausted,
                "resultState": result_state,
                "currentSessionUndoableCount": current_session_undoable_count,
                "scopeNote": _HISTORY_SCOPE_NOTE,
            },
            "summary": summary,
        }

    if name == "operation.recover":
        return await _invoke_recover(agent, args, ctx, sid, pid)

    # operation.undo
    unknown = sorted(set(args) - {"operationId", "turnId", "scope", "itemObjectId", "batchId", "atmosphereOpId"})
    if unknown:
        return _reject(f"operation.undo 包含不支持的参数：{', '.join(unknown)}。")

    # Distinguish omitted optional selectors from malformed explicit nulls.
    if any(value is None for value in args.values()):
        return _reject("撤回参数不能为 null，请明确操作范围和目标。", code="invalid_undo_selector")
    raw_op_id = args.get("operationId")
    raw_turn_id = args.get("turnId")
    raw_scope = args.get("scope")
    raw_item_oid = args.get("itemObjectId")
    raw_batch_id = args.get("batchId")
    raw_atmo_id = args.get("atmosphereOpId")

    op_id = ""
    if raw_op_id is not None:
        if not isinstance(raw_op_id, str) or not raw_op_id.strip():
            return _reject("operationId 必须为非空字符串。请先调用 operation.history 核对或向用户澄清。")
        op_id = raw_op_id.strip()

    turn_id = ""
    if raw_turn_id is not None:
        if not isinstance(raw_turn_id, str) or not raw_turn_id.strip():
            return _reject("turnId 必须为非空字符串。请先调用 operation.history 核对或向用户澄清。")
        turn_id = raw_turn_id.strip()

    item_oid = ""
    if raw_item_oid is not None:
        if not isinstance(raw_item_oid, str) or not raw_item_oid.strip():
            return _reject("itemObjectId 必须为非空字符串。")
        item_oid = raw_item_oid.strip()

    batch_id = ""
    if raw_batch_id is not None:
        if not isinstance(raw_batch_id, str) or not raw_batch_id.strip():
            return _reject("batchId 必须为非空字符串。")
        batch_id = raw_batch_id.strip()

    atmo_id = ""
    if raw_atmo_id is not None:
        if not isinstance(raw_atmo_id, str) or not raw_atmo_id.strip():
            return _reject("atmosphereOpId 必须为非空字符串。")
        atmo_id = raw_atmo_id.strip()

    if raw_scope is None:
        if item_oid:
            scope = "map_item"
        elif atmo_id:
            scope = "atmosphere"
        else:
            scope = "turn" if (turn_id and not op_id) else "operation"
    elif isinstance(raw_scope, str) and raw_scope.strip().lower() in ("operation", "turn", "map_item", "atmosphere"):
        scope = raw_scope.strip().lower()
    else:
        return _reject("scope 仅支持 'operation'、'turn'、'map_item' 或 'atmosphere'。")

    allowed_selectors = {
        "turn": {"turnId"},
        "operation": {"operationId", "turnId"},
        "map_item": {"itemObjectId", "batchId"},
        "atmosphere": {"atmosphereOpId"},
    }
    if set(args) - {"scope"} - allowed_selectors[scope]:
        return _reject("撤回范围与目标参数不匹配。", code="conflicting_scope")

    if scope in ("map_item", "atmosphere"):
        if scope == "map_item" and (not ctx.get("studioId") or not ctx.get("allowStudio", True)):
            return _reject("没有可写的实机目标，未执行地图撤回。", code="studio_unavailable")
        from . import transactions

        try:
            res = await transactions.undo_map_in_lock(
                agent,
                ctx,
                scope=scope,
                item_object_id=item_oid,
                batch_id=batch_id or None,
                atmosphere_op_id=atmo_id or None,
            )
        except ValueError as exc:
            return _reject(str(exc), code="undo_rejected", data={"scope": scope})
        clean_res = _strip_tokens(res if isinstance(res, dict) else {})
        target_label = item_oid or atmo_id or scope
        if clean_res.get("ok") is True:
            return {
                "ok": True,
                "verified": True,
                "mutated": clean_res.get("status") not in ("already_undone",),
                "status": "verified",
                "target": target_label,
                "effect": "undo",
                "data": clean_res,
                "summary": str(clean_res.get("summary") or f"已核对撤回 {target_label}。"),
            }
        err_text = str(clean_res.get("error") or clean_res.get("summary") or "地图撤回未确认或存在冲突。")
        return {
            "ok": False,
            "verified": False,
            "mutated": False,
            "status": "rejected",
            "code": str(clean_res.get("status") or "undo_conflict"),
            "error": err_text,
            "target": target_label,
            "effect": "undo",
            "data": clean_res,
            "summary": err_text,
        }

    if scope == "operation":
        if not op_id:
            return _reject(
                "单步撤回（scope='operation'）必须提供 operationId；请先调用 operation.history 确认目标或向用户澄清。",
                code="missing_operation_id",
            )
        found = journal.find_operation_for_undo(sid, pid, operation_id=op_id, turn_id=turn_id)
        if found and found.get("ambiguous"):
            return _reject("操作标识不唯一，请用 operation.history 核对。", code="ambiguous_operation")
        if not found:
            return _reject(
                f"未找到当前会话与工程下的操作 {op_id}，未执行撤回。",
                code="operation_not_found",
            )
        if turn_id and found["turnId"] != turn_id:
            return _reject(
                f"操作 {op_id} 不属于指定轮次 {turn_id}，已拒绝撤回。",
                code="turn_mismatch",
            )
        if not found.get("undoable"):
            return _reject(
                f"操作 {op_id}（{found.get('target') or found.get('tool')}）当前不可撤回（状态：{found.get('state')}）。",
                code="not_undoable",
                data={"operation": found},
            )
        resolved_turn_id = found["turnId"]
        undo_kwargs: dict[str, Any] = {
            "operation_id": found["operationId"],
            "scope": "operation",
            "current_run_id": ctx.get("runId"),
        }
        target_label = found.get("target") or op_id
    else:
        if not turn_id:
            return _reject(
                "整轮撤回（scope='turn'）必须提供 turnId；请先调用 operation.history 确认目标或向用户澄清。",
                code="missing_turn_id",
            )
        if op_id:
            return _reject(
                "整轮撤回（scope='turn'）不能同时指定 operationId。",
                code="conflicting_scope",
            )
        found = journal.find_operation_for_undo(sid, pid, turn_id=turn_id)
        if not found:
            return _reject(
                f"未找到当前会话与工程下的轮次 {turn_id}，未执行撤回。",
                code="turn_not_found",
            )
        if not found.get("undoableCount"):
            return _reject(
                f"轮次 {turn_id} 当前没有可撤回的操作（状态：{found.get('runState')}）。",
                code="not_undoable",
                data={"turn": found},
            )
        resolved_turn_id = found["turnId"]
        undo_kwargs = {
            "scope": "turn",
            "current_run_id": ctx.get("runId"),
        }
        target_label = turn_id

    from . import transactions

    try:
        res = await transactions.undo_in_lock(agent, pid, sid, resolved_turn_id, **undo_kwargs)
    except ValueError as exc:
        return _reject(str(exc), code="undo_rejected", data={"target": target_label, "scope": scope})

    clean_res = _strip_tokens(res if isinstance(res, dict) else {})
    undone_list = list(clean_res.get("undoneOperationIds") or clean_res.get("undone") or [])
    if clean_res.get("ok") is True:
        return {
            "ok": True,
            "verified": True,
            "mutated": True,
            "status": "verified",
            "target": target_label,
            "effect": "undo",
            "data": clean_res,
            "summary": str(clean_res.get("summary") or f"已核对撤回 {target_label}。"),
        }
    err_text = str(clean_res.get("error") or clean_res.get("summary") or "撤回未确认或存在冲突。")
    has_undone = bool(undone_list)
    conflict_diag = clean_res.get("conflictDiagnostics")
    summary_text = str(clean_res.get("summary") or err_text)
    if isinstance(conflict_diag, dict):
        if conflict_diag.get("partialRecoveryEligible"):
            summary_text = (
                f"{summary_text}（检测到不重叠人工修改，可先调用 operation.recover(mode='preview', "
                f"operationId='{conflict_diag.get('operationId') or target_label}') 预览差异并请求用户确认。）"
            )
        elif conflict_diag.get("cannotRecoverReason"):
            summary_text = (
                f"{summary_text}（不可自动局部恢复原因：{conflict_diag['cannotRecoverReason']}，已保留当前文件。）"
            )
    out = {
        "ok": False,
        "verified": False,
        "mutated": has_undone,
        "status": "partial" if has_undone else "rejected",
        "code": "undo_partial_conflict" if has_undone else "undo_conflict",
        "error": err_text,
        "target": target_label,
        "effect": "undo",
        "data": clean_res,
        "summary": summary_text,
    }
    if isinstance(conflict_diag, dict):
        out["conflictDiagnostics"] = conflict_diag
    return out
