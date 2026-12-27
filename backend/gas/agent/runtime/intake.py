"""Freeze engine, project, explicit mode, attachments and task at intake. No text parsing."""

from pathlib import Path

from . import authz
from .contracts import digest, uid
from .g0_contracts import (
    ScopeRef,
    current_scope_boot_id,
    current_scope_epoch,
    make_root_identity,
    normalize_engine_kind,
    observe_scope_epoch,
    resolve_engine_feature_flags,
)
from .providers import Provider

_MAX_IMAGES = 4
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"})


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


def _resolve_selection_and_images(agent, req, project, sid, root, data_dir):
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
    data_resolved = data_dir.resolve()
    for field in ("mentioned_files", "reference_images", "attached_images"):
        for item in req.get(field) or []:
            raw = item.get("path") if isinstance(item, dict) else item
            if not isinstance(raw, str) or not raw.strip():
                continue
            try:
                raw_path = Path(raw)
                cand = (
                    raw_path.resolve()
                    if raw_path.is_absolute()
                    else (root_resolved / authz.normalize_rel_path(raw)).resolve()
                )
                in_root = cand.is_relative_to(root_resolved)
                in_data = field != "mentioned_files" and cand.is_relative_to(data_resolved)
                if (in_root or in_data) and cand.is_file() and cand.suffix.lower() in _IMAGE_EXTS:
                    _add_image(cand)
            except (OSError, ValueError):
                continue

    return picks, selection_details, tuple(images)


def resolve(agent, req):
    sid = req["session_id"]
    sess = agent.db.get_session(sid)
    if not sess:
        raise ValueError("当前会话已失效。")
    cfg = agent.config_store.load()
    project = agent.config_store.get_project(sess["project_id"])
    if not project or not project.get("root") or req.get("project_id") not in (None, "", project["id"]):
        raise ValueError("工程与会话不一致。")
    worker = bool(req.get("is_worker") or req.get("worker"))
    root = Path(req.get("project_root_override") or project["root"]).resolve()
    if not root.is_dir():
        raise ValueError("工程目录已失效，请重新选择工程。")

    project_snapshot = dict(project)
    project_binding_digest = digest(project_snapshot)
    read_only_probe = bool(req.get("read_only_probe"))
    is_interactive = not worker and not read_only_probe
    scope_tracker = getattr(agent, "scope_epoch_tracker", None)

    def _base_current():
        live = agent.db.get_session(sid)
        live_project = agent.config_store.get_project(project["id"])
        return bool(
            live
            and live["project_id"] == project["id"]
            and root.is_dir()
            and live_project == project_snapshot
            and digest(live_project or {}) == project_binding_digest
            and (
                worker
                or read_only_probe
                or (
                    agent.config_store.load().get("activeProjectId") == project["id"]
                    and getattr(agent, "get_active_session", lambda: None)() in (None, "", sid)
                )
            )
            and not agent.steer_broker.has_pending(sid)
        )

    if not _base_current():
        raise ValueError("当前项目或会话已改变，请确认后再提交。")
    text = req["user_text"].strip()
    if not text:
        raise ValueError("需要用户原始指令。")
    data_dir = agent.db.path.parent.resolve()
    picks, selection_details, images = _resolve_selection_and_images(
        agent, req, project, sid, root, data_dir
    )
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
    active_task = None
    if journal and hasattr(journal, "get_active_task"):
        active_task = journal.get_active_task(sid, project["id"])
    active_pending = None
    if journal and hasattr(journal, "get_active_pending_plan"):
        active_pending = journal.get_active_pending_plan(sid, project["id"])
    approval_id = str(req.get("approval_id") or "").strip()
    approval = None
    if approval_id and journal and hasattr(journal, "get_approval"):
        approval = journal.get_approval(approval_id)

    engine_kind = normalize_engine_kind(
        project.get("engineKind")
        or project.get("engine_kind")
        or project.get("kind")
        or "roblox"
    )
    flags = resolve_engine_feature_flags(engine_kind, cfg, project_id=project["id"])
    web_enabled = flags["webEnabled"]
    mini_enabled = flags["miniEnabled"]
    mini_export_enabled = flags["miniExportEnabled"]
    memory_enabled = flags["memoryEnabled"]
    memory_mode = flags["memoryMode"]
    raw_mem_table = cfg.get("projectMemorySettings")
    proj_mem_slot = raw_mem_table.get(project["id"]) if isinstance(raw_mem_table, dict) else None
    memory_explicitly_disabled = bool(
        (
            isinstance(proj_mem_slot, dict)
            and (
                proj_mem_slot.get("enabled") is False
                or str(proj_mem_slot.get("mode") or "").strip().lower() == "off"
            )
        )
        or cfg.get("memoryEnabled") is False
        or str(cfg.get("memoryMode") or "").strip().lower() == "off"
        or (
            isinstance(cfg.get("memory"), dict)
            and (
                cfg["memory"].get("enabled") is False
                or str(cfg["memory"].get("mode") or "").strip().lower() == "off"
            )
        )
        or req.get("memory_enabled") is False
        or req.get("memoryEnabled") is False
    )
    root_identity = make_root_identity(root)
    scope_epoch, binding_rev = observe_scope_epoch(
        project_id=project["id"],
        engine_kind=engine_kind,
        root_identity=root_identity,
        session_id=sid,
        project_binding=project_snapshot,
        tracker=scope_tracker,
        advance=is_interactive,
    )
    captured_epoch = scope_epoch
    captured_boot_id = current_scope_boot_id(scope_tracker)

    def current():
        if not _base_current():
            return False
        if is_interactive:
            if current_scope_epoch(scope_tracker) != captured_epoch:
                return False
            if current_scope_boot_id(scope_tracker) != captured_boot_id:
                return False
        return True

    source_revision = ""
    if engine_kind in ("web", "mini_wx", "mini_tt") and root and root.is_dir():
        try:
            from ...engines.web.builder import _compute_source_revision

            source_revision = _compute_source_revision(root)
        except Exception:
            source_revision = ""
    scope_ref = ScopeRef(
        projectId=project["id"],
        engineKind=engine_kind,
        target=engine_kind,
        sessionId=sid,
        sourceRevision=source_revision,
        scopeEpoch=captured_epoch,
        rootIdentity=root_identity,
        bindingRev=binding_rev,
    )

    ctx = dict(
        sessionId=sid,
        projectId=project["id"],
        root=root,
        projectRoot=str(root),
        rootIdentity=root_identity,
        engineKind=engine_kind,
        sourceRevision=source_revision,
        scopeEpoch=captured_epoch,
        scopeBootId=captured_boot_id,
        bindingRev=binding_rev,
        scopeRef=scope_ref.to_dict(),
        webEnabled=web_enabled,
        miniEnabled=mini_enabled,
        miniExportEnabled=mini_export_enabled,
        memoryEnabled=memory_enabled,
        memoryMode=memory_mode,
        memoryExplicitlyDisabled=memory_explicitly_disabled,
        requestId=request,
        mode=req.get("mode", "agent"),
        previewOnly=bool(req.get("preview_only")),
        origin=req.get("origin") or ("worker" if worker else "chat"),
        allowStudio=bool(req.get("allow_studio", True)) if engine_kind == "roblox" else False,
        worker=worker,
        control=getattr(agent, "control_plane", None),
        selection=picks,
        selectionDetails=selection_details,
        images=images,
        activeTask=active_task,
        activePendingPlan=active_pending,
        pendingPlanCancelled=False,
        approvalId=approval_id,
        approval=approval,
        lockedObjects=[str(x).strip() for x in (req.get("locked_objects") or []) if str(x).strip()],
        lockedPartPaths=[str(x).strip() for x in (req.get("locked_part_paths") or []) if str(x).strip()],
        editableFields=[str(x).strip() for x in (req.get("editable_fields") or []) if str(x).strip()],
        requireApprovalTools=[
            str(x).strip() for x in (req.get("require_approval_tools") or []) if str(x).strip()
        ],
        mentionedFiles=list(req.get("mentioned_files") or []),
        modelContext=req.get("model_context") or {},
        modelFrames=bool(req.get("modelFrames") if "modelFrames" in req else req.get("model_frames")),
        strictFrameAck=bool(
            req.get("strictFrameAck") if "strictFrameAck" in req else req.get("strict_frame_ack", False)
        ),
        steeringSeq=int(
            req.get("steeringSeq")
            if req.get("steeringSeq") is not None
            else (req.get("steering_seq") or 0)
        ),
        **(
            {"cancelToken": req.get("cancelToken") if req.get("cancelToken") is not None else req.get("cancel_token")}
            if (req.get("cancelToken") is not None or req.get("cancel_token") is not None)
            else {}
        ),
        **(
            {"permissionVersion": req.get("permissionVersion")}
            if req.get("permissionVersion") is not None
            else {}
        ),
        **(
            {"frameEpoch": req.get("frameEpoch")}
            if req.get("frameEpoch") is not None
            else {}
        ),
        **(
            {"viewGeneration": req.get("viewGeneration")}
            if req.get("viewGeneration") is not None
            else {}
        ),
        dataDir=data_dir,
        context_ok=current,
        studioId="",
        studioFile="",
        constraints=[],
        instruction=text,
        focusedPartPaths=req.get("focused_part_paths") or [],
    )
    return ctx, client


def read_only(ctx):
    return authz.is_read_only(ctx)


def check_write(ctx, name, args=None, *, approval=None):
    return authz.check_write(ctx, name, args, approval=approval)
