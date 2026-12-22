"""Freeze the chosen engine and project at intake. Safety checks never generate content."""

import re
from pathlib import Path

from ...engines.intent_resolution import extract_constraints
from .contracts import uid
from .providers import Provider


def resolve(agent, req):
    sid = req["session_id"]
    sess = agent.db.get_session(sid)
    if not sess:
        raise ValueError("当前会话已失效。")
    cfg = agent.config_store.load()
    project = agent.config_store.get_project(sess["project_id"])
    if not project or not project.get("root") or req.get("project_id") not in (None, "", project["id"]):
        raise ValueError("工程与会话不一致。")
    worker = bool(req.get("system_prompt_extra") or req.get("project_root_override"))
    root = Path(req.get("project_root_override") or project["root"]).resolve()
    if not root.is_dir():
        raise ValueError("工程目录已失效，请重新选择工程。")

    def current():
        live = agent.db.get_session(sid)
        return bool(
            live
            and live["project_id"] == project["id"]
            and root.is_dir()
            and agent.config_store.get_project(project["id"]) == project
            and (
                worker
                or (
                    agent.config_store.load().get("activeProjectId") == project["id"]
                    and getattr(agent, "get_active_session", lambda: None)() in (None, "", sid)
                )
            )
            and not agent.steer_broker.has_pending(sid)
        )

    if not current():
        raise ValueError("当前项目或会话已改变，请确认后再提交。")
    picks = []
    for pick_id in req.get("pick_ids") or []:
        p = agent.db.get_pick(pick_id)
        snap = agent.db.get_snapshot(p["snapshot_id"]) if p else None
        if (
            not snap
            or snap.get("project_id") != project["id"]
            or snap.get("session_id") not in ("", None, sid)
        ):
            raise ValueError("选区不属于当前工程或会话。")
        picks.append(p)
    cfg_engine = cfg["engine"]
    provider = req.get("provider_override") or cfg_engine.get("provider") or sess.get("provider")
    if not provider:
        raise ValueError("请先选择模型通道。")
    model = req.get("model_override") or (
        cfg_engine.get("model") if cfg_engine.get("provider") == provider else ""
    )
    effort = req.get("effort_override") or cfg_engine.get("effort") or "high"
    client = Provider(cfg_engine, provider, model, effort)
    text = req["user_text"].strip()
    if not text:
        raise ValueError("需要用户原始指令。")
    request = req.get("request_id") or uid("request")
    if not isinstance(request, str) or not 1 <= len(request) <= 180:
        raise ValueError("无效请求编号。")
    ctx = dict(
        sessionId=sid,
        projectId=project["id"],
        root=root,
        requestId=request,
        mode=req.get("mode", "agent"),
        origin=req.get("origin") or ("worker" if worker else "chat"),
        allowStudio=req.get("allow_studio", True),
        worker=worker,
        control=getattr(agent, "control_plane", None),
        selection=picks,
        modelContext=req.get("model_context") or {},
        modelFrames=bool(req.get("model_frames")),
        dataDir=agent.db.path.parent.resolve(),
        context_ok=current,
        studioId="",
        studioFile="",
        constraints=extract_constraints(text),
        instruction=text,
        focusedPartPaths=req.get("focused_part_paths") or [],
    )
    return ctx, client


def read_only(ctx):
    # Denials are supplemental brakes, never a permission grant or an action parser.
    return ctx["mode"] != "agent" or bool(
        re.search(
            r"^(?:请|先|请先)?(?:不要|别|不用|禁止|不许|不准|勿|不需要)|先不(?:做|改|写|动)|只(?:看|读|讨论|分析|回答)|"
            r"^(?:是否|能否|会不会|可不可以|如何|怎么才能)|(?:可以吗|能否|会不会|行吗|是否|[?？])\s*[。！!？?]*$|^(?:do not|don't|never)\b",
            ctx["instruction"],
            re.I,
        )
    )


def check_write(ctx, name):
    if not ctx["context_ok"]() or read_only(ctx):
        raise ValueError("只读请求、指令或目标已改变，禁止写入。")
    text = ctx["instruction"]
    # Negative clauses name separate destinations. “不写文件” must still prohibit
    # project tools when the same turn explicitly asks for a Studio operation.
    negative = r"(?:不要|不允许|不得|禁止|不准|别|不|勿|无需)"
    changes = r"(?:直接|再|自动)?(?:动|影响|碰|触碰|改动?|修改|写入?|保存|创建|新建|生成|覆盖|更新|操作|提交|同步|影响|落地)"
    gap = r"(?:到|至|进|任何|本地|当前|真实|这个|现有|工程|项目|的|中|\s)*"
    studio = r"(?:实机|真机|Studio|场景原件|线上工程|真实工程|原场景)"
    files = r"(?:文件|代码|脚本|源码|磁盘|file|script|code|\.(?:txt|lua|luau|json)\b)"

    def disallowed(target):
        return bool(
            re.search(negative + changes + gap + target, text, re.I)
            or re.search(target + r"\s*" + negative + changes, text, re.I)
            or re.search(
                r"(?:do not|don't|never)\s+(?:write|edit|change|touch|modify)(?:\s+(?:in|to|the|any|local))*\s+"
                + target,
                text,
                re.I,
            )
        )

    preview_only = bool(
        re.search(
            r"只(?:在|做|改|编辑|看|要|用|生成|更新)?[^，。！？,;；\n]{0,12}(?:预览|草稿|画布)|仅(?:在|做|改|编辑)?[^，。！？,;；\n]{0,12}(?:预览|草稿|画布)|preview.only",
            text,
            re.I,
        )
    )
    if name.startswith("scene."):
        if not ctx.get("studioId") or not ctx["allowStudio"]:
            raise ValueError("没有可写的实机目标，未执行。")
        if (
            disallowed(studio)
            or re.search(negative + r"(?:在|对|往|向|把|给)" + gap + studio, text, re.I)
            or re.search(r"不(?:要)?(?:保存|修改|写入|碰|动)任何(?:内容|东西|对象)", text)
            or preview_only
            or re.search(r"(?:不写入?|禁止写入)\s*(?:[，。！？,;；]|$)", text)
            or ("预览" in text and not re.search(studio, text, re.I))
        ):
            raise ValueError("指令限定为预览或禁止实机修改，未写入 Studio。")
    if name.startswith("project.") and (
        disallowed(files) or preview_only or not (ctx["worker"] or re.search(files, text, re.I))
    ):
        raise ValueError("用户未授权文件写入。")
