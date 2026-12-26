"""Host-scoped task management tools for explicit model-driven task switching and revision."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SCHEMAS: dict[str, str] = {
    "task.inspect": (
        "{taskId?:string,scope?:'session'|'project'} read the active or specified task progress "
        "(use scope='project' to inspect cross-session project continuity)"
    ),
    "task.create": (
        "{title?:string,goals?:Goal[]} start a new task and pause any previous active task in this session; "
        'Goal={"id"?:string,"target":string,"effect"?:"create"|"modify"|"delete"|"run"} where target MUST be an exact '
        "concrete object/script/file path (not prose step descriptions; omit goals until exact targets are known)"
    ),
    "task.resume": (
        "{taskId?:string,scope?:'session'|'project'} resume a paused or prior task in this session "
        "(use scope='project' to resume a task from an earlier session in the same project)"
    ),
    "task.revise": (
        "{taskId?:string,goals:Goal[],replace?:bool} revise or replace goals on the active or specified task "
        "(replace defaults to true; each Goal.target must be an exact concrete path/id)"
    ),
    "task.pause": "{taskId?:string} pause the active or specified task without discarding progress",
    "task.cancel": "{taskId?:string} cancel/abandon the active or specified task",
    "task.complete": "{taskId?:string} close the active or specified task as completed",
}


_INTERNAL_TASK_FIELDS = frozenset(
    {
        "undoToken",
        "before",
        "after",
        "_visualAttachment",
        "approvalToken",
        "grantToken",
        "leaseToken",
    }
)


def _sanitize_task_payload(obj: Any) -> Any:
    if isinstance(obj, dict):
        out = {k: _sanitize_task_payload(v) for k, v in obj.items() if k not in _INTERNAL_TASK_FIELDS}
        if "undoToken" in obj and "undoable" not in out:
            out["undoable"] = bool(obj.get("undoToken"))
        return out
    if isinstance(obj, list):
        return [_sanitize_task_payload(item) for item in obj]
    return obj


def _ok(summary: str, task: dict[str, Any] | None, action: str, *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {"task": _sanitize_task_payload(task), "action": action}
    if extra:
        data.update(_sanitize_task_payload(extra))
    return {
        "ok": True,
        "verified": True,
        "mutated": False,
        "status": "verified",
        "data": data,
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


def _project_continuity_summary(journal: Any, ctx: dict[str, Any], pid: str) -> dict[str, Any]:
    """Read-only continuity snapshot scoped strictly to projectId (saved drafts, recent evidence, recent tasks).

    Legacy drafts and evidence missing projectId are quarantined under unclaimed lists/counts
    and never silently mixed into another project's continuity context.
    """
    drafts_out: list[dict[str, Any]] = []
    unowned_drafts_out: list[dict[str, Any]] = []
    evidence_out: list[dict[str, Any]] = []
    unowned_evidence_count = 0
    tasks_out: list[dict[str, Any]] = []

    data_dir_raw = ctx.get("dataDir")
    if data_dir_raw:
        data_dir = Path(data_dir_raw)
        try:
            from ..creator_workbench_tools import AssetWorkbenchManager, workbench_service

            store = workbench_service(AssetWorkbenchManager, data_dir)
            store.reload_state()
            for d in reversed(store.list_drafts()):
                if d.get("status") != "ready" or not d.get("parts"):
                    continue
                dpid = str(d.get("projectId") or (d.get("meta") or {}).get("projectId") or "").strip()
                if not dpid:
                    if len(unowned_drafts_out) < 5:
                        unowned_drafts_out.append(
                            {
                                "draftId": d.get("draftId"),
                                "versionId": d.get("versionId"),
                                "name": d.get("name"),
                                "ownershipStatus": "unclaimed",
                                "shared": False,
                            }
                        )
                    continue
                if dpid != pid:
                    continue
                if len(drafts_out) < 5:
                    drafts_out.append(
                        {
                            "draftId": d.get("draftId"),
                            "versionId": d.get("versionId"),
                            "name": d.get("name"),
                            "partCount": len(d.get("parts") or []),
                        }
                    )
                if len(drafts_out) >= 5 and len(unowned_drafts_out) >= 5:
                    break
        except Exception:
            pass

        try:
            from . import evidence as _evidence

            current_sid = str(ctx.get("sessionId") or "")
            ev_dir = _evidence._evidence_dir(data_dir, pid)
            if ev_dir.is_dir():
                for mf in sorted(ev_dir.glob("ev_*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
                    try:
                        rec = json.loads(mf.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    if not isinstance(rec, dict):
                        continue
                    ev_pid = str(rec.get("projectId") or "").strip()
                    if not ev_pid:
                        unowned_evidence_count += 1
                        continue
                    if ev_pid != pid:
                        continue
                    ev_sid = str(rec.get("sessionId") or "")
                    same_session = bool(ev_sid and current_sid and ev_sid == current_sid)
                    file_exists = Path(str(rec.get("path") or "")).is_file()
                    if same_session and file_exists:
                        access_status = "reopenable"
                    elif (not same_session) and file_exists:
                        access_status = "requires_rebind"
                    else:
                        access_status = "summary_only"
                    evidence_out.append(
                        {
                            "evidenceId": rec.get("evidenceId"),
                            "kind": rec.get("kind"),
                            "label": rec.get("label"),
                            "capturedAt": rec.get("capturedAt"),
                            "sessionId": ev_sid,
                            "accessStatus": access_status,
                            "rebindRequired": access_status == "requires_rebind",
                        }
                    )
                    if len(evidence_out) >= 5:
                        break
        except Exception:
            pass

    if hasattr(journal, "list_project_tasks"):
        try:
            for t in journal.list_project_tasks(pid, limit=5):
                tasks_out.append(
                    {
                        "id": t.get("id"),
                        "title": t.get("title"),
                        "status": t.get("status"),
                        "session": t.get("session"),
                        "updatedAt": t.get("updatedAt"),
                    }
                )
        except Exception:
            pass

    return {
        "projectId": pid,
        "recentDrafts": drafts_out,
        "unownedDrafts": unowned_drafts_out,
        "recentEvidence": evidence_out,
        "unownedEvidenceCount": unowned_evidence_count,
        "recentTasks": tasks_out,
        "inheritsApprovals": False,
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
            if set(args) - {"taskId", "scope"}:
                raise ValueError("task.inspect 仅接受可选 taskId 与 scope。")
            scope = str(args.get("scope") or "session").strip().lower()
            if scope not in ("session", "project"):
                raise ValueError("scope 必须为 session 或 project。")
            explicit = str(args.get("taskId") or "").strip()
            if scope == "project":
                if explicit:
                    task = journal.get_task(explicit, project=pid)
                else:
                    task = journal.get_active_task(sid, pid) or (
                        journal.get_latest_project_task(pid)
                        if hasattr(journal, "get_latest_project_task")
                        else None
                    )
                if explicit and not task:
                    raise ValueError("未找到当前工程下的指定任务。")
                continuity = _project_continuity_summary(journal, ctx, pid)
                return _ok(
                    "已读取工程跨会话任务进度与延续上下文。" if task else "当前工程暂无进行中任务，已返回延续上下文。",
                    task,
                    "inspect",
                    extra={"scope": "project", "continuity": continuity},
                )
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
            if set(args) - {"taskId", "scope"}:
                raise ValueError("task.resume 仅接受 taskId 与可选 scope。")
            scope = str(args.get("scope") or "session").strip().lower()
            if scope not in ("session", "project"):
                raise ValueError("scope 必须为 session 或 project。")
            raw_tid = args.get("taskId")
            tid = raw_tid.strip() if isinstance(raw_tid, str) else ""
            if scope == "project":
                prev_session = None
                if not tid:
                    latest = (
                        journal.get_latest_project_task(pid)
                        if hasattr(journal, "get_latest_project_task")
                        else None
                    )
                    if not latest:
                        raise ValueError("当前工程没有可恢复的历史任务。")
                    tid = latest["id"]
                    prev_session = latest.get("session")
                else:
                    found = journal.get_task(tid, project=pid)
                    if not found:
                        raise ValueError("未找到当前工程下的指定任务。")
                    prev_session = found.get("session")
                task = journal.resume_task(tid, sid, pid, allow_cross_session=True)
                if not task:
                    raise ValueError("未找到当前工程下的指定任务。")
                ctx["activeTask"] = task
                continuity = _project_continuity_summary(journal, ctx, pid)
                extra: dict[str, Any] = {
                    "scope": "project",
                    "continuity": continuity,
                    "inheritsApprovals": False,
                }
                if prev_session and prev_session != sid:
                    extra["resumedFromSession"] = prev_session
                return _ok(f"已跨会话恢复工程任务 {task['id']}。", task, "resume", extra=extra)

            if not tid:
                raise ValueError("task.resume 需要有效的 taskId。")
            task = journal.resume_task(tid, sid, pid)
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
