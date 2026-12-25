"""Controlled model-driven operation history inspection and undo (never exposes undoToken)."""

from __future__ import annotations

from typing import Any

SCHEMAS: dict[str, str] = {
    "operation.history": (
        "{limit?:number, undoableOnly?:boolean} list recent verified/undoable operations in this "
        "session and project with public operationId and turnId (never exposes internal undo tokens)."
    ),
    "operation.undo": (
        '{operationId?:string, turnId?:string, scope?:"operation"|"turn"} undo a specific verified '
        'operation (scope="operation" requires operationId) or an entire prior turn (scope="turn" '
        "requires turnId) via host safety & conflict checks. If target is ambiguous, clarify with user first."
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


def _strip_tokens(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip_tokens(v) for k, v in value.items() if k != "undoToken"}
    if isinstance(value, list):
        return [_strip_tokens(v) for v in value]
    return value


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
        return {
            "ok": True,
            "verified": True,
            "mutated": False,
            "status": "verified",
            "effect": "read",
            "data": {
                "operations": items,
                "count": len(items),
                "undoableCount": undoable_count,
            },
            "summary": (
                f"已读取当前会话最近 {len(items)} 条操作记录（其中 {undoable_count} 条可撤回）。"
                if items
                else "当前会话没有符合条件的操作记录。"
            ),
        }

    # operation.undo
    unknown = sorted(set(args) - {"operationId", "turnId", "scope"})
    if unknown:
        return _reject(f"operation.undo 包含不支持的参数：{', '.join(unknown)}。")

    raw_op_id = args.get("operationId")
    raw_turn_id = args.get("turnId")
    raw_scope = args.get("scope")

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

    if raw_scope is None:
        scope = "turn" if (turn_id and not op_id) else "operation"
    elif isinstance(raw_scope, str) and raw_scope.strip().lower() in ("operation", "turn"):
        scope = raw_scope.strip().lower()
    else:
        return _reject("scope 仅支持 'operation' 或 'turn'。")

    if scope == "operation":
        if not op_id:
            return _reject(
                "单步撤回（scope='operation'）必须提供 operationId；请先调用 operation.history 确认目标或向用户澄清。",
                code="missing_operation_id",
            )
        found = journal.find_operation_for_undo(sid, pid, operation_id=op_id)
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
            "operation_id": op_id,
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
    return {
        "ok": False,
        "verified": False,
        "mutated": has_undone,
        "status": "partial" if has_undone else "rejected",
        "code": "undo_partial_conflict" if has_undone else "undo_conflict",
        "error": err_text,
        "target": target_label,
        "effect": "undo",
        "data": clean_res,
        "summary": str(clean_res.get("summary") or err_text),
    }
