"""Guarded host execution with write-ahead records, readback and scoped undo."""

import json
from .contracts import digest, uid
from .intake import check_write
from .tools import READS


async def execute(agent, ctx, decision, registry, step):
    tool, args = decision.tool, decision.args
    journal = agent.journal
    if tool not in registry or (decision.kind == "observe" and tool not in READS):
        return {"ok": False, "summary": "工具不可用或观察请求包含写操作，请检查工具清单。"}
    fn = registry[tool][1]
    if tool in READS:
        ctx["callId"] = uid("observe")
        return await fn(agent, tool, args, ctx)

    async with agent.write_lock:
        check_write(ctx, tool, args)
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
            report = {k: v for k, v in r.items() if k not in ("content", "before", "after")}
            journal.mark(key, state, report)
            return dict(r, status=state)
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
    return dict(ok=True, undone=undone, summary=f"已核对撤回 {len(undone)} 批改动。独立保存的草稿仍保留。")
