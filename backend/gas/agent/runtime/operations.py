"""Controlled model-driven operation history inspection and undo (never exposes undoToken)."""

from __future__ import annotations

from typing import Any

SCHEMAS: dict[str, str] = {
    "operation.history": (
        "{limit?:number, undoableOnly?:boolean} list recent verified/undoable operations in this "
        "session and project with public operationId and turnId (never exposes internal undo tokens)."
    ),
    "operation.undo": (
        '{operationId?:string, turnId?:string, scope?:"operation"|"turn"|"map_item"|"atmosphere", '
        'itemObjectId?:string, batchId?:string, atmosphereOpId?:string} undo a specific verified '
        'operation (scope="operation" requires operationId), an entire prior turn (scope="turn" '
        'requires turnId), one object inside a map batch (scope="map_item" requires itemObjectId), '
        'or the last/specified atmosphere preset (scope="atmosphere") via host safety & conflict checks. '
        "If target is ambiguous, clarify with user first."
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
