"""Freeze engine, project, explicit mode, attachments and task at intake. No text parsing."""

from copy import deepcopy
from pathlib import Path
from typing import Any

from ..runtime_policy import resolve_model_binding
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


def _pick_key(req: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in req and req[key] is not None:
            return req[key]
    return default


def _norm_str_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        val = raw.strip()
        return [val] if val else []
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return []
    out: list[str] = []
    for item in raw:
        s = str(item or "").strip()
        if s and s not in out:
            out.append(s)
    return out


def _norm_approvals(raw: Any) -> dict[str, Any] | list[Any]:
    if raw is None:
        return []
    if isinstance(raw, dict):
        return deepcopy(raw)
    if isinstance(raw, (list, tuple)):
        return [deepcopy(x) for x in raw]
    return []


def extract_turn_constraints(req: dict[str, Any]) -> dict[str, Any]:
    """Extract a normalized, deep-copied permission and runtime constraint snapshot from a turn request."""
    if not isinstance(req, dict):
        raise ValueError("请求必须为字典对象。")

    project_id = str(_pick_key(req, "project_id", "projectId", default="") or "").strip()
    session_id = str(_pick_key(req, "session_id", "sessionId", default="") or "").strip()
    mode = str(_pick_key(req, "mode", default="agent") or "agent").strip() or "agent"
    preview_only = bool(_pick_key(req, "preview_only", "previewOnly", default=False))
    explicit_read_only = bool(_pick_key(req, "read_only", "readOnly", default=False))
    read_only_effective = bool(mode != "agent" or preview_only or explicit_read_only)

    raw_allow_studio = _pick_key(req, "allow_studio", "allowStudio", default=None)
    allow_studio = True if raw_allow_studio is None else bool(raw_allow_studio)

    raw_model_frames = _pick_key(req, "modelFrames", "model_frames", default=False)
    model_frames = bool(raw_model_frames)
    raw_strict_ack = _pick_key(req, "strictFrameAck", "strict_frame_ack", default=False)
    strict_frame_ack = bool(raw_strict_ack)

    raw_sel = _pick_key(req, "selection", default=[])
    selection = deepcopy(list(raw_sel)) if isinstance(raw_sel, (list, tuple)) else []
    raw_sel_details = _pick_key(req, "selection_details", "selectionDetails", default=[])
    selection_details = deepcopy(list(raw_sel_details)) if isinstance(raw_sel_details, (list, tuple)) else []
    raw_pick_ids = _pick_key(req, "pick_ids", "pickIds", default=[])
    pick_ids = deepcopy(list(raw_pick_ids)) if isinstance(raw_pick_ids, (list, tuple)) else []
    raw_focused = _pick_key(req, "focused_part_paths", "focusedPartPaths", default=[])
    focused_part_paths = _norm_str_list(raw_focused)

    active_editor = str(_pick_key(req, "active_editor", "activeEditor", default="") or "").strip()
    raw_model_ctx = _pick_key(req, "model_context", "modelContext", default={})
    model_context = deepcopy(raw_model_ctx) if isinstance(raw_model_ctx, dict) else {}

    locked_fields = _norm_str_list(_pick_key(req, "locked_fields", "lockedFields", default=[]))
    locked_objects = _norm_str_list(_pick_key(req, "locked_objects", "lockedObjects", default=[]))
    locked_part_paths = _norm_str_list(_pick_key(req, "locked_part_paths", "lockedPartPaths", default=[]))
    editable_fields = _norm_str_list(_pick_key(req, "editable_fields", "editableFields", default=[]))
    require_approval_tools = _norm_str_list(
        _pick_key(req, "require_approval_tools", "requireApprovalTools", default=[])
    )
    approvals = _norm_approvals(_pick_key(req, "approvals", default=None))
    approval_id = str(_pick_key(req, "approval_id", "approvalId", default="") or "").strip()

    provider = str(_pick_key(req, "provider_override", "provider", default="") or "").strip()
    model = str(_pick_key(req, "model_override", "model", default="") or "").strip()
    effort = str(_pick_key(req, "effort_override", "effort", default="") or "").strip()

    raw_speed = _pick_key(req, "speed", default=None)
    speed = str(raw_speed).strip() if raw_speed is not None and str(raw_speed).strip() else None

    raw_wf_domain = _pick_key(req, "workflow_domain", "workflowDomain", default=None)
    workflow_domain = str(raw_wf_domain).strip() if raw_wf_domain is not None and str(raw_wf_domain).strip() else None

    raw_mentioned = _pick_key(req, "mentioned_files", "mentionedFiles", default=[])
    mentioned_files = deepcopy(list(raw_mentioned)) if isinstance(raw_mentioned, (list, tuple)) else []
    raw_ref_imgs = _pick_key(req, "reference_images", "referenceImages", default=[])
    reference_images = deepcopy(list(raw_ref_imgs)) if isinstance(raw_ref_imgs, (list, tuple)) else []
    raw_att_imgs = _pick_key(req, "attached_images", "attachedImages", default=[])
    attached_images = deepcopy(list(raw_att_imgs)) if isinstance(raw_att_imgs, (list, tuple)) else []

    raw_mem = _pick_key(req, "memory_enabled", "memoryEnabled", default=None)
    memory_enabled = bool(raw_mem) if raw_mem is not None else None
    is_worker = bool(_pick_key(req, "is_worker", "worker", default=False))
    origin = str(_pick_key(req, "origin", default="") or "").strip()

    out: dict[str, Any] = {
        "project_id": project_id,
        "session_id": session_id,
        "mode": mode,
        "preview_only": preview_only,
        "read_only": read_only_effective,
        "allow_studio": allow_studio,
        "model_frames": model_frames,
        "modelFrames": model_frames,
        "strict_frame_ack": strict_frame_ack,
        "strictFrameAck": strict_frame_ack,
        "selection": selection,
        "selection_details": selection_details,
        "pick_ids": pick_ids,
        "focused_part_paths": focused_part_paths,
        "active_editor": active_editor,
        "model_context": model_context,
        "locked_fields": locked_fields,
        "locked_objects": locked_objects,
        "locked_part_paths": locked_part_paths,
        "editable_fields": editable_fields,
        "require_approval_tools": require_approval_tools,
        "approvals": approvals,
        "provider": provider,
        "model": model,
        "effort": effort,
        "mentioned_files": mentioned_files,
        "reference_images": reference_images,
        "attached_images": attached_images,
        "is_worker": is_worker,
    }
    if approval_id:
        out["approval_id"] = approval_id
    if speed is not None:
        out["speed"] = speed
    if workflow_domain is not None:
        out["workflow_domain"] = workflow_domain
    if memory_enabled is not None:
        out["memory_enabled"] = memory_enabled
    if origin:
        out["origin"] = origin
    if req.get("read_only_probe") is not None:
        out["read_only_probe"] = bool(req.get("read_only_probe"))
    if req.get("project_root_override") is not None:
        out["project_root_override"] = str(req.get("project_root_override"))
    for meta_key in ("frameEpoch", "viewGeneration", "permissionVersion"):
        if meta_key in req and req[meta_key] is not None:
            out[meta_key] = deepcopy(req[meta_key])
    return out


def _normalize_steer_notes(steer_notes: list[dict[str, Any]] | tuple[Any, ...]) -> list[dict[str, Any]]:
    if not isinstance(steer_notes, (list, tuple)):
        raise ValueError("steer_notes 必须为列表。")
    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw_note in steer_notes:
        if isinstance(raw_note, str):
            text = raw_note
            note_id = uid("note")
            entry: dict[str, Any] = {"noteId": note_id, "id": note_id, "text": text}
        elif isinstance(raw_note, dict):
            entry = deepcopy(raw_note)
            raw_id = str(raw_note.get("noteId") or raw_note.get("id") or "").strip()
            note_id = raw_id or uid("note")
            if note_id in seen_ids:
                raise ValueError(f"追加指令存在重复 noteId：{note_id}")
            entry["noteId"] = note_id
            entry["id"] = note_id
            entry["text"] = str(raw_note.get("text") or "")
        else:
            raise ValueError("每条追加指令必须为字典或字符串。")
        seen_ids.add(note_id)
        normalized.append(entry)
    return normalized


def build_followup_turn_request(
    parent_request: dict[str, Any],
    steer_notes: list[dict[str, Any]],
    *,
    parent_run_id: str = "",
) -> dict[str, Any]:
    """Build a follow-up turn request that preserves 100% of parent constraints without polluting user_text.

    Guarantees:
    - Never downgrades or forces `speed="fast"`.
    - Keeps original `user_text` verbatim; stores steer notes structurally with unique `noteId`s.
    - Binds fresh child `request_id` with `parentRequestId`, `parentRunId`, and `steerNoteIds`.
    - Ensures follow-up effective permission boundary is equal to or stricter than the parent request.
    """
    parent_constraints = extract_turn_constraints(parent_request)
    normalized_notes = _normalize_steer_notes(steer_notes)
    steer_note_ids = [n["noteId"] for n in normalized_notes]

    parent_request_id = str(
        _pick_key(parent_request, "request_id", "requestId", default="") or ""
    ).strip()
    resolved_parent_run_id = str(
        parent_run_id or _pick_key(parent_request, "run_id", "runId", default="") or ""
    ).strip()
    new_request_id = uid("request")
    while parent_request_id and new_request_id == parent_request_id:
        new_request_id = uid("request")

    raw_parent_text = parent_request.get("user_text")
    if raw_parent_text is None:
        raw_parent_text = parent_request.get("message")
    original_user_text = "" if raw_parent_text is None else str(raw_parent_text)

    raw_parent_steer_seq = _pick_key(parent_request, "steeringSeq", "steering_seq", default=0)
    try:
        parent_steer_seq = int(raw_parent_steer_seq or 0)
    except (TypeError, ValueError):
        parent_steer_seq = 0
    next_steer_seq = parent_steer_seq + len(normalized_notes)

    followup: dict[str, Any] = {
        "project_id": parent_constraints["project_id"],
        "session_id": parent_constraints["session_id"],
        "request_id": new_request_id,
        "parentRequestId": parent_request_id,
        "parentRunId": resolved_parent_run_id,
        "isFollowupTurn": True,
        "user_text": original_user_text,
        "steeringNotes": normalized_notes,
        "steerNoteIds": steer_note_ids,
        "steerMeta": {
            "kind": "steer_followup",
            "parentRequestId": parent_request_id,
            "parentRunId": resolved_parent_run_id,
            "steerNoteIds": list(steer_note_ids),
            "noteCount": len(normalized_notes),
        },
        "steeringSeq": next_steer_seq,
        "mode": parent_constraints["mode"],
        "preview_only": parent_constraints["preview_only"],
        "read_only": parent_constraints["read_only"],
        "allow_studio": parent_constraints["allow_studio"],
        "model_frames": parent_constraints["model_frames"],
        "modelFrames": parent_constraints["modelFrames"],
        "strict_frame_ack": parent_constraints["strict_frame_ack"],
        "strictFrameAck": parent_constraints["strictFrameAck"],
        "selection": deepcopy(parent_constraints["selection"]),
        "selection_details": deepcopy(parent_constraints["selection_details"]),
        "pick_ids": deepcopy(parent_constraints["pick_ids"]),
        "focused_part_paths": deepcopy(parent_constraints["focused_part_paths"]),
        "active_editor": parent_constraints["active_editor"],
        "model_context": deepcopy(parent_constraints["model_context"]),
        "locked_fields": deepcopy(parent_constraints["locked_fields"]),
        "locked_objects": deepcopy(parent_constraints["locked_objects"]),
        "locked_part_paths": deepcopy(parent_constraints["locked_part_paths"]),
        "editable_fields": deepcopy(parent_constraints["editable_fields"]),
        "require_approval_tools": deepcopy(parent_constraints["require_approval_tools"]),
        "approvals": deepcopy(parent_constraints["approvals"]),
        "mentioned_files": deepcopy(parent_constraints["mentioned_files"]),
        "reference_images": deepcopy(parent_constraints["reference_images"]),
        "attached_images": deepcopy(parent_constraints["attached_images"]),
        "provider": parent_constraints["provider"],
        "model": parent_constraints["model"],
        "effort": parent_constraints["effort"],
    }
    if parent_constraints["provider"]:
        followup["provider_override"] = parent_constraints["provider"]
    if parent_constraints["model"]:
        followup["model_override"] = parent_constraints["model"]
    if parent_constraints["effort"]:
        followup["effort_override"] = parent_constraints["effort"]
    if "approval_id" in parent_constraints:
        followup["approval_id"] = parent_constraints["approval_id"]
    if "speed" in parent_constraints:
        followup["speed"] = parent_constraints["speed"]
    if "workflow_domain" in parent_constraints:
        followup["workflow_domain"] = parent_constraints["workflow_domain"]
    if "memory_enabled" in parent_constraints:
        followup["memory_enabled"] = parent_constraints["memory_enabled"]
    if parent_constraints["is_worker"]:
        followup["is_worker"] = True
        followup["worker"] = True
    if "origin" in parent_constraints:
        followup["origin"] = parent_constraints["origin"]
    if "read_only_probe" in parent_constraints:
        followup["read_only_probe"] = parent_constraints["read_only_probe"]
    if "project_root_override" in parent_constraints:
        followup["project_root_override"] = parent_constraints["project_root_override"]
    for meta_key in ("frameEpoch", "viewGeneration", "permissionVersion"):
        if meta_key in parent_constraints:
            followup[meta_key] = deepcopy(parent_constraints[meta_key])
    for tok_key in ("cancelToken", "cancel_token"):
        if tok_key in parent_request and parent_request[tok_key] is not None:
            followup["cancelToken"] = parent_request[tok_key]
            break

    # Verify follow-up boundary is strictly equivalent or stricter than parent.
    followup_constraints = extract_turn_constraints(followup)
    if parent_constraints["read_only"] and not followup_constraints["read_only"]:
        raise ValueError("续轮约束校验失败：只读边界被弱化。")
    if parent_constraints["preview_only"] and not followup_constraints["preview_only"]:
        raise ValueError("续轮约束校验失败：previewOnly 边界被弱化。")
    if parent_constraints["mode"] != "agent" and followup_constraints["mode"] != parent_constraints["mode"]:
        raise ValueError("续轮约束校验失败：非写模式被改变。")
    if not parent_constraints["allow_studio"] and followup_constraints["allow_studio"]:
        raise ValueError("续轮约束校验失败：allowStudio 边界被弱化。")
    if parent_constraints["is_worker"] and not followup_constraints["is_worker"]:
        raise ValueError("续轮约束校验失败：worker 边界被弱化。")
    if parent_request_id and followup["request_id"] == parent_request_id:
        raise ValueError("续轮约束校验失败：子请求不得复用父 request_id。")
    if followup["user_text"] != original_user_text:
        raise ValueError("续轮约束校验失败：原始 user_text 被污染。")
    return followup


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
    provider = (
        req.get("provider_override")
        or req.get("provider")
        or cfg_engine.get("provider")
        or sess.get("provider")
    )
    if not provider:
        raise ValueError("请先选择模型通道。")
    model = (
        req.get("model_override")
        or req.get("model")
        or (cfg_engine.get("model") if cfg_engine.get("provider") == provider else "")
    )
    raw_speed = _pick_key(req, "speed", default=None)
    speed = str(raw_speed).strip().lower() if raw_speed is not None and str(raw_speed).strip() else None
    effort_override = _pick_key(req, "effort_override", "effortOverride", default=None)
    req_explicit_effort = req.get("effort") if effort_override is None else None
    eff_cfg_engine = dict(cfg_engine)
    explicit_effort_arg: str | None = None
    if req_explicit_effort is not None and str(req_explicit_effort).strip():
        explicit_effort_arg = str(req_explicit_effort).strip()
    elif speed is not None:
        # Per-turn speed choice must not be shadowed by DEFAULT_CONFIG["engine"]["effort"].
        explicit_effort_arg = ""
    channel_cfg = None
    if isinstance(provider, str) and provider.startswith("custom:"):
        cid = provider.split(":", 1)[1]
        channel_cfg = next(
            (
                row
                for row in (cfg_engine.get("customProviders") or ())
                if isinstance(row, dict) and str(row.get("id") or "") == cid
            ),
            None,
        )
    account_scope = _pick_key(req, "account_scope", "accountScope", default=None)
    # Opt in per installation or channel. Never forward credentials from one
    # provider to another, or silently drop visual evidence on text-only routes.
    native = (channel_cfg or {}).get("nativeToolsEnabled", cfg_engine.get("nativeToolsEnabled")) is True
    native = native and not images and not (req.get("model_context") or req.get("modelContext")) and (
        provider in ("openai_compat", "gemini_api")
        or bool(channel_cfg and channel_cfg.get("baseUrl") and channel_cfg.get("protocol") in
                ("openai", "openai_chat", "openai_responses", "anthropic", "anthropic_messages", "gemini", "gemini_native"))
    )
    if native and channel_cfg:
        channel_cfg = dict(channel_cfg)
        channel_cfg["protocol"] = {"openai":"openai_chat", "anthropic":"anthropic_messages",
                                    "gemini":"gemini_native"}.get(channel_cfg["protocol"], channel_cfg["protocol"])
    binding, provider_caps = resolve_model_binding(
        eff_cfg_engine,
        provider=provider,
        model=model,
        effort_override=effort_override,
        explicit_effort=explicit_effort_arg,
        speed=speed,
        session_id=sid,
        channel_cfg=channel_cfg,
        account_scope=account_scope,
        prefer_native=native,
    )
    effort = binding.effort or "high"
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
    has_proj_mem_override = isinstance(proj_mem_slot, dict)
    if req.get("memory_enabled") is False or req.get("memoryEnabled") is False:
        memory_enabled = False
        memory_mode = "off"
    memory_explicitly_disabled = bool(
        req.get("memory_enabled") is False
        or req.get("memoryEnabled") is False
        or (
            has_proj_mem_override
            and (
                proj_mem_slot.get("enabled") is False
                or str(proj_mem_slot.get("mode") or "").strip().lower() == "off"
            )
        )
        or (
            not has_proj_mem_override
            and (
                cfg.get("memoryEnabled") is False
                or str(cfg.get("memoryMode") or "").strip().lower() == "off"
                or (
                    isinstance(cfg.get("memory"), dict)
                    and (
                        cfg["memory"].get("enabled") is False
                        or str(cfg["memory"].get("mode") or "").strip().lower() == "off"
                    )
                )
            )
        )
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

    raw_mode = req.get("mode", "agent")
    mode = str(raw_mode or "agent").strip() or "agent"
    raw_preview_only = bool(
        req.get("previewOnly") if "previewOnly" in req and req.get("previewOnly") is not None else req.get("preview_only")
    )
    explicit_read_only = bool(
        req.get("readOnly") if "readOnly" in req and req.get("readOnly") is not None else req.get("read_only")
    )
    # authz.is_read_only checks (mode != "agent" or previewOnly is True), so force previewOnly when explicit read_only=True.
    effective_preview_only = bool(raw_preview_only or (explicit_read_only and mode == "agent"))
    effective_read_only = bool(mode != "agent" or raw_preview_only or explicit_read_only)
    raw_allow_studio = _pick_key(req, "allow_studio", "allowStudio", default=None)
    allow_studio = (True if raw_allow_studio is None else bool(raw_allow_studio)) if engine_kind == "roblox" else False
    raw_locked_fields = _pick_key(req, "locked_fields", "lockedFields", default=[])
    raw_locked_objects = _pick_key(req, "locked_objects", "lockedObjects", default=[])
    raw_locked_part_paths = _pick_key(req, "locked_part_paths", "lockedPartPaths", default=[])
    raw_editable_fields = _pick_key(req, "editable_fields", "editableFields", default=[])
    raw_require_approval = _pick_key(req, "require_approval_tools", "requireApprovalTools", default=[])
    raw_approvals = _pick_key(req, "approvals", default=None)
    raw_model_context = _pick_key(req, "model_context", "modelContext", default={})
    raw_active_editor = str(_pick_key(req, "active_editor", "activeEditor", default="") or "").strip()
    raw_focused_parts = _pick_key(req, "focused_part_paths", "focusedPartPaths", default=[])
    raw_mentioned_files = _pick_key(req, "mentioned_files", "mentionedFiles", default=[])
    raw_parent_request_id = str(_pick_key(req, "parentRequestId", "parent_request_id", default="") or "").strip()
    raw_parent_run_id = str(_pick_key(req, "parentRunId", "parent_run_id", default="") or "").strip()
    raw_steer_note_ids = _pick_key(req, "steerNoteIds", "steer_note_ids", default=None)
    raw_steering_notes = _pick_key(req, "steeringNotes", "steering_notes", default=None)
    raw_steer_meta = _pick_key(req, "steerMeta", "steer_meta", default=None)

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
        modelBinding=binding.to_dict(),
        providerCapabilities=provider_caps.to_dict(),
        bindingFingerprint=binding.fingerprint(
            project_id=project["id"],
            session_id=sid,
            engine_kind=engine_kind,
        ),
        speed=binding.speed,
        effortSource=binding.effort_source,
        resolvedEffort=binding.effort,
        webEnabled=web_enabled,
        miniEnabled=mini_enabled,
        miniExportEnabled=mini_export_enabled,
        memoryEnabled=memory_enabled,
        memoryMode=memory_mode,
        memoryExplicitlyDisabled=memory_explicitly_disabled,
        requestId=request,
        mode=mode,
        previewOnly=effective_preview_only,
        readOnly=effective_read_only,
        origin=req.get("origin") or ("worker" if worker else "chat"),
        allowStudio=allow_studio,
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
        approvals=_norm_approvals(raw_approvals),
        lockedFields=_norm_str_list(raw_locked_fields),
        lockedObjects=_norm_str_list(raw_locked_objects),
        lockedPartPaths=_norm_str_list(raw_locked_part_paths),
        editableFields=_norm_str_list(raw_editable_fields),
        requireApprovalTools=_norm_str_list(raw_require_approval),
        mentionedFiles=deepcopy(list(raw_mentioned_files)) if isinstance(raw_mentioned_files, (list, tuple)) else [],
        modelContext=deepcopy(raw_model_context) if isinstance(raw_model_context, dict) else {},
        activeEditor=raw_active_editor,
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
        **({"parentRequestId": raw_parent_request_id} if raw_parent_request_id else {}),
        **({"parentRunId": raw_parent_run_id} if raw_parent_run_id else {}),
        **(
            {"steerNoteIds": deepcopy(list(raw_steer_note_ids))}
            if isinstance(raw_steer_note_ids, (list, tuple))
            else {}
        ),
        **(
            {"steeringNotes": deepcopy(list(raw_steering_notes))}
            if isinstance(raw_steering_notes, (list, tuple))
            else {}
        ),
        **(
            {"steerMeta": deepcopy(raw_steer_meta)}
            if isinstance(raw_steer_meta, dict)
            else {}
        ),
        dataDir=data_dir,
        context_ok=current,
        studioId="",
        studioFile="",
        constraints=[],
        instruction=text,
        focusedPartPaths=_norm_str_list(raw_focused_parts),
    )
    return ctx, client


def read_only(ctx):
    return authz.is_read_only(ctx)


def check_write(ctx, name, args=None, *, approval=None):
    return authz.check_write(ctx, name, args, approval=approval)
