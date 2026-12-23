"""Guarded host execution with write-ahead records, readback and scoped undo."""

import json
from . import authz
from .contracts import digest, infer_operation_effect, infer_operation_target, uid
from .tools import READS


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
    if tool in READS:
        ctx["callId"] = uid("observe")
        r = await fn(agent, tool, args, ctx)
        if isinstance(r, dict):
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

    async with agent.write_lock:
        is_task_op = tool.startswith("task.")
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
                        args.get("baseVersion") or args.get("baseRevision") or args.get("versionId") or ""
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
                    args.get("baseVersion") or args.get("baseRevision") or args.get("versionId") or ""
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
        key = journal.reserve(rid, tool, digest([tool, args]), step)
        ctx["callId"] = key
        try:
            r = await fn(agent, tool, args, ctx)
            if not isinstance(r, dict):
                state = "unknown"
                r = {"ok": False, "verified": False, "summary": f"工具返回无效结果：{type(r).__name__}"}
            elif r.get("status") in ("unknown", "partial"):
                state = r["status"]
            elif r.get("ok") is True and r.get("verified") is True:
                state = "verified" if r.get("mutated") else "no_change"
            else:
                state = "unknown" if r.get("mutated") else "rejected"
            op_target = str(infer_operation_target(tool, args, r) or target)
            report = {k: v for k, v in r.items() if k not in ("content", "before", "after")}
            report.setdefault("target", op_target)
            report.setdefault("effect", effect)
            journal.mark(key, state, report)
            return dict(r, status=state, target=op_target, effect=effect)
        except BaseException:
            journal.mark(key, "unknown")
            raise


def _bound(agent, project, session, token):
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

    if row["state"] == "running" or not current() or scope.get("worker"):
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
    return ctx


async def reconcile(agent, project, session, token):
    from . import scene

    j = agent.journal
    async with agent.write_lock:
        ctx = _bound(agent, project, session, token)
        for op in j.writes(token):
            if op["state"] not in ("sent", "unknown", "undoing") or not op["tool"].startswith("scene."):
                continue
            receipt = await scene.recover(agent, ctx, op)
            if receipt:
                j.mark(op["id"], receipt["status"], receipt)
                j.event(token, "reconciled", dict(callId=op["id"], status=receipt["status"]))
        return {
            "runId": token,
            "operations": [{"id": r["id"], "tool": r["tool"], "state": r["state"]} for r in j.writes(token)],
        }


async def undo(agent, project, session, token):
    from . import editors, project as files

    j = agent.journal
    ctx = _bound(agent, project, session, token)
    current = ctx["context_ok"]
    undone = []
    async with agent.write_lock:
        ops = j.writes(token)
        if any(op["state"] in ("unknown", "sent", "undoing") for op in ops):
            raise ValueError("存在结果未确认的操作，请先核对现场。")
        for op in ops:
            if op["state"] not in ("verified", "partial"):
                continue
            item = json.loads(op["result"])
            key = item.get("undoToken")
            if not key:
                continue
            if not current():
                raise ValueError("工程已变化，停止撤销。")
            if op["tool"].startswith("scene."):
                from . import scene

                latest = await scene.bind(agent.studio_bridge)
                if any(ctx.get(k) != v for k, v in latest.items()):
                    raise ValueError("原实机工程或实例已切换。")
                fn, name = scene.invoke, "scene.undo"
            elif op["tool"].startswith("project."):
                fn, name = files.invoke, "project.undo"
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
                return dict(ok=False, error=res.get("summary") or "撤销未确认", undone=undone)
            j.mark(op["id"], "undone")
            undone.append(op["id"])
            j.event(token, "undone", dict(callId=op["id"], summary=res.get("summary")))
    if not undone:
        raise ValueError("没有可撤回的改动或已经撤回。")
    j.record_undo(token)
    if hasattr(j, "mark_task_undone"):
        j.mark_task_undone(session, project, token)
    return dict(ok=True, undone=undone, summary=f"已核对撤回 {len(undone)} 批改动。独立保存的草稿仍保留。")
