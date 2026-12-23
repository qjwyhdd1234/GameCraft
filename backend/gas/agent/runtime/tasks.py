"""Host-scoped task management tools for explicit model-driven task switching and revision."""

from __future__ import annotations

from typing import Any

SCHEMAS: dict[str, str] = {
    "task.inspect": "{taskId?:string} read the active or specified task progress in this session/project",
    "task.create": (
        "{title?:string,goals?:Goal[]} start a new task and pause any previous active task in this session; "
        'Goal={"id"?:string,"target":string,"effect"?:string}'
    ),
    "task.resume": "{taskId:string} resume a paused or prior task in this session and project",
    "task.revise": (
        "{taskId?:string,goals:Goal[],replace?:bool} revise or replace goals on the active or specified task "
        "(replace defaults to true)"
    ),
    "task.pause": "{taskId?:string} pause the active or specified task without discarding progress",
    "task.cancel": "{taskId?:string} cancel/abandon the active or specified task",
    "task.complete": "{taskId?:string} close the active or specified task as completed",
}


def _ok(summary: str, task: dict[str, Any] | None, action: str) -> dict[str, Any]:
    return {
        "ok": True,
        "verified": True,
        "mutated": False,
        "status": "verified",
        "data": {"task": task, "action": action},
        "summary": summary,
    }


def _err(summary: str) -> dict[str, Any]:
    return {
        "ok": False,
        "verified": False,
        "mutated": False,
        "status": "rejected",
        "data": {},
        "summary": summary,
    }


def _normalize_goals(raw_goals: Any) -> list[dict[str, str]]:
    if raw_goals is None:
        return []
    if not isinstance(raw_goals, list) or len(raw_goals) > 64:
        raise ValueError("goals 必须为长度不超过 64 的数组。")
    normalized: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_goals, 1):
        if not isinstance(item, dict):
            raise ValueError("goals 每项必须为对象。")
        target = str(item.get("target") or "").strip()
        if not target or len(target) > 512:
            raise ValueError("goal.target 必须为非空字符串。")
        gid = str(item.get("id") or f"g{idx}").strip()
        if not gid or gid in seen_ids:
            gid = f"g{idx}"
            while gid in seen_ids:
                gid += "_"
        seen_ids.add(gid)
        effect = str(item.get("effect") or "write").strip() or "write"
        normalized.append({"id": gid, "target": target, "effect": effect})
    return normalized


def _resolve_task_id(journal: Any, sid: str, pid: str, args: dict[str, Any], ctx: dict[str, Any]) -> str:
    explicit = str(args.get("taskId") or "").strip()
    if explicit:
        found = journal.get_task(explicit, session=sid, project=pid)
        if not found:
            raise ValueError("未找到当前工程与会话下的指定任务。")
        return found["id"]
    active = ctx.get("activeTask")
    if isinstance(active, dict) and active.get("id"):
        found = journal.get_task(active["id"], session=sid, project=pid)
        if found:
            return found["id"]
    latest = journal.get_active_task(sid, pid)
    if latest:
        return latest["id"]
    raise ValueError("当前没有可操作的活跃任务。")


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if name not in SCHEMAS or not isinstance(args, dict):
        return _err("未知任务工具或无效参数。")
    journal = getattr(agent, "journal", None)
    if not journal:
        return _err("任务日志不可用。")
    sid, pid = ctx.get("sessionId", ""), ctx.get("projectId", "")
    if not sid or not pid:
        return _err("缺少会话或工程标识。")
    try:
        if name == "task.inspect":
            if set(args) - {"taskId"}:
                raise ValueError("task.inspect 仅接受可选 taskId。")
            explicit = str(args.get("taskId") or "").strip()
            task = (
                journal.get_task(explicit, session=sid, project=pid)
                if explicit
                else journal.get_active_task(sid, pid)
            )
            if explicit and not task:
                raise ValueError("未找到当前工程与会话下的指定任务。")
            return _ok("已读取当前任务进度。" if task else "当前没有活跃任务。", task, "inspect")

        if name == "task.create":
            if set(args) - {"title", "goals"}:
                raise ValueError("task.create 仅接受 title 与 goals。")
            title = str(args.get("title") or "").strip()[:160]
            goals = _normalize_goals(args.get("goals"))
            existing = journal.get_active_task(sid, pid)
            if existing:
                journal.pause_task(existing["id"], session=sid, project=pid)
            task = journal.create_or_update_task(
                sid,
                pid,
                title=title,
                status="active",
                goals=goals,
                open_question="",
                run_id=ctx.get("runId", ""),
            )
            ctx["activeTask"] = task
            return _ok(f"已创建新任务 {task['id']}。", task, "create")

        if name == "task.resume":
            if set(args) != {"taskId"} or not isinstance(args.get("taskId"), str) or not args["taskId"].strip():
                raise ValueError("task.resume 需要有效的 taskId。")
            task = journal.resume_task(args["taskId"].strip(), sid, pid)
            if not task:
                raise ValueError("未找到当前工程与会话下的指定任务。")
            ctx["activeTask"] = task
            return _ok(f"已恢复任务 {task['id']}。", task, "resume")

        if name == "task.revise":
            if set(args) - {"taskId", "goals", "replace"} or "goals" not in args:
                raise ValueError("task.revise 需要 goals，可选 taskId 与 replace。")
            replace = args.get("replace", True)
            if type(replace) is not bool:
                raise ValueError("replace 必须为布尔值。")
            goals = _normalize_goals(args.get("goals"))
            tid = _resolve_task_id(journal, sid, pid, args, ctx)
            task = journal.revise_task_goals(tid, goals, replace=replace, session=sid, project=pid)
            if not task:
                raise ValueError("任务修订失败。")
            ctx["activeTask"] = task
            return _ok(f"已更新任务 {task['id']} 的目标清单。", task, "revise")

        if name == "task.pause":
            if set(args) - {"taskId"}:
                raise ValueError("task.pause 仅接受可选 taskId。")
            tid = _resolve_task_id(journal, sid, pid, args, ctx)
            task = journal.pause_task(tid, session=sid, project=pid)
            if not task:
                raise ValueError("任务暂停失败。")
            if isinstance(ctx.get("activeTask"), dict) and ctx["activeTask"].get("id") == tid:
                ctx["activeTask"] = None
            return _ok(f"已暂停任务 {tid}。", task, "pause")

        if name == "task.cancel":
            if set(args) - {"taskId"}:
                raise ValueError("task.cancel 仅接受可选 taskId。")
            tid = _resolve_task_id(journal, sid, pid, args, ctx)
            task = journal.cancel_task(tid, session=sid, project=pid)
            if not task:
                raise ValueError("任务取消失败。")
            if isinstance(ctx.get("activeTask"), dict) and ctx["activeTask"].get("id") == tid:
                ctx["activeTask"] = None
            return _ok(f"已取消任务 {tid}。", task, "cancel")

        if name == "task.complete":
            if set(args) - {"taskId"}:
                raise ValueError("task.complete 仅接受可选 taskId。")
            tid = _resolve_task_id(journal, sid, pid, args, ctx)
            if not journal.close_task(tid, status="completed"):
                raise ValueError("任务结单失败。")
            task = journal.get_task(tid, session=sid, project=pid)
            if isinstance(ctx.get("activeTask"), dict) and ctx["activeTask"].get("id") == tid:
                ctx["activeTask"] = None
            return _ok(f"已关闭任务 {tid}。", task, "complete")

        return _err("未知任务工具。")
    except ValueError as exc:
        return _err(str(exc))
