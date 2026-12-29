"""Host-scoped task management tools for explicit model-driven task switching and revision."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .delivery import evaluate_goals
from .contracts import INACTIVE_GOAL_STATUSES, encode, revise_goals, validate_goal_binding
from .journal import CONTINUABLE_TASK_STATUSES, _collect_task_foreign_ids, _scrub_task_text

SCHEMAS: dict[str, str] = {
    "task.inspect": (
        "{taskId?:string,scope?:'session'|'project',section?:'goals'|'completedOps'|'failedOps',offset?:int,expectedVersion?:int} "
        "read active or specified task progress. Page session history with taskId+expectedVersion+section, offset starts at 0. "
        "(use scope='project' to get a read-only cross-session summary and short-lived continuationRef "
        "without exposing foreign session/task/operation handles)"
    ),
    "task.create": (
        "{title?:string,goals?:Goal[]} start a new task and pause any previous active task in this session; "
        'Goal={"id"?:string,"target":string,"effect"?:"create"|"modify"|"delete"|"run"} where target MUST be an exact '
        "concrete object/script/file path (not prose step descriptions; omit goals until exact targets are known)"
    ),
    "task.resume": (
        "{taskId?:string,continuationRef?:string,scope?:'session'|'project'} resume a paused task in this session "
        "(for cross-session continuation, pass continuationRef with scope='project' to create a new independent task "
        "in this session without moving the original task or inheriting old verified ops/approvals/undo handles; "
        "cancelled/completed tasks cannot be revived)"
    ),
    "task.revise": (
        "{taskId?:string,updates:[{action:'replace',goalId:string,newGoal:Goal}|{action:'keep'|'cancel',goalId:string}|{action:'add',goal:Goal}]} "
        "revise goals atomically, preserving history. Use a fresh id for newGoal. Alternatively {taskId?:string,goals:Goal[],replace?:bool} "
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


def is_same_session_task(task: dict[str, Any] | None, project_id: str, session_id: str) -> bool:
    """Return True iff task is a dict strictly owned by (project_id, session_id)."""
    if not isinstance(task, dict) or not project_id or not session_id:
        return False
    return str(task.get("project") or "") == str(project_id) and str(task.get("session") or "") == str(session_id)


def _sanitize_task_payload(obj: Any) -> Any:
    if isinstance(obj, dict):
        out = {k: _sanitize_task_payload(v) for k, v in obj.items() if k not in _INTERNAL_TASK_FIELDS}
        if "undoToken" in obj and "undoable" not in out:
            out["undoable"] = bool(obj.get("undoToken"))
        return out
    if isinstance(obj, list):
        return [_sanitize_task_payload(item) for item in obj]
    return obj


# Keep full rows in Journal and in host-side goal/undo checks. Only project at model boundaries.
MAX_PROMPT_COMPLETED_OPS = 20
_WINDOWS = {
    "goals": ("goalCount", 16, 2900),
    "completedOps": ("completedCount", MAX_PROMPT_COMPLETED_OPS, 3400),
    "failedOps": ("failedCount", 8, 2400),
}
_ROW_FIELDS = (
    "id", "goalId", "target", "effect", "status", "versionId", "expectedVersion",
    "label", "description", "requiresEngine", "requiresEnginePlayback", "enginePlayback",
    "mode", "cancelReason", "supersededBy", "replaces", "revisedAt",
    "callId", "tool", "runId", "version", "operationId", "conflictOperationId",
    "candidateId", "mutated", "verified", "verifiedAt", "undoable", "errorCode", "summary",
)


def _public_row(task: dict, row: Any, *, detail: bool) -> dict[str, Any]:
    if not isinstance(row, dict):
        return {"invalidRow": True}
    if any(row.get(k) and row[k] != task.get(owner)
           for k, owner in (("projectId", "project"), ("sessionId", "session"))):
        # Preserve page positions without forwarding foreign references.
        return {"unavailable": True}
    out: dict[str, Any] = {}
    omitted = []
    for key in _ROW_FIELDS:
        val = row.get(key)
        if key == "summary" and not val:
            val = row.get("reason")
        if val is None or val == "":
            continue
        if not isinstance(val, (str, bool, float, int)):
            omitted.append(key)
            continue
        if isinstance(val, str) and len(val) > (4096 if detail else 512):
            # Never turn a clipped identifier or target into a usable one.
            omitted.append(key)
            continue
        if key in ("summary", "description", "label") and not detail and len(str(val)) > 160:
            val = str(val)[:159] + "…"
        out[key] = val
    if "undoToken" in row:
        out.setdefault("undoable", bool(row["undoToken"]))
    if omitted:
        out["omittedFields"] = omitted
    return out


def _window(task, rows, limit, budget, *, detail=False):
    shown = []
    for raw in rows:
        row = _public_row(task, raw, detail=detail)
        cost = len(encode(row)) + 1
        if cost > budget:
            if detail and not shown:
                # Advance past a single pathological record without implying a complete read.
                shown.append({"rowTooLarge": True})
            break
        budget -= cost
        shown.append(row)
        if len(shown) >= limit:
            break
    return shown


def _background_view(bg):
    """Background is prior context, never evidence of completed work in this session."""
    out = {"requiresReverify": True}
    for k in ("completedCount", "failedCount", "pendingCount"):
        if type(bg.get(k)) is int:
            out[k] = bg[k]
    for k in ("title", "status", "openQuestion"):
        if isinstance(bg.get(k), str):
            out[k] = bg[k][:160]
    for k in ("pendingItems", "goalSummaries"):
        rows = bg.get(k)
        if isinstance(rows, list):
            out[k] = [item[:120] for item in rows[:3] if isinstance(item, str)]
            if len(rows) > len(out[k]) or any(len(item) > 120 for item in rows[:3] if isinstance(item, str)):
                out["truncated"] = True
    return out


def _build_same_session_prompt_view(task: dict[str, Any]) -> dict[str, Any]:
    view = {key: task.get(key) for key in ("id", "status", "version")}
    for field, cap in (("title", 160), ("openQuestion", 640)):
        value = str(task.get(field) or "")
        view[field] = value[:cap]
        if len(value) > cap:
            view[field + "Truncated"] = True
    for section, (count, limit, budget) in _WINDOWS.items():
        rows = task.get(section) or []
        if section == "goals":
            # Prefer active goals over superseded history, retaining order within each group.
            ordered = sorted(rows, key=lambda g: isinstance(g, dict) and g.get("status") in INACTIVE_GOAL_STATUSES)
            shown = _window(task, ordered, limit, budget)
        else:
            shown = _window(task, reversed(rows), limit, budget)[::-1]
        view[section] = shown
        view[count] = len(rows)
        if len(shown) < len(rows):
            view[section + "Truncated"] = True
            view["historyHint"] = "task.inspect(taskId=id,expectedVersion=version,section,offset=0)"
    bg = task.get("backgroundSummary")
    if isinstance(bg, dict) and bg:
        view["backgroundSummary"] = _background_view(bg)
    return view


def _history_page(task, args):
    section = args.get("section")
    offset = args.get("offset", 0)
    expected = args.get("expectedVersion")
    if not isinstance(section, str) or section not in _WINDOWS:
        raise ValueError("section 必须为 goals、completedOps 或 failedOps。")
    if type(expected) is not int or expected != task["version"]:
        raise ValueError("任务版本不一致，请重新调用 task.inspect 获取当前 version。")
    rows = task.get(section) or []
    if type(offset) is not int or not 0 <= offset <= len(rows):
        raise ValueError("offset 超出任务记录范围。")
    page = _window(task, rows[offset:offset + 32], 32, 9000, detail=True)
    end = offset + len(page)
    return _ok(
        "已按任务原始顺序读取当前会话记录。",
        {"id": task["id"], "version": expected, section: page}, "inspect",
        extra={"section": section, "offset": offset, "total": len(rows), "hasMore": end < len(rows),
               "nextOffset": end if end < len(rows) else None},
        task_already_view=True,
    )


def build_cross_session_task_view(
    journal: Any,
    task: dict[str, Any],
    *,
    project_id: str,
    session_id: str,
    issue_ref: bool = True,
) -> dict[str, Any]:
    """Construct a brand-new whitelist cross-session task view.

    Strictly omits raw id/taskId, session/sessionId, lastRunId/runId, callId, operationId,
    completedOps/failedOps, undoToken, writeIntentDigest, approvals, and old source code.
    """
    foreign_ids = _collect_task_foreign_ids(task)
    title = _scrub_task_text(task.get("title") or "", extra_ids=foreign_ids)[:160]
    status = str(task.get("status") or "")
    goals = task.get("goals") if isinstance(task.get("goals"), list) else []
    completed = task.get("completedOps") if isinstance(task.get("completedOps"), list) else []
    failed = task.get("failedOps") if isinstance(task.get("failedOps"), list) else []
    completed_targets = {
        str(op.get("target") or "").strip()
        for op in completed
        if isinstance(op, dict) and str(op.get("target") or "").strip()
    }
    goal_summaries: list[str] = []
    pending_items: list[str] = []
    for g in goals:
        if not isinstance(g, dict):
            continue
        raw_target = str(g.get("target") or "").strip()
        g_target = _scrub_task_text(raw_target, extra_ids=foreign_ids)[:160]
        g_label = _scrub_task_text(g.get("label") or g.get("description") or "", extra_ids=foreign_ids)[:160]
        g_effect = str(g.get("effect") or "").strip()
        g_status = str(g.get("status") or "").strip().lower()
        text = g_label or (f"{g_effect}: {g_target}" if g_effect and g_target else g_target)
        if text:
            goal_summaries.append(text)
        if g_status not in ("completed", "superseded", "cancelled") and raw_target not in completed_targets:
            if text:
                pending_items.append(text)
    open_question = _scrub_task_text(task.get("openQuestion") or "", extra_ids=foreign_ids)[:240]
    if open_question:
        pending_items.append(open_question)

    can_continue = status in CONTINUABLE_TASK_STATUSES
    view: dict[str, Any] = {
        "title": title,
        "status": status,
        "goalSummaries": goal_summaries[:16],
        "pendingItems": pending_items[:16],
        "completedCount": len(completed),
        "failedCount": len(failed),
        "pendingCount": len(pending_items),
        "openQuestion": open_question,
        "canContinue": can_continue,
        "crossSession": True,
        "undoable": False,
        "inheritsApprovals": False,
        "updatedAt": task.get("updatedAt"),
    }
    if can_continue and issue_ref and journal is not None and hasattr(journal, "issue_task_continuation"):
        src_tid = str(task.get("id") or "")
        if src_tid and project_id and session_id:
            try:
                issued = journal.issue_task_continuation(
                    src_tid, project=project_id, target_session=session_id
                )
            except Exception:
                issued = None
            if isinstance(issued, dict) and issued.get("ref"):
                view["continuationRef"] = issued["ref"]
                view["continuationExpiresAt"] = issued["expiresAt"]
    return view


def _build_same_session_summary_row(task: dict[str, Any]) -> dict[str, Any]:
    completed = task.get("completedOps") if isinstance(task.get("completedOps"), list) else []
    failed = task.get("failedOps") if isinstance(task.get("failedOps"), list) else []
    goals = task.get("goals") if isinstance(task.get("goals"), list) else []
    status = str(task.get("status") or "")
    return {
        "id": task.get("id"),
        "title": task.get("title") or "",
        "status": status,
        "updatedAt": task.get("updatedAt"),
        "completedCount": len(completed),
        "failedCount": len(failed),
        "pendingCount": max(0, len(goals) - len(completed)),
        "canContinue": status in CONTINUABLE_TASK_STATUSES,
        "sameSession": True,
    }


def _ok(
    summary: str,
    task: dict[str, Any] | None,
    action: str,
    *,
    extra: dict[str, Any] | None = None,
    task_already_view: bool = False,
) -> dict[str, Any]:
    safe_task = task
    if task and not task_already_view:
        safe_task = _build_same_session_prompt_view(task)
        for key in ("session", "project", "lastRunId", "createdAt", "updatedAt"):
            if key in task:
                safe_task[key] = task[key]
    data: dict[str, Any] = {"task": safe_task, "action": action}
    if extra:
        if isinstance(extra.get("continuedFromSummary"), dict):
            extra = {**extra, "continuedFromSummary": _background_view(extra["continuedFromSummary"])}
        data.update(_sanitize_task_payload(extra))
    return {
        "ok": True,
        "verified": True,
        "mutated": False,
        "status": "verified",
        "data": data,
        "summary": summary,
    }


def _err(summary: str, *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "verified": False,
        "mutated": False,
        "status": "rejected",
        "data": dict(extra) if extra else {},
        "summary": summary,
    }


def _project_continuity_summary(
    journal: Any,
    ctx: dict[str, Any],
    pid: str,
    *,
    public_view: bool = False,
) -> dict[str, Any]:
    """Read-only continuity snapshot scoped strictly to projectId (saved drafts, recent evidence, recent tasks).

    Legacy drafts and evidence missing projectId are quarantined under unclaimed lists/counts
    and never silently mixed into another project's continuity context.
    When public_view=True (used for all model-facing tool outputs), cross-session records are built
    as strict whitelist views that never expose foreign session/task/run/call/evidence handles.
    """
    drafts_out: list[dict[str, Any]] = []
    unowned_drafts_out: list[dict[str, Any]] = []
    unowned_draft_count = 0
    evidence_out: list[dict[str, Any]] = []
    cross_session_evidence_count = 0
    unowned_evidence_count = 0
    tasks_out: list[dict[str, Any]] = []
    current_sid = str(ctx.get("sessionId") or "")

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
                    unowned_draft_count += 1
                    if not public_view and len(unowned_drafts_out) < 5:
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
                            "name": _scrub_task_text(d.get("name") or "") if public_view else d.get("name"),
                            "partCount": len(d.get("parts") or []),
                        }
                    )
                if public_view and len(drafts_out) >= 5:
                    continue
        except Exception:
            pass

        try:
            from . import evidence as _evidence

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
                        cross_session_evidence_count += 1
                    else:
                        access_status = "summary_only"
                        if not same_session:
                            cross_session_evidence_count += 1
                    if len(evidence_out) >= 5:
                        continue
                    if public_view and not same_session:
                        extra_ids = [ev_sid, str(rec.get("evidenceId") or ""), str(rec.get("runId") or "")]
                        evidence_out.append(
                            {
                                "kind": rec.get("kind"),
                                "label": _scrub_task_text(rec.get("label") or "", extra_ids=extra_ids),
                                "capturedAt": rec.get("capturedAt"),
                                "accessStatus": access_status,
                                "rebindRequired": access_status == "requires_rebind",
                                "crossSession": True,
                            }
                        )
                    elif public_view:
                        evidence_out.append(
                            {
                                "evidenceId": rec.get("evidenceId"),
                                "kind": rec.get("kind"),
                                "label": rec.get("label"),
                                "capturedAt": rec.get("capturedAt"),
                                "accessStatus": access_status,
                                "rebindRequired": access_status == "requires_rebind",
                            }
                        )
                    else:
                        entry = {
                            "evidenceId": rec.get("evidenceId"),
                            "kind": rec.get("kind"),
                            "label": rec.get("label"),
                            "capturedAt": rec.get("capturedAt"),
                            "accessStatus": access_status,
                            "rebindRequired": access_status == "requires_rebind",
                        }
                        if same_session:
                            entry["sessionId"] = ev_sid
                        evidence_out.append(entry)
        except Exception:
            pass

    if hasattr(journal, "list_project_tasks"):
        try:
            for t in journal.list_project_tasks(pid, limit=5):
                if not isinstance(t, dict):
                    continue
                if is_same_session_task(t, pid, current_sid):
                    tasks_out.append(_build_same_session_summary_row(t))
                else:
                    tasks_out.append(
                        build_cross_session_task_view(
                            journal,
                            t,
                            project_id=pid,
                            session_id=current_sid,
                            issue_ref=True,
                        )
                    )
        except Exception:
            pass

    result: dict[str, Any] = {
        "projectId": pid,
        "recentDrafts": drafts_out,
        "recentEvidence": evidence_out,
        "crossSessionEvidenceCount": cross_session_evidence_count,
        "unownedDraftCount": unowned_draft_count,
        "unownedEvidenceCount": unowned_evidence_count,
        "recentTasks": tasks_out,
        "inheritsApprovals": False,
    }
    if not public_view:
        result["unownedDrafts"] = unowned_drafts_out
    return result


def build_session_task_context(
    agent: Any,
    project_id: str,
    session_id: str,
    *,
    active_task: dict[str, Any] | None = None,
    include_project_continuity: bool = False,
) -> dict[str, Any]:
    """Build a strictly session-isolated task context for the next model request (for loop.py).

    Guarantees that cross-session task handles, foreign completedOps/failedOps, and foreign
    verified evidence never leak into `taskPromptView` or `priorVerified`.
    """
    journal = getattr(agent, "journal", None) if agent is not None else None
    pid = str(project_id or "")
    sid = str(session_id or "")
    candidate = active_task
    if candidate is None and journal is not None and pid and sid and hasattr(journal, "get_active_task"):
        try:
            candidate = journal.get_active_task(sid, pid)
        except Exception:
            candidate = None

    if not is_same_session_task(candidate, pid, sid):
        continuity = None
        if include_project_continuity and journal is not None and pid and sid:
            ctx = {"projectId": pid, "sessionId": sid}
            data_dir = getattr(agent, "data_dir", None)
            if data_dir:
                ctx["dataDir"] = data_dir
            continuity = _project_continuity_summary(journal, ctx, pid, public_view=True)
        return {
            "activeTask": None,
            "taskId": "",
            "taskPromptView": None,
            "priorVerified": [],
            "turnGoals": [],
            "projectContinuity": continuity,
        }

    sanitized_task = _sanitize_task_payload(candidate)
    raw_completed = sanitized_task.get("completedOps") if isinstance(sanitized_task.get("completedOps"), list) else []
    own_completed = [
        op
        for op in raw_completed
        if isinstance(op, dict) and (not op.get("sessionId") or str(op.get("sessionId")) == sid)
    ]
    sanitized_task["completedOps"] = own_completed
    return {
        "activeTask": sanitized_task,
        "taskId": str(sanitized_task.get("id") or ""),
        "taskPromptView": _build_same_session_prompt_view(sanitized_task),
        "priorVerified": list(own_completed),
        "turnGoals": list(sanitized_task.get("goals") or []),
        "projectContinuity": None,
    }


def _normalize_goals(raw_goals: Any) -> list[dict[str, Any]]:
    if raw_goals is None:
        return []
    if not isinstance(raw_goals, list) or len(raw_goals) > 64:
        raise ValueError("goals 必须为长度不超过 64 的数组。")
    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_goals, 1):
        if not isinstance(item, dict):
            raise ValueError("goals 每项必须为对象。")
        goal = dict(item)
        if "id" not in goal and "goalId" not in goal:
            goal["id"] = f"g{idx}"
        goal.setdefault("effect", "write")
        checked = validate_goal_binding(goal)
        if not checked["valid"]:
            raise ValueError(checked["reason"] + checked["hint"])
        row = checked["normalized"]
        if row["id"] in seen_ids or row["status"] in INACTIVE_GOAL_STATUSES:
            raise ValueError("目标标识重复或状态无效，请用 task.revise 的 updates 显式修订。")
        seen_ids.add(row["id"])
        normalized.append(row)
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
            page_args = {"section", "offset", "expectedVersion"}
            if set(args) - {"taskId", "scope"} - page_args:
                raise ValueError("task.inspect 参数无效。")
            scope = str(args.get("scope") or "session").strip().lower()
            if scope not in ("session", "project"):
                raise ValueError("scope 必须为 session 或 project。")
            explicit = str(args.get("taskId") or "").strip()
            if page_args.intersection(args):
                if not explicit or scope != "session":
                    raise ValueError("分页只允许当前会话，必须提供 taskId。")
                own = journal.get_task(explicit, session=sid, project=pid)
                if not is_same_session_task(own, pid, sid):
                    raise ValueError("未找到当前工程与会话下的指定任务。")
                return _history_page(own, args)
            if scope == "project":
                if explicit:
                    same_task = journal.get_task(explicit, session=sid, project=pid)
                    task = same_task if same_task else journal.get_task(explicit, project=pid)
                    if not task:
                        raise ValueError("未找到当前工程下的指定任务。")
                else:
                    task = journal.get_active_task(sid, pid) or (
                        journal.get_latest_project_task(pid)
                        if hasattr(journal, "get_latest_project_task")
                        else None
                    )
                continuity = _project_continuity_summary(journal, ctx, pid, public_view=True)
                if task and is_same_session_task(task, pid, sid):
                    return _ok(
                        "已读取当前会话任务与工程延续摘要。",
                        task,
                        "inspect",
                        extra={"scope": "project", "continuity": continuity},
                    )
                if task:
                    cross_view = build_cross_session_task_view(
                        journal, task, project_id=pid, session_id=sid, issue_ref=True
                    )
                    summary = (
                        "已读取工程跨会话任务摘要；原任务保留在原会话，如需在本会话续作请使用 continuationRef 调用 task.resume。"
                        if cross_view.get("canContinue")
                        else "已读取工程跨会话任务只读摘要；该任务当前不可继续恢复。"
                    )
                    return _ok(
                        summary,
                        cross_view,
                        "inspect",
                        extra={"scope": "project", "continuity": continuity},
                        task_already_view=True,
                    )
                return _ok(
                    "当前工程暂无进行中任务，已返回只读延续摘要。",
                    None,
                    "inspect",
                    extra={"scope": "project", "continuity": continuity},
                    task_already_view=True,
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
            if set(args) - {"taskId", "continuationRef", "scope"}:
                raise ValueError("task.resume 仅接受 taskId、continuationRef 与可选 scope。")
            raw_scope = args.get("scope")
            raw_ref = args.get("continuationRef")
            cref = raw_ref.strip() if isinstance(raw_ref, str) else ""
            raw_tid = args.get("taskId")
            tid = raw_tid.strip() if isinstance(raw_tid, str) else ""
            if raw_scope is None or str(raw_scope).strip() == "":
                scope = "project" if cref else "session"
            else:
                scope = str(raw_scope).strip().lower()
            if scope not in ("session", "project"):
                raise ValueError("scope 必须为 session 或 project。")

            if cref:
                if scope != "project":
                    return _err(
                        "continuationRef 仅用于 scope='project' 的跨会话续作。",
                        extra={"code": "scope_mismatch", "refreshRequired": True},
                    )
                if not hasattr(journal, "continue_task_cross_session"):
                    return _err("当前日志不支持 continuationRef 续作。")
                res = journal.continue_task_cross_session(None, sid, pid, continuation_ref=cref)
                if not res.get("ok"):
                    return _err(
                        str(res.get("reason") or "续作引用无效。"),
                        extra={"code": res.get("code") or "invalid_ref", "refreshRequired": True},
                    )
                new_task = res["task"]
                ctx["activeTask"] = new_task
                continuity = _project_continuity_summary(journal, ctx, pid, public_view=True)
                extra: dict[str, Any] = {
                    "scope": "project",
                    "continuity": continuity,
                    "continued": True,
                    "idempotent": bool(res.get("idempotent")),
                    "sourcePreserved": True,
                    "inheritsApprovals": False,
                    "inheritsVerifiedOps": False,
                    "requiresReverify": True,
                    "continuedFromSummary": res.get("backgroundSummary") or {},
                }
                msg = (
                    f"已返回本会话既有的独立续作任务 {new_task['id']}（幂等命中，原任务保留在原会话）。"
                    if res.get("idempotent")
                    else f"已在本会话创建独立续作任务 {new_task['id']}（原任务归属与版本不变，旧进展仅作待核对背景）。"
                )
                return _ok(msg, new_task, "resume", extra=extra)

            if scope == "project":
                if not tid:
                    candidates = (
                        journal.list_continuable_project_tasks(pid, limit=10)
                        if hasattr(journal, "list_continuable_project_tasks")
                        else (
                            [journal.get_latest_project_task(pid)]
                            if hasattr(journal, "get_latest_project_task")
                            and journal.get_latest_project_task(pid)
                            else []
                        )
                    )
                    if not candidates:
                        raise ValueError("当前工程没有可恢复的历史任务。")
                    cross_candidates = [c for c in candidates if not is_same_session_task(c, pid, sid)]
                    if len(cross_candidates) > 1 and not any(
                        is_same_session_task(c, pid, sid) for c in candidates
                    ):
                        views = [
                            build_cross_session_task_view(
                                journal, c, project_id=pid, session_id=sid, issue_ref=True
                            )
                            for c in cross_candidates[:5]
                        ]
                        return _err(
                            "检测到多个可续作的跨会话任务，请选择一个 continuationRef 或向用户澄清。",
                            extra={"code": "multiple_candidates", "candidates": views},
                        )
                    tid = candidates[0]["id"]

                if hasattr(journal, "continue_task_cross_session"):
                    res = journal.continue_task_cross_session(tid, sid, pid)
                    if not res.get("ok"):
                        return _err(
                            str(res.get("reason") or "未找到当前工程下的指定任务。"),
                            extra={"code": res.get("code") or "rejected"},
                        )
                    task = res["task"]
                    ctx["activeTask"] = task
                    continuity = _project_continuity_summary(journal, ctx, pid, public_view=True)
                    extra = {
                        "scope": "project",
                        "continuity": continuity,
                        "continued": bool(res.get("continued")),
                        "idempotent": bool(res.get("idempotent")),
                        "sourcePreserved": True,
                        "inheritsApprovals": False,
                        "inheritsVerifiedOps": False,
                        "requiresReverify": bool(res.get("continued")),
                    }
                    if res.get("continued"):
                        extra["continuedFromSummary"] = res.get("backgroundSummary") or {}
                        msg = (
                            f"已返回本会话既有的独立续作任务 {task['id']}（幂等命中，原任务保留在原会话）。"
                            if res.get("idempotent")
                            else f"已在本会话创建独立续作任务 {task['id']}（原任务归属与版本不变，旧进展仅作待核对背景）。"
                        )
                    else:
                        msg = f"已恢复本会话任务 {task['id']}。"
                    return _ok(msg, task, "resume", extra=extra)

                task = journal.resume_task(tid, sid, pid, allow_cross_session=True)
                if not task:
                    raise ValueError("未找到当前工程下的指定任务或任务已处于终态。")
                ctx["activeTask"] = task
                continuity = _project_continuity_summary(journal, ctx, pid, public_view=True)
                return _ok(
                    f"已在本会话续作任务 {task['id']}。",
                    task,
                    "resume",
                    extra={"scope": "project", "continuity": continuity, "inheritsApprovals": False},
                )

            if not tid:
                raise ValueError("task.resume 需要有效的 taskId 或 continuationRef。")
            existing = journal.get_task(tid, session=sid, project=pid)
            if not existing:
                raise ValueError("未找到当前工程与会话下的指定任务。")
            if existing.get("status") not in CONTINUABLE_TASK_STATUSES:
                return _err(
                    f"任务已处于终态（{existing.get('status')}），不能通过 resume 复活；如用户决定重做，请使用 task.create 新建任务。",
                    extra={"code": "source_terminal"},
                )
            task = journal.resume_task(tid, sid, pid)
            if not task:
                raise ValueError("未找到当前工程与会话下的指定任务。")
            ctx["activeTask"] = task
            return _ok(f"已恢复任务 {task['id']}。", task, "resume")

        if name == "task.revise":
            tid = _resolve_task_id(journal, sid, pid, args, ctx)
            original = journal.get_task(tid, session=sid, project=pid)
            if not original or original.get("status") in ("cancelled", "completed"):
                raise ValueError("无法修订已结束或已失效的任务。")
            old = original.get("goals") or []
            if "updates" in args:
                updates = args["updates"]
                if set(args) - {"taskId", "updates"} or not isinstance(updates, list) or not 1 <= len(updates) <= 64:
                    raise ValueError("updates 必须是 1 至 64 项修订，不能混用 goals 或 replace。")
                for change in updates:
                    if not isinstance(change, dict):
                        raise ValueError("每条修订必须为对象。")
                    if change.get("action") in ("add", "replace"):
                        fresh = change.get("goal" if change["action"] == "add" else "newGoal")
                        if not isinstance(fresh, dict) or fresh.get("status", "pending") != "pending":
                            raise ValueError("请提供有新标识的待执行目标。")
                revision = revise_goals(old, updates)
                if not revision["ok"]:
                    raise ValueError(revision["errors"][0]["reason"])
                goals, replace = revision["goals"], True
            else:
                if set(args) - {"taskId", "goals", "replace"} or not isinstance(args.get("goals"), list):
                    raise ValueError("task.revise 需要 goals 或 updates。")
                replace = args.get("replace", True)
                if type(replace) is not bool:
                    raise ValueError("replace 必须为布尔值。")
                goals = _normalize_goals(args["goals"])
                if not goals and old:
                    raise ValueError("请通过 updates 逐项取消旧目标。")
                by_id = {g["id"]: g for g in goals}
                for prev in old:
                    other = by_id.get(prev.get("id"))
                    if other and (prev.get("status") in INACTIVE_GOAL_STATUSES or
                                  any(prev.get(k) != other[k] for k in ("target", "effect"))):
                        raise ValueError("不能复用旧目标标识，请用 updates.replace 并提供新标识。")
                if replace:
                    goals = [g if g.get("status") in INACTIVE_GOAL_STATUSES else dict(g, status="cancelled")
                             for g in old if g.get("id") not in by_id] + goals
            if len(goals) > 128:
                raise ValueError("任务目标历史已达上限，请新建任务。")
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
            current = journal.get_task(tid, session=sid, project=pid)
            if not current or current.get("status") not in CONTINUABLE_TASK_STATUSES:
                raise ValueError("无法结单已结束或已失效的任务。")
            check = ctx.get("_completionCheck") or {}
            if check.get("taskId") != tid:
                check = {}
            coverage, missing = evaluate_goals(
                current.get("goals"), project_id=pid,
                goal_evidence=check.get("evidence"),
                all_verified_writes=current.get("completedOps"),
                unresolved_failures=check.get("failures"),
            )
            if coverage == "incomplete":
                return _err("任务仍有未核验目标，请补充证据或显式修订目标。",
                            extra={"code": "GOAL_UNSATISFIED", "unsatisfiedGoals": missing[:8]})
            if not journal.close_task(tid, status="completed"):
                raise ValueError("任务结单失败。")
            task = journal.get_task(tid, session=sid, project=pid)
            if isinstance(ctx.get("activeTask"), dict) and ctx["activeTask"].get("id") == tid:
                ctx["activeTask"] = None
            return _ok(f"已关闭任务 {tid}。", task, "complete")

        return _err("未知任务工具。")
    except ValueError as exc:
        return _err(str(exc))
