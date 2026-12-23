"""Freeze the chosen engine and project at intake. Safety checks never generate content."""

import re
from pathlib import Path

from ...engines.intent_resolution import extract_constraints
from .contracts import uid
from .providers import Provider

_MAX_IMAGES = 4
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"})
_FILE_EXTS = r"txt|lua|luau|json|md|csv|py|js|ts|tsx|jsx|css|html|cs|gd|toml|yaml|yml"
_ASCII_FILE_RE = re.compile(
    rf"(?<![A-Za-z0-9_./\\-])(?:\./)?([A-Za-z0-9_][A-Za-z0-9_./\\-]*\.(?:{_FILE_EXTS}))(?![A-Za-z0-9_])",
    re.I,
)
_QUOTED_FILE_RE = re.compile(
    rf"[`\"'「『]([^`\"'「」『』\r\n]+?\.(?:{_FILE_EXTS}))[`\"'」』]",
    re.I,
)
_IMAGE_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_./\\-])(?:\./)?([A-Za-z0-9_][A-Za-z0-9_./\\-]*\.(?:png|jpg|jpeg|webp|bmp|gif))(?![A-Za-z0-9_])",
    re.I,
)
_QUOTED_IMAGE_RE = re.compile(
    r"[`\"'「『]([^`\"'「」『』\r\n]+?\.(?:png|jpg|jpeg|webp|bmp|gif))[`\"'」』]",
    re.I,
)
_QUOTED_LITERAL_RE = re.compile(r"「[^」]*」|“[^”]*”|\"[^\"]*\"|'[^']*'|`[^`]*`")
_CLAUSE_SPLIT_RE = re.compile(r"[，,。；;！!\n]+")
_NEGATION_RE = re.compile(
    r"(?:^|[\s，,；;])(?:请|先|请先)?(?:不要|不允许|不得|禁止|不许|不准|勿|不用|无需|别|不需要)|"
    r"\b(?:do\s+not|don't|never)\b",
    re.I,
)
_RESTRICTIVE_PIVOT_RE = re.compile(
    r"(?=(?:只|仅|改为|改成|只需|只需要|\bonly\b|\bjust\b))",
    re.I,
)
_MUTATION_VERB_RE = re.compile(
    r"(?:创建|新建|写入?|编写|修改|改动?|更新|覆盖|替换|编辑|删除|移除|生成|制作|建立|添加|新增|插入|重命名|"
    r"放置|摆放|放到|放入|落地|精修|调整|改成|改为|做成|加上|去掉|保存|搭建|"
    r"做[一两三四五六七八九十\d个把块堆颗张座栋间辆艘套]|来[个把块堆颗张座栋间辆艘套]|"
    r"\b(?:create|write|edit|modify|update|patch|delete|remove|build|generate|place|add|save|rename)\b)",
    re.I,
)
_READ_ONLY_ACTION_RE = re.compile(
    r"先不(?:做|改|写|动)|只(?:看|读|讨论|分析|回答|检查|查看|解释|阅读)|\bread[- ]?only\b",
    re.I,
)
_QUESTION_QA_RE = re.compile(
    r"(?:什么是|什么意思|的含义|怎么才能|如何|为什么|请问|解释|说明一下|介绍|描述|原样返回|原样输出|复述|"
    r"\b(?:what\s+is|explain|describe|how\s+to|why)\b)",
    re.I,
)
_POLITE_ACTION_RE = re.compile(
    r"^(?:请问|请|麻烦|劳驾|能否|能不能|可以|可不可以|帮我|给我|替我|"
    r"(?:could|can|would)\s+you|please)\s*"
    r"(?:帮我|给我|替我|请)?[^？?]*",
    re.I,
)
_CANCEL_RE = re.compile(
    r"^(?:好吧|嗯|哦|那|请|先)?[，,、\s]*"
    r"(?:取消|改口取消|算了|不要了|不用了|不用做(?:了)?|不要做(?:了)?|别做(?:了)?|先不做(?:了)?|"
    r"不执行(?:了)?|放弃(?:吧)?|作废|cancel|never\s*mind|abort|forget\s+it)(?:吧|啦|了)?"
    r"(?:[，,、\s]*(?:取消|算了|不要了|不用了|(?:不要|不用|别)(?:创建|修改|写入|执行|做)?了?)(?:吧|啦|了)?)*"
    r"[。！!，,、\s]*(?:吧|啦|了|谢谢|thanks)?[。！!\s]*$",
    re.I,
)
_CONFIRM_RE = re.compile(
    r"^(?:嗯|哦|好吧|那)?[，,、\s]*"
    r"(?:确认|确定|同意|批准|可以|好(?:的|吧)?|行(?:吧|的)?|没问题|是的|对(?:的)?|继续|执行(?:吧)?|照做|"
    r"按(?:你说的|这个|刚才说的|上面说的)(?:做|来|执行|办)?|就按(?:你说的|这个|刚才说的|上面说的)(?:做|来|执行|办)?|"
    r"yes|yep|yeah|ok(?:ay)?|confirm(?:ed)?|proceed|go\s+ahead|do\s+it|sounds?\s+good)"
    r"(?:[，,、\s]+(?:就按(?:你说的|这个|刚才说的|上面说的)(?:做|来|执行|办)?|"
    r"按(?:你说的|这个|刚才说的|上面说的)(?:做|来|执行|办)?|继续(?:吧)?|执行(?:吧)?|开始(?:吧)?|"
    r"可以(?:吧)?|没问题|谢谢|吧|啦|啊|please|thanks|go\s+ahead|proceed|do\s+it))*"
    r"[。！!~～\s]*$",
    re.I,
)


def _normalize_rel_path(path):
    raw = str(path or "").strip().strip("`\"'「」『』").replace("\\", "/")
    while raw.startswith("./"):
        raw = raw[2:]
    return raw.lstrip("/")


def _is_cancel(text):
    raw = str(text or "").strip()
    if not raw:
        return False
    return bool(_CANCEL_RE.match(raw))


def _is_confirm(text):
    raw = str(text or "").strip()
    if not raw:
        return False
    return bool(_CONFIRM_RE.match(raw))


def _split_clauses(text):
    segments = []
    for chunk in _CLAUSE_SPLIT_RE.split(str(text or "")):
        chunk = chunk.strip()
        if not chunk:
            continue
        if _NEGATION_RE.search(chunk) and re.search(r"(?:只|仅|改为|改成|只需|只需要|\bonly\b|\bjust\b)", chunk, re.I):
            parts = _RESTRICTIVE_PIVOT_RE.split(chunk)
            for part in parts:
                part = part.strip()
                if part:
                    segments.append(part)
        else:
            segments.append(chunk)
    return segments


def _clause_is_negated(clause):
    return bool(_NEGATION_RE.search(clause))


def _has_scoped_positive_action(text):
    raw = str(text or "").strip()
    if not raw:
        return False
    clauses = _split_clauses(raw)
    if any(not _clause_is_negated(c) and _MUTATION_VERB_RE.search(_strip_quoted(c)) for c in clauses):
        # For a question/polite turn, still reject pure how/what/why/explain questions.
        if re.search(r"[?？]\s*[。！!？?]*$", raw) or re.match(r"^(?:是否|能否|能否帮|会不会|可不可以|可以)", raw):
            if _QUESTION_QA_RE.search(raw):
                return False
            return bool(_POLITE_ACTION_RE.match(raw) and _MUTATION_VERB_RE.search(_strip_quoted(raw)))
        return True
    return False


def _strip_quoted(text):
    return _QUOTED_LITERAL_RE.sub(" ", str(text or ""))


def extract_scoped_file_targets(text):
    """Extract normalized relative file targets from positive (non-negated) clauses."""
    found = []
    seen = set()
    for clause in _split_clauses(text):
        if _clause_is_negated(clause):
            continue
        if _READ_ONLY_ACTION_RE.search(clause):
            continue
        matches = []
        for m in _QUOTED_FILE_RE.finditer(clause):
            matches.append(m.group(1))
        for m in _ASCII_FILE_RE.finditer(clause):
            matches.append(m.group(1))
        for raw in matches:
            norm = _normalize_rel_path(raw)
            key = norm.lower()
            if norm and key not in seen:
                seen.add(key)
                found.append(norm)
    return found


def _collect_image_refs(text, root):
    refs = []
    root_resolved = root.resolve()
    candidates = [m.group(1) for m in _QUOTED_IMAGE_RE.finditer(text)]
    candidates.extend(m.group(1) for m in _IMAGE_REF_RE.finditer(text))
    for raw in candidates:
        norm = _normalize_rel_path(raw)
        if not norm:
            continue
        cand = (root_resolved / norm).resolve()
        if cand.is_relative_to(root_resolved) and cand.is_file() and cand.suffix.lower() in _IMAGE_EXTS:
            refs.append(cand)
    return refs


def _valid_image_file(raw_path):
    if not raw_path:
        return None
    try:
        cand = Path(str(raw_path))
        if cand.is_file() and cand.suffix.lower() in _IMAGE_EXTS and cand.stat().st_size > 0:
            return cand.resolve()
    except OSError:
        return None
    return None


def _resolve_selection_and_images(agent, req, project, sid, root, text):
    picks = []
    selection_details = []
    images = []
    seen_images = set()

    def _add_image(path):
        if path is None or len(images) >= _MAX_IMAGES:
            return False
        key = str(path.resolve())
        if key not in seen_images:
            seen_images.add(key)
            images.append(path.resolve())
        return True

    for pick_id in req.get("pick_ids") or []:
        p = agent.db.get_pick(pick_id)
        snap = agent.db.get_snapshot(p["snapshot_id"]) if p else None
        if (
            not p
            or not snap
            or p.get("project_id") != project["id"]
            or snap.get("project_id") != project["id"]
            or snap.get("session_id") not in ("", None, sid)
        ):
            raise ValueError("选区不属于当前工程或会话。")
        anchor = p.get("anchor") or {}
        candidate_raws = [p.get("crop_path"), p.get("annotated_path"), snap.get("image_path")]
        declared = [r for r in candidate_raws if isinstance(r, str) and r.strip()]
        chosen_img = None
        for raw in declared:
            chosen_img = _valid_image_file(raw)
            if chosen_img is not None:
                break
        if declared and chosen_img is None:
            raise ValueError("选区引用的图片文件已缺失或已过期，请重新选取。")
        attached = False
        if chosen_img is not None:
            attached = _add_image(chosen_img)
        label = (
            anchor.get("label")
            or ((anchor.get("primary") or {}).get("hitInstance") or {}).get("fullName")
            or ((anchor.get("primary") or {}).get("ownerModel") or {}).get("fullName")
            or snap.get("title")
            or ""
        )
        picks.append(p)
        selection_details.append(
            dict(
                pickId=p.get("id", pick_id),
                snapshotId=p.get("snapshot_id", ""),
                source=snap.get("source", ""),
                kind=p.get("kind", ""),
                u=p.get("u"),
                v=p.get("v"),
                box=p.get("box"),
                anchor=anchor,
                label=str(label),
                imageAttached=attached,
            )
        )

    root_resolved = root.resolve()
    for item in req.get("mentioned_files") or []:
        raw = item.get("path") if isinstance(item, dict) else item
        if not isinstance(raw, str) or not raw.strip():
            continue
        norm = _normalize_rel_path(raw)
        if not norm:
            continue
        try:
            cand = (root_resolved / norm).resolve()
            if cand.is_relative_to(root_resolved) and cand.is_file() and cand.suffix.lower() in _IMAGE_EXTS:
                _add_image(cand)
        except OSError:
            continue

    for ref in _collect_image_refs(text, root_resolved):
        _add_image(ref)

    return picks, selection_details, tuple(images)


def _is_existing_request(journal, sid, request):
    if not journal or not hasattr(journal, "connect") or not request:
        return False
    try:
        with journal.connect() as c:
            row = c.execute(
                "SELECT 1 FROM agent_runs WHERE session=? AND request=?",
                (sid, request),
            ).fetchone()
        return row is not None
    except Exception:
        return False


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
    text = req["user_text"].strip()
    if not text:
        raise ValueError("需要用户原始指令。")
    picks, selection_details, images = _resolve_selection_and_images(agent, req, project, sid, root, text)
    cfg_engine = cfg["engine"]
    provider = req.get("provider_override") or cfg_engine.get("provider") or sess.get("provider")
    if not provider:
        raise ValueError("请先选择模型通道。")
    model = req.get("model_override") or (
        cfg_engine.get("model") if cfg_engine.get("provider") == provider else ""
    )
    effort = req.get("effort_override") or cfg_engine.get("effort") or "high"
    client = Provider(cfg_engine, provider, model, effort)
    if images and not client.supports_images():
        raise ValueError(
            f"当前模型通道 {client.binding.provider} / {client.binding.model} 不支持图片输入，"
            "请切换到支持视觉的模型或移除图片选区。"
        )
    request = req.get("request_id") or uid("request")
    if not isinstance(request, str) or not 1 <= len(request) <= 180:
        raise ValueError("无效请求编号。")

    journal = getattr(agent, "journal", None)
    active_pending = None
    pending_cancelled = False
    if journal and hasattr(journal, "get_active_pending_plan"):
        pending = journal.get_active_pending_plan(sid, project["id"])
        if pending and not _is_existing_request(journal, sid, request):
            if _is_cancel(text):
                journal.cancel_pending_plan(sid, project["id"], reason="cancelled")
                pending_cancelled = True
            elif _is_confirm(text):
                active_pending = pending
            else:
                journal.cancel_pending_plan(sid, project["id"], reason="superseded")

    constraints = extract_constraints(text)
    if active_pending and not constraints and active_pending.get("constraints"):
        constraints = list(active_pending["constraints"])
    effective_text = str(active_pending.get("originalText") or text) if active_pending else text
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
        selectionDetails=selection_details,
        images=images,
        activePendingPlan=active_pending,
        pendingPlanCancelled=pending_cancelled,
        scopedFileTargets=extract_scoped_file_targets(effective_text),
        modelContext=req.get("model_context") or {},
        modelFrames=bool(req.get("model_frames")),
        dataDir=agent.db.path.parent.resolve(),
        context_ok=current,
        studioId="",
        studioFile="",
        constraints=constraints,
        instruction=text,
        focusedPartPaths=req.get("focused_part_paths") or [],
    )
    return ctx, client


def read_only(ctx):
    # Denials are supplemental brakes, never a permission grant or an action parser.
    if ctx.get("mode", "agent") != "agent":
        return True
    if ctx.get("activePendingPlan"):
        lines = str(ctx.get("instruction") or "").splitlines()
        extra = "\n".join(lines[1:]).strip()
        if extra and _READ_ONLY_ACTION_RE.search(extra):
            return True
        return False
    text = str(ctx.get("instruction") or "").strip()
    if not text:
        return True
    if _READ_ONLY_ACTION_RE.search(text):
        return True
    if _is_cancel(text):
        return True
    if _has_scoped_positive_action(text):
        return False
    return bool(
        re.search(
            r"^(?:请|先|请先)?(?:不要|别|不用|禁止|不许|不准|勿|不需要)|"
            r"^(?:请|麻烦|帮我)?(?:什么是|解释|说明一下|介绍|请问|是否|能否|会不会|可不可以|如何|怎么才能)|"
            r"(?:是什么(?:意思)?|的含义|可以吗|能否|会不会|行吗|是否|[?？])\s*[。！!？?]*$|"
            r"^(?:do not|don't|never)\b",
            text,
            re.I,
        )
    )


def expected_delivery(ctx):
    """Return 'mutation' when explicit creation/editing is requested, else 'answer'."""
    if ctx.get("mode", "agent") != "agent":
        return "answer"
    if ctx.get("activePendingPlan"):
        pending = ctx["activePendingPlan"]
        pending_text = str(pending.get("originalText") or "").strip()
        if pending_text:
            synthetic = {**ctx, "activePendingPlan": None, "instruction": pending_text}
            return expected_delivery(synthetic)
        scope = pending.get("scope") or {}
        if scope.get("tools") or scope.get("targets") or scope.get("files") or scope.get("paths"):
            return "mutation"
        return "answer"
    if read_only(ctx):
        return "answer"
    text = str(ctx.get("instruction") or "").strip()
    if not text:
        return "answer"
    # Echo/verbatim requests like "请把首行原样返回：Hello-809" are answers even if payload has verbs.
    if re.search(r"(?:原样返回|原样输出|逐字返回|复述|echo\s+verbatim)", text, re.I):
        return "answer"
    if re.search(r"(?:描述|看看|识别|说明).*(?:颜色|图片|截图|选区|画面)", text, re.I) and not any(
        not _clause_is_negated(c) and _MUTATION_VERB_RE.search(_strip_quoted(c)) for c in _split_clauses(text)
    ):
        return "answer"
    if _QUESTION_QA_RE.search(_strip_quoted(text)) and not _has_scoped_positive_action(text):
        return "answer"
    for clause in _split_clauses(text):
        if _clause_is_negated(clause) or _READ_ONLY_ACTION_RE.search(clause):
            continue
        cleaned = _strip_quoted(clause)
        if _MUTATION_VERB_RE.search(cleaned):
            return "mutation"
    return "answer"


def check_write(ctx, name, args=None):
    if not ctx["context_ok"]() or read_only(ctx):
        raise ValueError("只读请求、指令或目标已改变，禁止写入。")
    raw_text = str(ctx.get("instruction") or "")
    pending = ctx.get("activePendingPlan")
    plan_scope = (pending.get("scope") or {}) if pending else {}
    if pending:
        allowed_tools = plan_scope.get("tools")
        if allowed_tools and name not in allowed_tools:
            raise ValueError("当前待办未授权该工具操作。")
        extra_lines = raw_text.splitlines()[1:]
        text = "\n".join([str(pending.get("originalText") or ""), *extra_lines]).strip()
    else:
        text = raw_text

    # Negative clauses name separate destinations. “不写文件” must still prohibit
    # project tools when the same turn explicitly asks for a Studio operation.
    negative = r"(?:不要|不允许|不得|禁止|不准|别|不|勿|无需)"
    changes = r"(?:直接|再|自动)?(?:动|影响|碰|触碰|改动?|修改|写入?|保存|创建|新建|生成|覆盖|更新|操作|提交|同步|影响|落地)"
    gap = r"(?:到|至|进|任何|其他|别的|本地|当前|真实|这个|现有|工程|项目|的|中|\s)*"
    studio = r"(?:实机|真机|Studio|场景原件|线上工程|真实工程|原场景)"
    files = r"(?:文件|代码|脚本|源码|磁盘|file|script|code|\.(?:" + _FILE_EXTS + r")\b)"

    def disallowed(target):
        return bool(
            re.search(negative + changes + gap + target, text, re.I)
            or re.search(target + r"\s*" + negative + changes, text, re.I)
            or re.search(
                r"(?:do not|don't|never)\s+(?:write|edit|change|touch|modify)(?:\s+(?:in|to|the|any|other|local))*\s+"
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
    if name.startswith("project."):
        scoped_targets = extract_scoped_file_targets(text)
        plan_targets = []
        if pending:
            for key in ("files", "targets", "paths"):
                vals = plan_scope.get(key)
                if isinstance(vals, (list, tuple, set)):
                    for v in vals:
                        if isinstance(v, str) and v.strip():
                            plan_targets.append(_normalize_rel_path(v))
            single_target = plan_scope.get("target")
            if isinstance(single_target, str) and re.search(rf"\.(?:{_FILE_EXTS})$", single_target, re.I):
                plan_targets.append(_normalize_rel_path(single_target))
        clauses = _split_clauses(text)
        has_neg_clause = any(_clause_is_negated(c) for c in clauses)
        has_restrictive_file = any(
            not _clause_is_negated(c)
            and re.search(r"(?:只|仅|\bonly\b|\bjust\b)", c, re.I)
            and extract_scoped_file_targets(c)
            for c in clauses
        )
        has_positive_file_clause = any(
            not _clause_is_negated(c)
            and _MUTATION_VERB_RE.search(_strip_quoted(c))
            and re.search(files, c, re.I)
            for c in clauses
        )
        allowed_files = None
        if plan_targets:
            allowed_files = list(dict.fromkeys(plan_targets))
        elif scoped_targets and (pending or has_neg_clause or has_restrictive_file):
            allowed_files = scoped_targets
        if preview_only or not (ctx["worker"] or re.search(files, text, re.I) or allowed_files):
            raise ValueError("用户未授权文件写入。")
        if disallowed(files) and not (scoped_targets and has_positive_file_clause):
            raise ValueError("用户未授权文件写入。")
        if allowed_files is not None and isinstance(args, dict) and "path" in args:
            requested_path = _normalize_rel_path(args.get("path"))
            allowed_norm = {p.lower() for p in allowed_files}
            if not requested_path or requested_path.lower() not in allowed_norm:
                raise ValueError(f"仅允许操作授权目标文件：{', '.join(allowed_files)}。")
