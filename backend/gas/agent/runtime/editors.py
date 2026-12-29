"""Workbench tools for the decision loop. Only complete model-supplied batches are applied."""

from __future__ import annotations

import copy
import json
import os
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from .. import editor_tasks as tasks
from ..basic_models import invalidate_mesh_source_if_geometry_changed, save_model
from ..creator_workbench_tools import AssetWorkbenchManager, MapEditorEngine, workbench_service
from ...engines.asset_vfx_workbench import compute_studio_placement_preflight
from .contracts import digest, encode, uid

FRAME_CONTRACT_VERSION = "2"
VALID_DELIVERY_MODES = frozenset({"streaming_incremental", "batch_display", "atomic_final"})
_CORE_REQUIRED_ACK_FIELDS = ("runId", "draftId", "step", "seq")
_STRICT_REQUIRED_ACK_FIELDS = (
    "frameId",
    "requestId",
    "runId",
    "turnId",
    "callId",
    "projectId",
    "sessionId",
    "draftId",
    "step",
    "seq",
)
_OPTIONAL_MATCH_ACK_FIELDS = (
    "frameId",
    "requestId",
    "turnId",
    "callId",
    "projectId",
    "sessionId",
    "editor",
    "draftVersion",
    "contentDigest",
    "batchDigest",
)


def is_realtime_canvas_enabled() -> bool:
    """Feature flag GAMECRAFT_OPT_REALTIME_CANVAS (default ON; 0/false/off/no safely falls back)."""
    raw = os.environ.get("GAMECRAFT_OPT_REALTIME_CANVAS")
    if raw is None:
        return True
    return raw.strip().lower() not in ("0", "false", "off", "no")


def resolve_model_frames_enabled(ctx: dict[str, Any] | None) -> bool:
    """Unified read of canonical camelCase `modelFrames` with backward-compatible `model_frames` fallback."""
    if not isinstance(ctx, dict) or not is_realtime_canvas_enabled():
        return False
    if "modelFrames" in ctx:
        return bool(ctx.get("modelFrames"))
    return bool(ctx.get("model_frames"))


def resolve_delivery_mode(requested: str | None, *, batch_count: int = 1) -> str:
    """Honestly classify frame delivery: never fake mid-turn streaming for atomic/single-response batches."""
    req = str(requested or "").strip()
    if req == "streaming_incremental":
        return "streaming_incremental"
    if req in ("batch_display", "atomic_final"):
        return req
    return "batch_display" if batch_count > 1 else "atomic_final"


def build_model_frame_event(
    ctx: dict[str, Any],
    *,
    step: int,
    title: str,
    parts: list[dict[str, Any]],
    editing: bool,
    base_render_revision: str,
    draft_id: str,
    draft_version: str = "",
    delivery_mode: str = "atomic_final",
    label: str | None = None,
    editor: str = "workbench",
    target: dict[str, Any] | None = None,
    frame_id: str | None = None,
    materials: dict[str, Any] | None = None,
    toon_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a canonical v2 `model_frame` event with separated contentDigest / draftVersion / renderRevision."""
    turn_id = str(ctx.get("turnId") or ctx.get("runId") or "")
    run_id = str(ctx.get("runId") or "")
    call_id = str(ctx.get("callId") or "")
    request_id = str(ctx.get("requestId") or ctx.get("request_id") or turn_id)
    project_id = str(ctx.get("projectId") or "")
    session_id = str(ctx.get("sessionId") or "")
    eff_frame_id = str(frame_id or "").strip() or f"mf_{uuid.uuid4().hex}"
    content_digest = digest(parts)
    eff_mode = delivery_mode if delivery_mode in VALID_DELIVERY_MODES else "atomic_final"
    eff_target = dict(target) if isinstance(target, dict) else {"draftId": draft_id}
    eff_draft_version = str(draft_version or "")
    eff_draft_version_state = "assigned" if eff_draft_version else "unassigned"
    event: dict[str, Any] = {
        "type": "model_frame",
        "contractVersion": FRAME_CONTRACT_VERSION,
        "requestId": request_id,
        "turnId": turn_id,
        "runId": run_id,
        "callId": call_id,
        "projectId": project_id,
        "sessionId": session_id,
        "editor": editor,
        "target": eff_target,
        "seq": step,
        "step": step,
        "draftId": draft_id,
        "frameId": eff_frame_id,
        "title": title,
        "parts": parts,
        "label": label if label is not None else ("调整模型" if editing else "创建模型"),
        "editing": bool(editing),
        # Strictly separated three version values:
        "contentDigest": content_digest,
        "batchDigest": content_digest,
        "draftVersion": eff_draft_version,
        "draftVersionState": eff_draft_version_state,
        "baseRevision": str(base_render_revision or ""),
        # Legacy alias for existing clients/tests:
        "revision": content_digest,
        "deliveryMode": eff_mode,
    }
    if materials is not None:
        event["materials"] = copy.deepcopy(materials)
    if toon_profile is not None:
        event["toonProfile"] = copy.deepcopy(toon_profile)
    return event


def reset_frame_state_for_new_call(ctx: dict[str, Any], new_call_id: str | None = None) -> None:
    """Reset per-call realtime canvas frame cursors so a steered new callId can re-init from step=0.

    Preserves any already-saved draft record (stored under `savedDraft` / `interruptedDrafts`)
    and never mutates persisted storage.
    """
    if not isinstance(ctx, dict):
        return
    prev_draft = ctx.get("modelDraft")
    if isinstance(prev_draft, dict) and prev_draft.get("draftId"):
        interrupted = ctx.setdefault("interruptedDrafts", [])
        if prev_draft.get("draftId") not in [d.get("draftId") for d in interrupted if isinstance(d, dict)]:
            interrupted.append(
                {
                    "draftId": prev_draft.get("draftId"),
                    "versionId": prev_draft.get("versionId"),
                    "callId": ctx.get("callId"),
                }
            )
    for key in (
        "_expectedFrameStep",
        "_modelStep",
        "_previewFrameAcked",
        "_frameRevision",
        "_lastMeshFrameError",
        "modelDraft",
    ):
        ctx.pop(key, None)
    stages = ctx.get("_editorStages")
    if isinstance(stages, dict):
        stages.pop("workbench", None)
    pending = ctx.get("_pendingModelFrames")
    if isinstance(pending, dict):
        pending.clear()
    ctx["canvasVisible"] = False
    ctx["canvasRendered"] = False
    ctx["previewRendered"] = False
    ctx["previewBound"] = False
    if new_call_id:
        ctx["callId"] = str(new_call_id)


def _is_non_negative_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def validate_model_frame_ack(
    event: dict[str, Any],
    ack: Any,
    *,
    base_render_revision: str = "",
    expected_step: int | None = None,
    strict: bool = False,
    acked_keys: set[tuple[str, str, int]] | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Validate a `model_frame_ack` reply against event identity, version separation, order, and duplicates.

    Strict mode is determined solely by the sender event's `contractVersion == "2"` (or explicit
    `strict=True` negotiated capability), never by the ACK's self-reported `contractVersion`.
    """
    step = event.get("step")
    call_id = str(event.get("callId") or "")
    draft_id = str(event.get("draftId") or "")
    ev_draft_version = str(event.get("draftVersion") or "")
    ev_draft_version_state = "assigned" if ev_draft_version else "unassigned"
    dedup_key = (call_id, draft_id, step if _is_non_negative_int(step) else -1)
    empty_info: dict[str, Any] = {
        "renderRevision": "",
        "draftVersion": "",
        "draftVersionState": ev_draft_version_state,
        "contentDigest": "",
        "visible": False,
        "duplicate": False,
    }
    if expected_step is not None and step != expected_step:
        return False, "STEP_SKIPPED", empty_info
    if acked_keys is not None and dedup_key in acked_keys:
        return False, "DUPLICATE_ACK", {**empty_info, "duplicate": True}
    if not isinstance(ack, dict):
        return False, "ACK_NOT_DICT", empty_info
    if ack.get("ok") is not True:
        return False, "ACK_NOT_OK", empty_info

    # Sender-controlled strictness: ACK cannot downgrade a v2 frame to legacy validation.
    use_strict = bool(strict or str(event.get("contractVersion") or "") == FRAME_CONTRACT_VERSION)

    # Normalize requestId / request_id alias
    ack_norm = dict(ack)
    if "requestId" not in ack_norm and "request_id" in ack_norm:
        ack_norm["requestId"] = ack_norm["request_id"]

    # Empty or missing core identity fields are always rejected (never treat {ok: true} as drawn!).
    for key in _CORE_REQUIRED_ACK_FIELDS:
        if key not in ack_norm or ack_norm[key] is None:
            return False, f"MISSING_ACK_FIELD:{key}", empty_info
        if key in ("step", "seq") and not _is_non_negative_int(ack_norm[key]):
            return False, f"INVALID_ACK_FIELD_TYPE:{key}", empty_info
        if ack_norm[key] != event.get(key):
            return False, f"ACK_IDENTITY_MISMATCH:{key}", empty_info

    is_content_step = _is_non_negative_int(step) and step >= 1
    claims_visible = ack_norm.get("visible") is True
    require_proof = bool(is_content_step and (use_strict or claims_visible))

    if use_strict or require_proof:
        for key in _STRICT_REQUIRED_ACK_FIELDS:
            if key not in ack_norm or ack_norm[key] is None or (isinstance(ack_norm[key], str) and not ack_norm[key].strip()):
                return False, f"MISSING_STRICT_ACK_FIELD:{key}", empty_info
            if key in ("step", "seq") and not _is_non_negative_int(ack_norm[key]):
                return False, f"INVALID_ACK_FIELD_TYPE:{key}", empty_info
            if ack_norm[key] != event.get(key):
                return False, f"ACK_IDENTITY_MISMATCH:{key}", empty_info

    if require_proof:
        for key in ("editor", "contentDigest"):
            val = ack_norm.get(key)
            ev_val = event.get(key)
            if not isinstance(val, str) or not val.strip():
                return False, f"MISSING_STRICT_ACK_FIELD:{key}", empty_info
            if ev_val not in (None, "") and val != ev_val:
                return False, f"ACK_IDENTITY_MISMATCH:{key}", empty_info

    for key in _OPTIONAL_MATCH_ACK_FIELDS:
        if key in ack_norm:
            val = ack_norm[key]
            ev_val = event.get(key)
            if val is None or (isinstance(val, str) and not val.strip() and isinstance(ev_val, str) and ev_val.strip()):
                return False, f"MISSING_ACK_FIELD:{key}", empty_info
            if ev_val not in (None, "") and val != ev_val:
                return False, f"ACK_IDENTITY_MISMATCH:{key}", empty_info
            if key == "draftVersion" and ev_val == "" and val not in ("", None):
                return False, "ACK_VERSION_MISMATCH:draftVersion", empty_info

    # Separate local renderRevision from draftVersion & contentDigest.
    raw_render_rev = ack_norm["renderRevision"] if "renderRevision" in ack_norm else ack_norm.get("revision")
    if require_proof:
        if not isinstance(raw_render_rev, str) or not raw_render_rev.strip():
            return False, "MISSING_STRICT_ACK_FIELD:renderRevision", empty_info
    render_rev = str(raw_render_rev or "").strip()
    if render_rev:
        if step == 0 and base_render_revision and render_rev != base_render_revision:
            return False, "RENDER_REVISION_MISMATCH", empty_info
        if is_content_step and base_render_revision and render_rev == base_render_revision:
            return False, "RENDER_REVISION_NOT_ADVANCED", empty_info

    parts = event.get("parts")
    visible = bool(
        claims_visible
        and is_content_step
        and isinstance(parts, list)
        and len(parts) > 0
        and render_rev
        and (not base_render_revision or render_rev != base_render_revision)
        and str(ack_norm.get("contentDigest") or "") == str(event.get("contentDigest") or "")
        and bool(str(ack_norm.get("contentDigest") or "").strip())
    )
    ack_draft_version = str(ack_norm.get("draftVersion") or "")
    info = {
        "renderRevision": render_rev,
        "draftVersion": ack_draft_version if ev_draft_version else "",
        "draftVersionState": "assigned" if (ev_draft_version and ack_draft_version) else "unassigned",
        "contentDigest": str(ack_norm.get("contentDigest") or ""),
        "visible": visible,
        "duplicate": False,
    }
    if acked_keys is not None:
        acked_keys.add(dedup_key)
    return True, "ok", info

_PART = (
    "{name:unique string,shape:block|ball|cylinder|cone|wedge,pos:[x,y,z],"
    "size:[w,h,d],color:'#RRGGBB',rot?:[rx,ry,rz] XYZ radians (±2π max per axis),transparency?:0..1}"
    " Y up, center pos, positive size, ground y=0. Cylinder axis Y. Cone is local-only, not placeable in Studio."
)
_EDIT = (
    "{index:zero-based,name:exact original,changed part fields only} or "
    "{index:zero-based,name:exact original,remove:true} or full part with index:'new'"
)
SCHEMAS: dict[str, str] = {
    "model.create": "{title:string,parts?:Part[],batches?:Part[][]} create local draft (1..256 parts, batches for frames). Part=" + _PART,
    "model.patch": "{edits?:Edit[],batches?:Edit[][],baseRevision?:string,draftId?:string,versionId?:string} "
    "edit current model or inspected draft as a new draft. Use stage.edit for linked objects. Edit="
    + _EDIT + ". rot uses XYZ radians (±2π max per axis).",
    "model.list": "{query?:string,limit?:1..50} search saved local drafts by name or id",
    "model.inspect": "{draftId?:string,versionId?:string,cursor?:string} read current model or saved parts (paged) plus materials & rig metadata",
    "model.reopen": "{draftId:string,versionId:string} open saved draft (or read-only historical version snapshot without rolling back current version or manual edits)",
    "model.undo": "{undoToken:string} restore model preview at its verified revision, keep saved copies",
    "stage.read": "{editor:workbench|map|vfx|entity} inspect already open editor before stage.edit. An unopened editor has no snapshot. Creating a new local draft does not require stage.read.",
    "stage.edit": "{editor:workbench|map|vfx|entity,baseRevision:stage.read.revision,edits?:Edit[],patch?:object,parts?:Part[]} preview only. "
    "workbench: edits as model.patch. Part.rot in XYZ radians (±2π max per axis). map: patch {maxItems?:int 1..120,minSpacing?:1..40,"
    "seed?:int 0..999999}, supply parts (1..32 original) for new asset or patch.assetIds:string[] "
    "for requested library assets. vfx: patch dotted keys core.intensity 0.4..2, "
    "sparks.rate 8..70, smoke.opacity 0.05..1, light.range 4..32, <layer>.enabled bool, "
    "<layer>.color #RRGGBB (enable with all fields). entity: patch existing numeric/bool fields.",
    "stage.refine": "{objectId:string,baseRevision:map.revision,edits:Edit[]} "
    "Open one unlocked map preview placement in modeling, edit its parts, return to same map position. "
    "Use objects[].assetId -> geometry[assetId]. Preserve all other placements. Preview only.",
    "stage.undo": "{undoToken:string} restore verified preview only if still at the recorded revision",
}


def _result(summary, data, *, mutated=False, token=None, ok=True):
    return {
        "ok": ok,
        "mutated": mutated,
        "verified": ok,
        "summary": summary,
        "data": data,
        "status": "verified" if ok else "rejected",
        **({"undoToken": token} if token else {}),
    }


def _keys(args, *allowed):
    if not isinstance(args, dict) or args.keys() - set(allowed):
        raise ValueError("参数与工具声明不符。")


def _target(snap):
    return (
        snap.get("targetObjectId") or snap.get("objectId") or "",
        snap.get("targetPath") or snap.get("path") or "",
    )


def _match(before, after):
    if (
        not before.get("revision")
        or before["revision"] != after.get("revision")
        or _target(before) != _target(after)
        or any(
            before.get(k) != after.get(k)
            for k in (
                "project",
                "session",
                "parts",
                "selectedPartName",
                "values",
                "placements",
                "dirty",
                "scaleXYZ",
                "sockets",
                "title",
                "draftId",
                "versionId",
            )
        )
    ):
        raise ValueError("目标、选区或版本已变化，已停止编辑。")


def _parts(snapshot):
    parts = snapshot.get("parts")
    if (
        snapshot.get("truncated")
        or snapshot.get("hasDuplicateNames")
        or not isinstance(parts, list)
        or len(parts) > 256
        or any(
            not isinstance(p, dict)
            or not isinstance(p.get("name"), str)
            or not p["name"].strip()
            or not all(tasks._valid_field(key, p.get(key)) for key in ("pos", "size", "color"))
            for p in parts
        )
        or len({p["name"] for p in parts}) != len(parts)
    ):
        raise ValueError("模型有截断、重名或无效部件，无法安全修改。")
    return parts


def _draft_info(draft):
    parts = draft.get("parts") or []
    preflight = compute_studio_placement_preflight(parts)
    ov = draft.get("manualOverlay") if isinstance(draft.get("manualOverlay"), dict) else {}
    has_manual = bool(ov.get("added") or ov.get("overrides") or ov.get("removed"))
    local_saved = bool(draft.get("localSaved", draft.get("status") == "ready" and bool(parts)))
    info = {key: draft[key] for key in ("draftId", "versionId", "name", "status")} | {
        "partCount": len(parts),
        "draftRevision": max(1, int(draft.get("revision") or 1)),
        "hasManualChanges": has_manual,
        "versionLocked": bool(draft.get("versionLocked", False)),
        "versionCount": len(draft.get("versions") or []),
        "localSaved": local_saved,
        "previewRendered": bool(draft.get("previewRendered", False)),
        "studioApplied": bool(draft.get("studioApplied", False)),
        "studioPlacementPreflight": preflight,
    }
    if draft.get("previousVersionId"):
        info["previousVersionId"] = draft["previousVersionId"]
    if has_manual:
        info["manualOverlaySummary"] = {
            "addedCount": len(ov.get("added") or []),
            "overrideCount": len(ov.get("overrides") or {}),
            "removedCount": len(ov.get("removed") or []),
        }
    return info


def _view(snapshot):
    # Keep local object paths, project/session identifiers and full placement arrays host-side.
    data = {
        k: snapshot[k]
        for k in (
            "editor",
            "title",
            "revision",
            "selectedPartName",
            "parts",
            "isSingleMesh",
            "values",
            "fields",
            "assets",
            "dirty",
        )
        if k in snapshot
    }
    if snapshot.get("editor") == "workbench" and isinstance(snapshot.get("parts"), list):
        data["studioPlacementPreflight"] = compute_studio_placement_preflight(snapshot["parts"])
    if any(_target(snapshot)):
        data["linked"] = True
    if "placements" in snapshot:
        rows = snapshot["placements"]
        data["placementCount"] = len(rows)
        data["objects"] = [
            {k: p.get(k) for k in ("objectId", "name", "pos", "assetId", "locked")} for p in rows
        ]
        data["geometry"] = {p["assetId"]: p["parts"] for p in rows if p.get("parts")}
    return data


def _validate_change(ctx, editor, before, update):
    locked_objects = {str(x).strip() for x in (ctx.get("lockedObjects") or ()) if str(x).strip()}
    locked_part_paths = {str(x).strip() for x in (ctx.get("lockedPartPaths") or ()) if str(x).strip()}
    locked = locked_objects | locked_part_paths
    editable_fields = {str(x).strip() for x in (ctx.get("editableFields") or ()) if str(x).strip()}

    if editor == "workbench":
        after_by_name = {p["name"]: p for p in (update.get("parts") or [])}
        for part in before.get("parts") or []:
            name = part.get("name", "")
            if name in locked or part.get("locked") is True:
                if name not in after_by_name or after_by_name[name] != part:
                    raise ValueError(f"部件「{name}」已锁定，禁止修改。")
    else:
        before_vals = before.get("values") or {}
        after_vals = update.get("values") or {}
        changed_keys = [k for k in (set(before_vals) | set(after_vals)) if before_vals.get(k) != after_vals.get(k)]
        if editable_fields:
            disallowed = [k for k in changed_keys if k not in editable_fields]
            if disallowed:
                raise ValueError(f"字段未在允许编辑范围内：{', '.join(sorted(disallowed))}。")
        for key in changed_keys:
            if key in locked:
                raise ValueError(f"字段「{key}」已锁定，禁止修改。")
        if editor == "map" and "placements" in update and "placements" in before:
            after_objs = {p.get("objectId"): p for p in update["placements"]}
            for obj in before["placements"]:
                oid = obj.get("objectId")
                if obj.get("locked") or oid in locked:
                    if oid not in after_objs or after_objs[oid] != obj:
                        raise ValueError(f"地图对象「{obj.get('name') or oid}」已锁定，禁止修改。")

    # Legacy compatibility only when constraints are explicitly supplied by caller.
    constraints = ctx.get("constraints") or []
    if constraints:
        scope_names = {"预览", "预览草稿", "草稿", "当前预览", "当前画布"} | {
            tasks.EDITORS[editor] + suffix for suffix in ("预览", "草稿", "编辑器", "画布")
        }
        constraints = [
            c for c in constraints if not (c.get("kind") == "only_modify" and c.get("target") in scope_names)
        ]
        if editor == "workbench":
            error = tasks._validate_workbench_constraints_before_apply(
                before["parts"], update["parts"], constraints
            )
        else:
            error = tasks._validate_values_constraints_before_apply(
                editor, before["values"], update["values"], constraints
            )
        if error:
            raise ValueError(error)


class _Call:
    def __init__(self, agent, ctx):
        self.ctx = ctx
        self.control = ctx.get("control") or getattr(agent, "control_plane", None)
        self.scope = tuple(ctx.get(k) for k in ("projectId", "sessionId", "studioId", "studioFile"))
        self.stages = ctx.setdefault("_editorStages", {})
        if ctx.get("modelContext"):
            self.stages.setdefault(ctx["modelContext"].get("editor", "workbench"), ctx["modelContext"])
        self.sent = self.mutated = False
        self.persisted = False
        self.outcome_unknown = False
        self.last_error_code = ""
        self.initial_steering_seq = tasks.read_steering_seq(ctx)
        self.initial_selection = copy.deepcopy(ctx["selection"]) if "selection" in ctx else tasks._UNSET
        mc = ctx.get("modelContext")
        self.initial_selected_part = mc.get("selectedPartName") if isinstance(mc, dict) and "selectedPartName" in mc else tasks._UNSET

    def check(self, stage: str = "workbench"):
        abort = tasks.check_task_guard(
            self.ctx,
            stage=stage,
            initial_steering_seq=self.initial_steering_seq,
            initial_selection=self.initial_selection,
            initial_selected_part=self.initial_selected_part,
        )
        if abort is not None:
            self.last_error_code = str(abort.get("code") or "")
            raise ValueError(str(abort.get("summary") or "工程、会话或指令已变化，停止操作。"))

    @property
    def store(self):
        mgr = workbench_service(AssetWorkbenchManager, self.ctx["dataDir"])
        if hasattr(mgr, "reload_state"):
            mgr.reload_state()
        return mgr

    async def snapshot(self, editor):
        self.check()
        actual = await tasks.read_stage(self.control, list(self.scope[:2]), editor)
        self.check()
        if editor == "workbench":
            _parts(actual)
        return actual

    async def current(self, editor, revision=None):
        if editor not in tasks.EDITORS:
            raise ValueError("未知编辑器。")
        actual = await self.snapshot(editor)
        if editor in self.stages:
            _match(self.stages[editor], actual)
        if revision is not None and revision != actual["revision"]:
            raise ValueError("画布版本不符。")
        if actual.get("draftId"):
            self.check_version(actual)
        self.stages[editor] = actual
        return actual

    def check_version(self, snapshot):
        saved = self.store.get_draft(snapshot["draftId"])
        if not saved or not snapshot.get("versionId") or saved["versionId"] != snapshot["versionId"]:
            raise ValueError("当前画布对应的草稿版本已变化，请重新打开。")

    async def apply(self, before, update):
        editor = before.get("editor", "workbench")
        oid, path = _target(before)
        payload = {
            "editor": editor,
            "revision": before["revision"],
            "jobId": self.ctx["callId"],
            "targetObjectId": oid,
            "targetPath": path,
            **update,
        }
        self.check()
        if before.get("draftId"):
            self.check_version(before)
        if editor == "map" and update.get("placements") == []:
            payload["restoreEmpty"] = True
        self.sent = True
        actual = await tasks.stage_command(
            self.control,
            "agent.stage_apply",
            payload,
            pre_dispatch_check=lambda: tasks.check_task_guard(
                self.ctx,
                stage=f"stage.apply:{editor}",
                initial_steering_seq=self.initial_steering_seq,
                initial_selection=self.initial_selection,
                initial_selected_part=self.initial_selected_part,
            ),
        )
        self.check()
        if (
            not actual.get("revision")
            or actual["revision"] == before["revision"]
            or actual.get("editor", "workbench") != editor
            or _target(actual) != (oid, path)
            or any(actual.get(k) != before.get(k) for k in ("draftId", "versionId"))
            or (actual.get("project"), actual.get("session")) != self.scope[:2]
            or any(actual.get(k) != v for k, v in update.items())
        ):
            raise ValueError("预览回读与提交内容或目标不符。")
        self.sent, self.mutated = False, True
        self.stages[editor] = actual
        return actual

    @contextmanager
    def undo_store(self):
        path = self.ctx["dataDir"] / "agent_preview_undo.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS previews("
                "token TEXT PRIMARY KEY, scope TEXT, editor TEXT, before TEXT, after TEXT)"
            )
            yield db

    def remember(self, before, after):
        # The UI rejects empty replacement arrays. Only offer an inverse it can actually apply.
        if not before or not after or _target(before) != _target(after):
            return None
        editor = after.get("editor", "workbench")
        if (
            editor == "workbench"
            and not after.get("buildJob")
            and (not before["parts"] or before.get("title") != after.get("title"))
        ):
            return None
        token = uid("stage")
        with self.undo_store() as db:
            db.execute(
                "INSERT INTO previews VALUES (?,?,?,?,?)",
                (token, digest(self.scope), editor, encode(before), encode(after)),
            )
        return token

    def remember_draft(self, saved, origin=None):
        """Record a version-checked undo token for a persisted local draft when no live preview exists."""
        if not isinstance(saved, dict) or not saved.get("draftId") or not saved.get("versionId"):
            return None
        pid = str(self.ctx.get("projectId") or "").strip()
        if not pid:
            return None
        token = uid("stage_draft")
        before_doc = {
            "kind": "workbench_draft",
            "projectId": pid,
            "parentDraftId": str((origin or {}).get("draftId") or ""),
            "parentVersionId": str((origin or {}).get("versionId") or ""),
        }
        after_doc = {
            "kind": "workbench_draft",
            "editor": "workbench",
            "projectId": pid,
            "draftId": str(saved["draftId"]),
            "versionId": str(saved["versionId"]),
        }
        with self.undo_store() as db:
            db.execute(
                "INSERT INTO previews VALUES (?,?,?,?,?)",
                (token, digest(self.scope), "workbench", encode(before_doc), encode(after_doc)),
            )
        return token

    async def stage(self, name, args):
        if name in ("stage.undo", "model.undo"):
            _keys(args, "undoToken")
            token = args.get("undoToken")
            if not isinstance(token, str) or not token.startswith("stage_"):
                raise ValueError("请提供预览撤销凭据。")
            with self.undo_store() as db:
                entry = db.execute(
                    "SELECT before,after FROM previews WHERE token=? AND scope=?", (token, digest(self.scope))
                ).fetchone()
            if not entry:
                raise ValueError("预览撤销凭据无效或已过期。")
            before, after = map(json.loads, entry)
            if after.get("kind") == "workbench_draft":
                pid = str(self.ctx.get("projectId") or "").strip()
                if not pid or pid != str(after.get("projectId") or ""):
                    raise ValueError("撤销凭据不属于当前工程，已拒绝跨工程撤销。")
                target_draft_id = str(after.get("draftId") or "").strip()
                expected_vid = str(after.get("versionId") or "").strip()
                res = self.store.archive_or_delete_draft(
                    target_draft_id,
                    expected_version_id=expected_vid,
                    project_id=pid,
                )
                if not res.get("ok"):
                    code = str(res.get("code") or res.get("error") or "").upper()
                    if code == "VERSION_CONFLICT":
                        raise ValueError(f"草稿 {target_draft_id} 已被后续修改，已保留当前修改。")
                    raise ValueError(str(res.get("message") or res.get("error") or "无法撤回本地草稿。"))
                with self.undo_store() as db:
                    db.execute("DELETE FROM previews WHERE token=?", (token,))
                parent_id = str(before.get("parentDraftId") or "").strip()
                parent_vid = str(before.get("parentVersionId") or "").strip()
                if parent_id:
                    parent_draft = self.store.get_draft(parent_id)
                    if parent_draft:
                        self.ctx["modelDraft"] = parent_draft
                    else:
                        self.ctx.pop("modelDraft", None)
                else:
                    self.ctx.pop("modelDraft", None)
                summary = (
                    f"已撤回本地草稿 {target_draft_id}，恢复至上一版草稿 {parent_id}（版本 {parent_vid}）。"
                    if parent_id
                    else f"已撤回并归档本地草稿 {target_draft_id}。"
                )
                return _result(
                    summary,
                    {
                        "draftId": target_draft_id,
                        "archived": True,
                        "restoredDraftId": parent_id,
                        "restoredVersionId": parent_vid,
                    },
                    mutated=True,
                )
            editor = after.get("editor", "workbench")
            if name == "model.undo" and editor != "workbench":
                raise ValueError("撤销凭据不属于建模工作台。")
            current = await self.current(editor, after["revision"])
            _match(after, current)
            update = {k: before[k] for k in ("parts", "values", "placements") if k in before}
            if after.get("buildJob"):
                self.sent = True
                restored = await tasks.stage_command(
                    self.control,
                    "agent.restore_build",
                    dict(
                        editor=editor,
                        revision=current["revision"],
                        jobId=after["buildJob"],
                        draftId=after["draftId"],
                    ),
                )
                _match({**before, "revision": restored.get("revision")}, restored)
                self.sent = False
            else:
                restored = await self.apply(current, update)
            with self.undo_store() as db:
                db.execute("DELETE FROM previews WHERE token=?", (token,))
            if editor == "workbench":
                self.ctx.pop("modelDraft", None)
            return _result("已回读撤销后的预览，另存的草稿保留。", _view(restored), mutated=True)

        if name == "stage.refine":
            _keys(args, "objectId", "baseRevision", "edits")
            if not args.get("baseRevision") or not args.get("objectId"):
                raise ValueError("缺少地图版本或目标编号。")
            before = await self.current("map", args["baseRevision"])
            rows = list(before["placements"])
            hits = [i for i, p in enumerate(rows) if p["objectId"] == args["objectId"]]
            if len(hits) != 1:
                raise ValueError("地图对象缺失或存在重复 objectId，请先消歧后再精修。")
            if rows[hits[0]].get("locked"):
                raise ValueError("地图对象已锁定，禁止精修。")
            i = hits[0]
            target = rows[i]
            original = _parts(target)
            updated = tasks.apply_part_edits(original, {"edits": args["edits"]})
            _validate_change(self.ctx, "workbench", target, {"parts": updated})
            asset = tasks._generated_asset(updated, target["name"])
            rows[i] = {
                **target,
                **{
                    key: asset[key]
                    for key in ("assetId", "assetVersionId", "parts", "footprint", "triangles", "color")
                    if key in asset
                },
            }
            # Ensure pose and all other placements (including same-name neighbors) remain untouched.
            for pose_key in ("objectId", "name", "pos", "rot", "scale", "locked"):
                if rows[i].get(pose_key) != target.get(pose_key):
                    raise ValueError("精修越界改动了原对象身份或位姿。")
            for idx_other, orig_row in enumerate(before["placements"]):
                if idx_other != i and rows[idx_other] != orig_row:
                    raise ValueError("精修越界改动了相邻地图对象。")
            self.check("stage.refine")
            self.sent = True
            actual = await tasks.stage_command(
                self.control,
                "agent.stage_apply",
                dict(
                    editor="map",
                    revision=before["revision"],
                    jobId=self.ctx["callId"],
                    values=before["values"],
                    placements=rows,
                    refineId=target["objectId"],
                ),
                pre_dispatch_check=lambda: tasks.check_task_guard(
                    self.ctx,
                    stage="stage.refine",
                    initial_steering_seq=self.initial_steering_seq,
                    initial_selection=self.initial_selection,
                    initial_selected_part=self.initial_selected_part,
                ),
            )
            self.check()
            if (
                not actual.get("revision")
                or actual.get("revision") == before["revision"]
                or (actual.get("project"), actual.get("session")) != self.scope[:2]
                or actual.get("placements") != rows
                or actual.get("values") != before["values"]
                or actual.get("refined") != target["objectId"]
            ):
                raise ValueError("精修结果或原位回填未核实。")
            self.sent, self.mutated = False, True
            self.stages["map"] = actual
            return _result(
                "已在建模画布精修并原位回填 1 个地图预览对象，其余落点未变，未写入实机。",
                _view(actual),
                mutated=True,
                token=self.remember(before, actual),
            )
        editor = args.get("editor")
        if name == "stage.read":
            _keys(args, "editor")
            return _result("已读取当前预览。", _view(await self.current(editor)))
        if not args.get("baseRevision"):
            raise ValueError("请先 stage.read 并传入 baseRevision。")
        before = await self.current(editor, args["baseRevision"])
        plan = {k: v for k, v in args.items() if k not in ("editor", "baseRevision")}
        engine = None
        if editor == "map":
            engine = workbench_service(MapEditorEngine, self.ctx["dataDir"])
            engine.library.refresh()
        update = tasks._compile(editor, before, plan, engine)
        _validate_change(self.ctx, editor, before, update)
        after = await self.apply(before, update)
        if editor == "workbench":
            self.ctx.pop("modelDraft", None)
        return _result(
            f"已回读{tasks.EDITORS[editor]}预览，未写入实机。",
            _view(after),
            mutated=True,
            token=self.remember(before, after),
        )

    def _draft_raw(self, draft_id):
        if not isinstance(draft_id, str) or not draft_id:
            raise ValueError("缺少 draftId。")
        active_pid = str(self.ctx.get("projectId") or "").strip()
        if active_pid:
            draft, access_err = self.store.check_draft_project_access(draft_id, active_pid)
            if access_err is not None:
                code = str(access_err.get("code") or access_err.get("error") or "WRONG_PROJECT")
                raise ValueError(f"{code}: {access_err.get('detail') or '草稿不属于当前工程或无归属，已停止访问。'}")
        else:
            draft = self.store.get_draft(draft_id)
        if not draft or draft.get("status") != "ready" or not _parts(draft):
            raise ValueError("找不到可编辑的已保存草稿。")
        return draft

    def draft(self, draft_id, version=None):
        draft = self._draft_raw(draft_id)
        known = self.ctx.setdefault("_draftVersions", {})
        cur_vid = draft["versionId"]
        cur_rev = max(1, int(draft.get("revision") or 1))
        if cur_vid != known.get(draft_id, cur_vid) or (
            version is not None and version != cur_vid
        ):
            ov = draft.get("manualOverlay") if isinstance(draft.get("manualOverlay"), dict) else {}
            manual_note = "（检测到未保存人工修改）" if (ov.get("added") or ov.get("overrides") or ov.get("removed")) else ""
            raise ValueError(
                f"草稿版本已变化{manual_note}，当前 versionId={cur_vid}、revision={cur_rev}，请重新读取后再操作。"
            )
        known[draft_id] = cur_vid
        return draft

    async def query(self, name, args):
        if name == "model.list":
            _keys(args, "query", "limit")
            query, limit = args.get("query", ""), args.get("limit", 20)
            if not isinstance(query, str) or type(limit) is not int or not 1 <= limit <= 50:
                raise ValueError("query 应为字符串，limit 应为 1 到 50 的整数。")
            active_pid = self.ctx.get("projectId")
            if active_pid is None:
                matches = []
            else:
                matches = [
                    _draft_info(d)
                    for d in reversed(self.store.list_drafts(project_id=str(active_pid)))
                    if query.casefold() in (d["name"] + " " + d["draftId"]).casefold()
                    and d.get("status") == "ready"
                    and d.get("parts")
                ][:limit]
            return _result(f"已读取 {len(matches)} 份草稿。", {"drafts": matches})

        _keys(args, "draftId", "versionId", "cursor")
        reopen = name == "model.reopen"
        if reopen and (not args.get("draftId") or not args.get("versionId")):
            raise ValueError("请提供 draftId 和 versionId。")
        if reopen and "cursor" in args:
            raise ValueError("model.reopen 不支持 cursor 参数。")
        if not args and not self.ctx.get("modelDraft"):
            return _result("已读取画布模型。", _view(await self.current("workbench")))
        source = args or self.ctx["modelDraft"]
        draft_id = source.get("draftId")
        req_version = source.get("versionId")
        req_cursor = args.get("cursor")
        if reopen:
            if self.ctx.get("_modelStep"):
                raise ValueError("本轮正在展示其他模型，请另起一轮打开草稿。")
            current = self._draft_raw(draft_id)
            cur_vid = current["versionId"]
            cur_rev = max(1, int(current.get("revision") or 1))
            if req_version != cur_vid:
                hist = self.store.get_draft_version(draft_id, req_version)
                if not hist.get("ok"):
                    ov = current.get("manualOverlay") if isinstance(current.get("manualOverlay"), dict) else {}
                    manual_note = (
                        "（检测到未保存人工修改）"
                        if (ov.get("added") or ov.get("overrides") or ov.get("removed"))
                        else ""
                    )
                    raise ValueError(
                        f"草稿版本 {req_version} 不存在或已失效{manual_note}，"
                        f"当前 versionId={cur_vid}、revision={cur_rev}，请重新读取后再操作。"
                    )
                hist_parts = _parts({"parts": hist.get("parts") or []})
                hist_name = str(hist.get("name") or current["name"])
                hist_status = str(hist.get("status") or current.get("status") or "ready")
                preflight = hist.get("studioPlacementPreflight") or compute_studio_placement_preflight(hist_parts)
                # Keep historical reopen strictly read-only: do not overwrite ctx["modelDraft"],
                # ctx["_draftVersions"], current v2, or any unsaved manual overlay.
                data = {
                    "draftId": draft_id,
                    "versionId": hist["versionId"],
                    "name": hist_name,
                    "status": hist_status,
                    "partCount": len(hist_parts),
                    "parts": hist_parts,
                    "revision": hist["versionId"],
                    "draftRevision": None,
                    "currentVersionId": hist.get("currentVersionId") or cur_vid,
                    "currentRevision": hist.get("currentRevision") or cur_rev,
                    "isHistoricalVersion": True,
                    "readOnly": True,
                    "localSaved": True,
                    "previewRendered": False,
                    "studioApplied": False,
                    "studioPlacementPreflight": preflight,
                }
                return _result(
                    f"已按只读历史快照读取版本 {hist['versionId']}（当前版本 {cur_vid} 与未保存手改均保留，未回滚），等待客户端打开预览。",
                    data,
                )
            draft = self.draft(draft_id, req_version)
            self.ctx["modelDraft"] = draft
            data = {
                **_draft_info(draft),
                "parts": draft["parts"],
                "revision": draft["versionId"],
                "isHistoricalVersion": False,
            }
            return _result("已读取草稿，等待客户端打开。", data)

        # model.inspect: read-only, exposes manual edits/version drift, metadata refs, and version-bound pagination.
        current = self._draft_raw(draft_id)

        def _paginate_parts(all_parts: list, d_id: str, v_id: str, cursor_raw) -> tuple[list, int, bool, str | None]:
            total = len(all_parts)
            offset = 0
            if cursor_raw is not None and str(cursor_raw).strip() != "":
                parts_tok = str(cursor_raw).strip().split(":")
                if len(parts_tok) != 4 or parts_tok[0] != "mp1" or not parts_tok[3].isdigit():
                    raise ValueError(f"STALE_CURSOR: 无效游标格式 {cursor_raw}")
                _, c_did, c_vid, c_off = parts_tok
                if c_did != d_id or c_vid != v_id:
                    raise ValueError("STALE_CURSOR: 草稿或版本已变化，请从首页重新读取。")
                offset = int(c_off)
                if offset < 0 or offset >= total:
                    raise ValueError("STALE_CURSOR: 游标偏移越界。")
            # Cap each page to <=45 parts and <=8500 JSON bytes so loop.summarize never truncates ProbePart names.
            page: list = []
            used_bytes = 0
            for item in all_parts[offset : offset + 45]:
                item_sz = len(encode(item)) + 2
                if page and used_bytes + item_sz > 8500:
                    break
                page.append(item)
                used_bytes += item_sz
            next_off = offset + len(page)
            has_more = next_off < total
            next_cursor = f"mp1:{d_id}:{v_id}:{next_off}" if has_more else None
            return page, total, has_more, next_cursor

        def _enrich_mesh_source(raw_ms: dict, *, is_historical: bool = False) -> dict:
            ms = copy.deepcopy(raw_ms)
            prim_names: list[str] = []
            if isinstance(ms.get("primitiveNames"), list):
                prim_names = [str(n).strip() for n in ms["primitiveNames"] if isinstance(n, str) and n.strip()]
            recipe_rel = str(ms.get("recipePath") or "").strip()
            raw_root = self.ctx.get("projectRoot") or self.ctx.get("root")
            recipe_readable = False
            if recipe_rel and raw_root:
                try:
                    rel_path = Path(recipe_rel)
                    if not rel_path.is_absolute():
                        root_res = Path(str(raw_root)).resolve()
                        cand = (root_res / rel_path).resolve()
                        if cand.is_relative_to(root_res) and cand.is_file():
                            recipe_obj = json.loads(cand.read_text(encoding="utf-8"))
                            if isinstance(recipe_obj, dict):
                                r_prims = recipe_obj.get("primitives")
                                if isinstance(r_prims, list):
                                    extracted = [
                                        str(p.get("name") or "").strip()
                                        for p in r_prims
                                        if isinstance(p, dict) and str(p.get("name") or "").strip()
                                    ]
                                    if extracted:
                                        prim_names = extracted
                                        recipe_readable = True
                except (OSError, ValueError, TypeError):
                    pass
            if raw_root:
                can_iterate = bool(not is_historical and not ms.get("geometryStale") and recipe_readable)
            else:
                can_iterate = bool(
                    not is_historical and not ms.get("geometryStale") and bool(recipe_rel) and bool(prim_names)
                )
            ms["canIterateInPlace"] = can_iterate
            if prim_names:
                ms["primitiveNames"] = prim_names
            return ms

        def _meta_fields(obj: dict, *, is_historical: bool = False) -> dict:
            mats = obj.get("materials") if isinstance(obj.get("materials"), dict) else {}
            rig_obj = obj.get("rig") if isinstance(obj.get("rig"), dict) else {}
            out: dict[str, Any] = {
                "materials": mats,
                "materialRefs": sorted(mats.keys()),
                "rig": rig_obj,
                "rigRef": {
                    "rigType": rig_obj.get("rigType") or "None",
                    "boneCount": len(rig_obj.get("bones") or []),
                    "socketCount": len(rig_obj.get("sockets") or obj.get("vfxSockets") or []),
                },
                **({"toonProfile": obj["toonProfile"]} if isinstance(obj.get("toonProfile"), dict) else {}),
            }
            if isinstance(obj.get("meshSource"), dict):
                ms_enriched = _enrich_mesh_source(obj["meshSource"], is_historical=is_historical)
                out["meshSource"] = ms_enriched
                out["canIterateInPlace"] = bool(ms_enriched.get("canIterateInPlace"))
                if isinstance(ms_enriched.get("primitiveNames"), list):
                    out["primitiveNames"] = list(ms_enriched["primitiveNames"])
            return out

        if req_version is not None and req_version != current["versionId"]:
            hist = self.store.get_draft_version(draft_id, req_version)
            if not hist.get("ok"):
                raise ValueError(
                    f"草稿版本 {req_version} 不存在；当前 versionId={current['versionId']}、revision={max(1, int(current.get('revision') or 1))}。"
                )
            page_parts, total_parts, has_more, next_cursor = _paginate_parts(
                hist["parts"], draft_id, hist["versionId"], req_cursor
            )
            hist_state = ((hist.get("version") or {}).get("state")) or {}
            data = {
                "draftId": draft_id,
                "versionId": hist["versionId"],
                "name": hist["name"],
                "status": hist["status"],
                "partCount": total_parts,
                "totalParts": total_parts,
                "returnedParts": len(page_parts),
                "hasMore": has_more,
                "nextCursor": next_cursor,
                "parts": page_parts,
                "revision": hist["versionId"],
                "draftRevision": None,
                "currentVersionId": hist["currentVersionId"],
                "currentRevision": hist["currentRevision"],
                "isHistoricalVersion": True,
                "localSaved": True,
                "previewRendered": False,
                "studioApplied": False,
                "studioPlacementPreflight": hist["studioPlacementPreflight"],
                **_meta_fields(hist_state, is_historical=True),
            }
            res = _result(f"已只读读取历史版本 {hist['versionId']}。", data)
            if next_cursor:
                res["nextCursor"] = next_cursor
                res["hasMore"] = True
            return res

        known = self.ctx.setdefault("_draftVersions", {})
        prev_known = known.get(draft_id)
        version_changed = prev_known is not None and prev_known != current["versionId"]
        known[draft_id] = current["versionId"]
        page_parts, total_parts, has_more, next_cursor = _paginate_parts(
            current["parts"], draft_id, current["versionId"], req_cursor
        )
        data = {
            **_draft_info(current),
            "partCount": total_parts,
            "totalParts": total_parts,
            "returnedParts": len(page_parts),
            "hasMore": has_more,
            "nextCursor": next_cursor,
            "parts": page_parts,
            "revision": current["versionId"],
            "isHistoricalVersion": False,
            **_meta_fields(current),
        }
        if version_changed:
            data["versionChanged"] = True
            data["previousKnownVersionId"] = prev_known
        msg = "已读取保存的模型（检测到版本已更新，请基于当前版本修改）。" if version_changed else "已读取保存的模型。"
        if has_more:
            msg += f"（共 {total_parts} 件，当前返回 {len(page_parts)} 件，请传 cursor 继续读取。）"
        res = _result(msg, data)
        res["totalParts"] = total_parts
        res["returnedParts"] = len(page_parts)
        res["hasMore"] = has_more
        if next_cursor:
            res["nextCursor"] = next_cursor
        return res

    async def frame(
        self,
        step,
        title,
        parts,
        editing,
        base_revision,
        *,
        draft_version: str = "",
        delivery_mode: str = "atomic_final",
    ):
        ctx = self.ctx
        self.check("model_frame")
        expected_next = ctx.get("_expectedFrameStep")
        if isinstance(expected_next, int) and step != expected_next:
            raise ValueError(f"建模帧序号跳号（预期 {expected_next}，收到 {step}），已停止。")
        self.sent = step > 0
        draft_id = "preview_" + str(ctx["runId"])
        event = build_model_frame_event(
            ctx,
            step=step,
            title=title,
            parts=parts,
            editing=editing,
            base_render_revision=str(base_revision or ""),
            draft_id=draft_id,
            draft_version=draft_version,
            delivery_mode=delivery_mode,
        )
        pending = ctx.setdefault("_pendingModelFrames", {})
        acked_keys = ctx.setdefault("_ackedModelFrameKeys", set())
        frame_id = event["frameId"]
        pending[frame_id] = {"step": step, "callId": event["callId"], "draftId": draft_id}
        try:
            ack = await ctx["emit"](event)
        finally:
            # Always clean up pending frame waiter on success, timeout, or error.
            pending.pop(frame_id, None)
        # Re-check stop/steering/scope BEFORE accepting ACK so a late frame never revives a cancelled task!
        try:
            self.check("model_frame_ack")
        except ValueError:
            if self.last_error_code == "USER_STEER_PENDING" and not self.mutated and not self.persisted:
                # ACK arrived cleanly and no draft was persisted yet; treat as a safe pre-save steer abort.
                self.sent = False
                ctx["_previewFrameAcked"] = False
                ctx["canvasRendered"] = False
                ctx["canvasVisible"] = False
                ctx["previewRendered"] = False
            raise
        # Legacy silent sink compatibility: non-dict None still treated as unconfirmed (not drawn),
        # while bool False or invalid/empty/mismatched/duplicate ACK raises clearly.
        if ack is None:
            self.sent = False
            ctx["_expectedFrameStep"] = step + 1
            ctx["_previewFrameAcked"] = False
            ctx["canvasRendered"] = False
            ctx["canvasVisible"] = False
            ctx["previewRendered"] = False
            return None
        ok_ack, reason_code, ack_info = validate_model_frame_ack(
            event,
            ack,
            base_render_revision=str(base_revision or ""),
            expected_step=expected_next if isinstance(expected_next, int) else None,
            strict=bool(ctx.get("strictFrameAck")),
            acked_keys=acked_keys,
        )
        if not ok_ack:
            ctx["_previewFrameAcked"] = False
            ctx["canvasRendered"] = False
            ctx["canvasVisible"] = False
            ctx["previewRendered"] = False
            if reason_code in ("RENDER_REVISION_MISMATCH", "RENDER_REVISION_NOT_ADVANCED"):
                raise ValueError("建模画面版本不符。")
            raise ValueError(f"建模画面未确认（{reason_code}）。")
        self.sent = False
        revision = ack_info["renderRevision"] or None
        ctx["_expectedFrameStep"] = step + 1
        if step >= 1 and parts:
            ctx["_previewFrameAcked"] = True
            ctx["canvasRendered"] = True
            ctx["lastDeliveryMode"] = event["deliveryMode"]
            timing = ctx.setdefault("timing", {})
            if "firstPreviewAckMonotonic" not in timing:
                timing["firstPreviewAckMonotonic"] = time.monotonic()
                timing["firstPreviewAckCallId"] = ctx.get("callId")
                timing["firstPreviewAckSeq"] = step
                timing["firstPreviewDeliveryMode"] = event["deliveryMode"]
        if ack_info["visible"]:
            ctx["canvasVisible"] = True
            timing = ctx.setdefault("timing", {})
            if "firstVisibleMonotonic" not in timing:
                timing["firstVisibleMonotonic"] = time.monotonic()
        elif step >= 1:
            ctx["canvasVisible"] = False
        try:
            self.check("model_frame_done")
        except ValueError:
            if self.last_error_code == "USER_STEER_PENDING" and not self.persisted:
                self.sent = False
                self.mutated = False
                ctx["_previewFrameAcked"] = False
                ctx["canvasRendered"] = False
                ctx["canvasVisible"] = False
                ctx["previewRendered"] = False
            raise
        if step:
            self.mutated = True
            ctx["_modelStep"] = step
        return revision

    async def model(self, name, args):
        ctx = self.ctx
        create = name == "model.create"
        key = "parts" if create else "edits"
        if create:
            _keys(args, "title", "parts", "batches")
        else:
            _keys(args, "edits", "batches", "baseRevision", "draftId", "versionId")
        batches = args.get("batches", [args.get(key)])
        if (
            (key in args) == ("batches" in args)
            or not isinstance(batches, list)
            or not 1 <= len(batches) <= 32
        ):
            raise ValueError(f"请提供 {key} 或 1 到 32 组 batches。")
        frames = resolve_model_frames_enabled(ctx)
        step = ctx.get("_modelStep", 0)
        source = ctx.get("modelDraft")
        if create and (source or step):
            raise ValueError("当前任务已有模型，请使用 model.patch 追加修改。")
        if "draftId" in args:
            if source and source["draftId"] != args["draftId"]:
                raise ValueError("不能切换正在编辑的模型。")
            if not args.get("versionId") and args["draftId"] not in ctx.get("_draftVersions", {}):
                raise ValueError("请先 model.inspect 读取要修改的草稿版本。")
            source = self.draft(args["draftId"], args.get("versionId"))
        elif source:
            source = self.draft(source["draftId"], source["versionId"])
        elif "versionId" in args:
            raise ValueError("使用 versionId 时需要 draftId。")

        before = self.stages.get("workbench")
        if before or (not create and not source):
            before = await self.current("workbench")
        if before and (create or (source and not step)) and before.get("dirty"):
            raise ValueError("请先保存当前画布。")
        if before and any(_target(before)) and not source and not create:
            raise ValueError("已绑定场景对象，请用 stage.edit 保留原目标。")
        origin = {} if create else source or before
        revision = origin.get("versionId") if source else (origin.get("revision") or origin.get("versionId"))
        if ("baseRevision" in args and args["baseRevision"] != revision) or (
            "versionId" in args and args["versionId"] != origin.get("versionId")
        ):
            raise ValueError("模型版本不符。")
        title = args.get("title") if create else origin.get("name") or origin.get("title")
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 80:
            raise ValueError("模型标题应为 1 到 80 个字符。")
        title = title.strip()
        parts = [] if create else _parts(origin)
        previews = []
        for batch in batches:
            if not isinstance(batch, list) or not 1 <= len(batch) <= 256:
                raise ValueError("每批须包含 1 到 256 项。")
            if create:
                if any(not isinstance(p, dict) or "index" in p for p in batch):
                    raise ValueError("创建时请提供不含 index 的完整部件。")
                batch = [dict(p, index="new") for p in batch]
            updated = tasks.apply_part_edits(parts, {"edits": batch})
            if not create:
                _validate_change(ctx, "workbench", {"parts": parts}, {"parts": updated})
            previews.append(updated)
            parts = updated

        # Reject invalid geometry before the first frame, including a late invalid batch.
        if not all(
            0.05
            < max(p["pos"][i] + p["size"][i] / 2 for p in parts)
            - min(p["pos"][i] - p["size"][i] / 2 for p in parts)
            <= 500
            for i in range(3)
        ):
            raise ValueError("模型尺寸超出草稿范围。")
        meta = {
            **origin,
            "sockets": origin.get("vfxSockets", origin.get("sockets")),
            "projectId": ctx.get("projectId"),
            "taskId": ctx.get("taskId") or ctx.get("turnId") or ctx.get("runId"),
            "operationId": ctx.get("operationId") or ctx.get("runId"),
        }
        if not create and isinstance(origin.get("meshSource"), dict):
            meta["meshSource"] = invalidate_mesh_source_if_geometry_changed(
                origin["meshSource"],
                origin.get("parts") or [],
                parts,
                parent_draft_id=str(origin.get("draftId") or ""),
                parent_version_id=str(origin.get("versionId") or ""),
            )
        after = None
        delivery_mode = resolve_delivery_mode(ctx.get("deliveryMode"), batch_count=len(previews))
        origin_draft_version = str(origin.get("versionId") or "") if not create else ""
        if frames:
            ctx["_previewFrameAcked"] = False
            editing = not create and (not source or bool(step))
            base = (before or {}).get("revision", "")
            frame_revision = base or ctx.get("_frameRevision", "")
            if not step:
                ctx["_expectedFrameStep"] = 0
                frame_revision = (
                    await self.frame(
                        0,
                        title,
                        origin.get("parts", []),
                        editing,
                        base,
                        draft_version=origin_draft_version,
                        delivery_mode=delivery_mode,
                    )
                    or base
                )
            for preview in previews:
                if before and before.get("draftId"):
                    self.check_version(before)
                if source:
                    self.check_version(source)
                step += 1
                frame_revision = await self.frame(
                    step,
                    title,
                    preview,
                    editing,
                    frame_revision,
                    draft_version=origin_draft_version,
                    delivery_mode=delivery_mode,
                )
            ctx["_frameRevision"] = frame_revision
            if self.control and (before or self.control.ui_state.get("connected")):
                after = await self.snapshot("workbench")
                if (
                    after["parts"] != parts
                    or after["title"] != title
                    or any(_target(after))
                    or (frame_revision and after["revision"] != frame_revision)
                    or after["revision"] == base
                ):
                    raise ValueError("建模回读与提交不符，已停止保存。")
                self.stages["workbench"] = after
        elif before and create and ctx.get("origin") == "voice":
            after = before
            for i, preview in enumerate(previews):
                self.check()
                self.sent = True
                actual = await tasks.stage_command(
                    self.control,
                    "agent.stage_apply",
                    dict(
                        editor="workbench",
                        revision=after["revision"],
                        jobId=ctx["runId"],
                        beginBuild=i == 0,
                        buildTitle=title,
                        label="创建模型",
                        parts=preview,
                    ),
                )
                if (
                    actual.get("parts") != preview
                    or actual.get("revision") == after["revision"]
                    or (actual.get("project"), actual.get("session")) != self.scope[:2]
                    or any(_target(actual))
                ):
                    raise ValueError("建模预览回读不匹配。")
                after = actual
                self.sent, self.mutated = False, True
            self.stages["workbench"] = after
        elif before and not source and not create:
            after = before
            for preview in previews:
                after = await self.apply(after, {"parts": preview})

        self.check()
        if before and before.get("draftId"):
            self.check_version(before)
        if source and self.draft(source["draftId"], source["versionId"]) != source:
            raise ValueError("原草稿已变化，已停止保存。")
        self.sent = True
        saved = save_model(title, parts, meta, manager=self.store)
        self.sent, self.mutated = False, True
        self.persisted = True
        ctx.setdefault("timing", {})["savedAtMonotonic"] = time.monotonic()
        ctx.setdefault("_draftProjects", {})[saved["draftId"]] = ctx.get("projectId")
        ctx.setdefault("_draftVersions", {})[saved["draftId"]] = saved["versionId"]
        saved_link = {
            "projectId": ctx.get("projectId"),
            "taskId": ctx.get("taskId") or ctx.get("turnId") or ctx.get("runId"),
            "operationId": ctx.get("operationId") or ctx.get("runId"),
            "draftId": saved["draftId"],
            "draftVersionId": saved["versionId"],
        }
        ctx["savedDraft"] = saved_link
        ctx["modelDraft"] = saved
        ctx["draftSaved"] = True
        ctx["previewBound"] = False
        ctx.setdefault("canvasVisible", None)
        ctx["placedInStudio"] = False
        ctx["recoveryAvailable"] = True
        ctx["bindError"] = None
        persist_progress = ctx.get("persistProgress")
        if callable(persist_progress):
            persist_progress(
                {
                    **saved_link,
                    "name": saved["name"],
                    "partCount": len(saved.get("parts") or []),
                    "draftSaved": True,
                    "previewBound": False,
                    "canvasVisible": ctx.get("canvasVisible"),
                    "placedInStudio": False,
                    "recoveryAvailable": True,
                    "mutated": True,
                }
            )
        if after and (frames or (create and ctx.get("origin") == "voice")):
            self.sent = True
            try:
                await tasks.stage_command(
                    self.control,
                    "agent.bind_draft",
                    dict(
                        editor="workbench",
                        jobId=ctx["runId"],
                        revision=after["revision"],
                        draftId=saved["draftId"],
                        versionId=saved["versionId"],
                    ),
                )
                after = await self.snapshot("workbench")
                if (
                    after.get("parts") != parts
                    or after.get("dirty")
                    or after.get("draftId") != saved["draftId"]
                    or after.get("versionId") != saved["versionId"]
                ):
                    raise ValueError("已保存草稿，画布绑定待核对。")
                after["buildJob"] = ctx["runId"]
                ctx["previewBound"] = True
                self.stages["workbench"] = after
                self.sent = False
            except Exception as bind_exc:
                self.sent = False
                bind_error = str(bind_exc) or "画布连接失败"
                ctx["previewBound"] = False
                ctx["bindError"] = bind_error
                ctx["recoveryAvailable"] = True
                draft_info = _draft_info(saved)
                preflight = draft_info["studioPlacementPreflight"]
                partial_data = {
                    **draft_info,
                    **saved_link,
                    "draftVersion": saved["versionId"],
                    "contentDigest": digest(parts),
                    "renderRevision": str((after or {}).get("revision") or ""),
                    "revision": saved["versionId"],
                    "rendered": False,
                    "canvasRendered": False,
                    "batches": len(batches),
                    "deliveryMode": delivery_mode,
                    "draftSaved": True,
                    "localSaved": True,
                    "previewBound": False,
                    "previewRendered": False,
                    "canvasVisible": ctx.get("canvasVisible"),
                    "placedInStudio": False,
                    "studioApplied": False,
                    "bindError": bind_error,
                    "recoveryAvailable": True,
                }
                pf_note = "" if preflight["compatible"] else f"（Studio 直接入场预检未通过：{preflight['reason']}）"
                return {
                    **_result(
                        f"草稿已保存，画布连接失败：{bind_error}{pf_note}",
                        partial_data,
                        mutated=True,
                        ok=False,
                    ),
                    "status": "partial",
                    **saved_link,
                    "draftVersion": saved["versionId"],
                    "contentDigest": digest(parts),
                    "renderRevision": str((after or {}).get("revision") or ""),
                    "deliveryMode": delivery_mode,
                    "draftSaved": True,
                    "localSaved": True,
                    "previewBound": False,
                    "previewRendered": False,
                    "canvasRendered": False,
                    "canvasVisible": ctx.get("canvasVisible"),
                    "placedInStudio": False,
                    "studioApplied": False,
                    "studioPlacementPreflight": preflight,
                    "bindError": bind_error,
                    "recoveryAvailable": True,
                }
        rendered = bool(ctx.get("_previewFrameAcked")) or (after is not None and not frames)
        canvas_visible = bool(rendered and ctx.get("canvasVisible") is True)
        draft_version_str = str(saved.get("versionId") or "")
        draft_version_state = "assigned" if draft_version_str else "unassigned"
        draft_info = _draft_info(saved)
        preflight = draft_info["studioPlacementPreflight"]
        render_rev = str((after or {}).get("revision") or ctx.get("_frameRevision") or "")
        data = {
            **draft_info,
            **saved_link,
            "draftVersion": draft_version_str,
            "draftVersionState": draft_version_state,
            "contentDigest": digest(parts),
            "renderRevision": render_rev,
            "revision": saved["versionId"],
            "rendered": rendered,
            "canvasRendered": rendered,
            "batches": len(batches),
            "deliveryMode": delivery_mode,
            "draftSaved": True,
            "localSaved": True,
            "previewBound": bool(ctx.get("previewBound")),
            "previewRendered": bool(rendered),
            "canvasVisible": canvas_visible,
            "placedInStudio": False,
            "studioApplied": False,
            "bindError": ctx.get("bindError"),
            "recoveryAvailable": True,
        }
        if after:
            data["stageRevision"] = after["revision"]
        message = "已回读本地草稿及预览" if rendered else "已回读本地草稿，待显示"
        pf_note = "" if preflight["compatible"] else f"（Studio 直接入场预检未通过：{preflight['reason']}）"
        return {
            **_result(
                f"{message}「{title}」共 {len(parts)} 个部件，未写入实机。{pf_note}",
                data,
                mutated=True,
                token=self.remember(before, after) or self.remember_draft(saved, origin=source),
            ),
            **saved_link,
            "draftVersion": draft_version_str,
            "draftVersionState": draft_version_state,
            "contentDigest": digest(parts),
            "renderRevision": render_rev,
            "deliveryMode": delivery_mode,
            "draftSaved": True,
            "localSaved": True,
            "previewBound": bool(ctx.get("previewBound")),
            "previewRendered": bool(rendered),
            "canvasRendered": bool(rendered),
            "canvasVisible": canvas_visible,
            "placedInStudio": False,
            "studioApplied": False,
            "studioPlacementPreflight": preflight,
            "bindError": ctx.get("bindError"),
            "recoveryAvailable": True,
        }


async def invoke(agent, name, args, ctx) -> dict:
    call = _Call(agent, ctx)
    try:
        call.check()
        if name not in SCHEMAS or not isinstance(args, dict):
            raise ValueError("未知工作台工具或无效参数。")
        if name.startswith("stage.") or name == "model.undo":
            return await call.stage(name, args)
        if name in ("model.create", "model.patch"):
            return await call.model(name, args)
        return await call.query(name, args)
    except tasks.StageOutcomeUnknownError as exc:
        call.sent = True
        call.outcome_unknown = True
        call.last_error_code = exc.code
        reason = str(exc)
    except ValueError as exc:
        reason = str(exc)
    except (
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OverflowError,
        OSError,
        RuntimeError,
        sqlite3.Error,
    ):
        reason = "工作台参数或回读无效，请检查当前草稿。"
    if call.last_error_code == "USER_STEER_PENDING" and name == "model.create" and not call.persisted and not call.outcome_unknown and not call.sent:
        call.mutated = False
    if call.last_error_code == "CANCELLED_BY_STOP" and not call.sent and not call.mutated:
        status = "cancelled"
    elif call.last_error_code in ("USER_STEER_PENDING", "SELECTION_CHANGED") and not call.sent and not call.mutated:
        status = "stale_target"
    else:
        status = "unknown" if call.sent else "partial" if call.mutated else "rejected"
    if call.sent:
        reason += " 提交结果未确认，请回读，勿重复执行。"
    err_data = {}
    extra = {}
    if call.last_error_code:
        extra["errorCode"] = call.last_error_code
        err_data["errorCode"] = call.last_error_code
    if call.last_error_code == "USER_STEER_PENDING":
        extra["interruptedBySteer"] = True
        extra["canReinitFromStep0"] = not call.sent and not call.mutated
        err_data["interruptedBySteer"] = True
        err_data["canReinitFromStep0"] = not call.sent and not call.mutated
    if status == "unknown":
        extra.update(
            {
                "outcomeUnknown": True,
                "requiresReconcile": True,
                "reconcileAction": "stage.read" if name.startswith("stage.") else "model.inspect",
                "retryAllowed": False,
            }
        )
        err_data.update(extra)
    saved = call.ctx.get("modelDraft")
    if isinstance(saved, dict) and saved.get("draftId"):
        saved_link = call.ctx.get("savedDraft") or {
            "projectId": call.ctx.get("projectId"),
            "taskId": call.ctx.get("taskId") or call.ctx.get("turnId") or call.ctx.get("runId"),
            "operationId": call.ctx.get("operationId") or call.ctx.get("runId"),
            "draftId": saved["draftId"],
            "draftVersionId": saved.get("versionId"),
        }
        draft_info = _draft_info(saved)
        is_vis = bool(call.ctx.get("previewBound") and call.ctx.get("canvasVisible") is True)
        extra = {
            **extra,
            **saved_link,
            "draftVersion": saved.get("versionId"),
            "draftVersionState": "assigned" if saved.get("versionId") else "unassigned",
            "draftSaved": True,
            "localSaved": True,
            "previewBound": bool(call.ctx.get("previewBound")),
            "previewRendered": is_vis,
            "canvasRendered": is_vis,
            "canvasVisible": is_vis,
            "placedInStudio": bool(call.ctx.get("placedInStudio", False)),
            "studioApplied": bool(call.ctx.get("placedInStudio", False)),
            "studioPlacementPreflight": draft_info["studioPlacementPreflight"],
            "bindError": call.ctx.get("bindError") or reason,
            "recoveryAvailable": True,
        }
        err_data = {**draft_info, **err_data, **extra}
    else:
        extra.setdefault("previewRendered", False)
        extra.setdefault("canvasRendered", False)
        extra.setdefault("canvasVisible", False)
        err_data.setdefault("previewRendered", False)
        err_data.setdefault("canvasRendered", False)
        err_data.setdefault("canvasVisible", False)
    return {**_result(reason, err_data, mutated=call.mutated, ok=False), "status": status, **extra}
