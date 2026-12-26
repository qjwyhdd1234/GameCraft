"""Local layered VFX editor & timeline runtime tools (P1-05).

Reuses `VfxWorkbenchManager` directly with strict project isolation and zero
Roblox Studio write permissions. Exposes the uniform runtime tool contract:
`TOOLS`, `SCHEMAS`, `DETAILED_SCHEMAS`, `READS`, `LABELS`, `EFFECTS`, `invoke`.
"""

from __future__ import annotations

import copy
import inspect
import math
from pathlib import Path
from typing import Any

from ...engines.asset_vfx_workbench import (
    VALID_TIMELINE_CUE_TYPES,
    VALID_VFX_EVENT_TYPES,
    VALID_VFX_LAYER_TYPES,
    VfxWorkbenchManager,
)
from ..creator_workbench_tools import workbench_service

SCHEMA_VERSION = "1.0"

_DEFAULT_EXCLUDED_PRESET_IDS: frozenset[str] = frozenset({"wind_lantern_flame"})

_CREATE_ALLOWED_KEYS = frozenset(
    {"vfxId", "name", "description", "layers", "timeline", "cues", "eventBindings"}
)
_LAYER_ALLOWED_KEYS = frozenset(
    {"layerId", "name", "type", "enabled", "delaySec", "loop", "trigger", "windSensitive", "params", "keyframes"}
)
_PATCH_LAYER_ALLOWED_KEYS = frozenset(
    {"vfxId", "layerId", "expectedVersion", "patch", "enabled", "delaySec", "loop", "trigger", "windSensitive", "params", "keyframes", "name"}
)
_TIMELINE_ALLOWED_KEYS = frozenset(
    {"vfxId", "expectedVersion", "durationSec", "loop", "fps", "phases", "cues", "eventBindings", "replaceCues"}
)

TOOLS: list[tuple[str, str]] = [
    (
        "effect.list",
        "{includeShared?:bool} list local VFX presets owned by the active project (project-isolated)",
    ),
    (
        "effect.inspect",
        "{vfxId:str} read full layers, timeline cues, event bindings, budget and version for one local VFX preset",
    ),
    (
        "effect.create",
        "{vfxId?:str,name:str,description?:str,layers:Layer[],timeline?:Timeline,cues?:Cue[]} "
        "create a project-scoped local VFX preset (rejects duplicate vfxId; never overwrites)",
    ),
    (
        "effect.patch_layer",
        "{vfxId:str,layerId:str,expectedVersion?:int|str,patch?:obj,enabled?:bool,delaySec?:num,"
        "loop?:bool,trigger?:str,windSensitive?:bool,params?:obj,keyframes?:arr,name?:str} "
        "patch one layer in place while preserving all other layers",
    ),
    (
        "effect.timeline",
        "{vfxId:str,expectedVersion?:int|str,durationSec?:num,loop?:bool,fps?:int,phases?:Phase[],"
        "cues?:Cue[],eventBindings?:Binding[],replaceCues?:bool} "
        "configure local VFX timeline phases, cues and event binding metadata (no script mutation)",
    ),
    (
        "effect.preview",
        "{vfxId:str,sampleCount?:int,targetPlatform?:'mobile'|'desktop'|'console'} "
        "offline particle budget and timeline frame simulation (read-only)",
    ),
]

SCHEMAS: dict[str, str] = dict(TOOLS)

DETAILED_SCHEMAS: dict[str, dict[str, Any]] = {
    "effect.list": {
        "description": "List local VFX presets scoped strictly to the active projectId.",
        "properties": {
            "includeShared": {"type": "boolean", "default": False, "description": "Include read-only shared built-in presets if supported by store."},
        },
        "additionalProperties": False,
    },
    "effect.inspect": {
        "description": "Inspect one local VFX preset owned by the active projectId.",
        "required": ["vfxId"],
        "properties": {
            "vfxId": {"type": "string", "minLength": 1},
        },
        "additionalProperties": False,
    },
    "effect.create": {
        "description": "Create a layered local VFX preset with optional timeline phases and cues. Fails with VFX_ID_CONFLICT on duplicate vfxId.",
        "required": ["name", "layers"],
        "properties": {
            "vfxId": {"type": "string", "description": "Optional explicit preset id. Duplicate id is rejected without overwriting."},
            "name": {"type": "string", "minLength": 1},
            "description": {"type": "string"},
            "layers": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": ["type", "params"],
                    "properties": {
                        "layerId": {"type": "string"},
                        "name": {"type": "string"},
                        "type": {"type": "string", "enum": list(VALID_VFX_LAYER_TYPES)},
                        "enabled": {"type": "boolean", "default": True},
                        "delaySec": {"type": "number", "minimum": 0, "default": 0.0},
                        "loop": {"type": "boolean", "default": True},
                        "trigger": {"type": "string", "default": "always"},
                        "windSensitive": {"type": "boolean", "default": False},
                        "params": {"type": "object", "description": "Finite numeric/string/bool/array params (e.g. rate, lifetime, color, speed, size)."},
                        "keyframes": {"type": "array"},
                    },
                },
            },
            "timeline": {
                "type": "object",
                "properties": {
                    "durationSec": {"type": "number", "minimum": 0.1, "default": 2.0},
                    "loop": {"type": "boolean", "default": True},
                    "fps": {"type": "integer", "minimum": 10, "maximum": 120, "default": 30},
                    "phases": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "startSec": {"type": "number", "minimum": 0},
                                "endSec": {"type": "number", "minimum": 0},
                            },
                        },
                    },
                },
            },
            "cues": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["timeSec", "actionType"],
                    "properties": {
                        "timeSec": {"type": "number", "minimum": 0},
                        "actionType": {"type": "string", "enum": sorted(VALID_TIMELINE_CUE_TYPES)},
                        "layerId": {"type": "string"},
                        "phase": {"type": "string"},
                        "label": {"type": "string"},
                        "params": {"type": "object"},
                    },
                },
            },
            "eventBindings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["eventType"],
                    "properties": {
                        "eventType": {"type": "string", "enum": sorted(VALID_VFX_EVENT_TYPES)},
                        "sourceTag": {"type": "string"},
                        "socketName": {"type": "string", "default": "Socket_VFX"},
                        "cooldownSec": {"type": "number", "minimum": 0, "default": 0.0},
                        "poolSize": {"type": "integer", "minimum": 1, "default": 8},
                        "autoCleanupSec": {"type": "number", "minimum": 0.2, "default": 3.0},
                        "conditions": {"type": "object"},
                    },
                },
            },
        },
        "additionalProperties": False,
    },
    "effect.patch_layer": {
        "description": "Partially update one layer of a local VFX preset without modifying sibling layers.",
        "required": ["vfxId", "layerId"],
        "properties": {
            "vfxId": {"type": "string", "minLength": 1},
            "layerId": {"type": "string", "minLength": 1},
            "expectedVersion": {"type": ["integer", "string"], "description": "Optional version/revision guard for optimistic concurrency."},
            "patch": {"type": "object", "description": "Optional nested patch object; top-level fields merge over it."},
            "enabled": {"type": "boolean"},
            "delaySec": {"type": "number", "minimum": 0},
            "loop": {"type": "boolean"},
            "trigger": {"type": "string"},
            "windSensitive": {"type": "boolean"},
            "name": {"type": "string"},
            "params": {"type": "object"},
            "keyframes": {"type": "array"},
        },
        "additionalProperties": False,
    },
    "effect.timeline": {
        "description": "Update local timeline phases, cues and event binding metadata. Local metadata only; never edits game scripts or claims engine playback.",
        "required": ["vfxId"],
        "properties": {
            "vfxId": {"type": "string", "minLength": 1},
            "expectedVersion": {"type": ["integer", "string"]},
            "durationSec": {"type": "number", "minimum": 0.1},
            "loop": {"type": "boolean"},
            "fps": {"type": "integer", "minimum": 10, "maximum": 120},
            "phases": {"type": "array"},
            "cues": {"type": "array"},
            "eventBindings": {"type": "array"},
            "replaceCues": {"type": "boolean", "default": False},
        },
        "additionalProperties": False,
    },
    "effect.preview": {
        "description": "Offline particle budget and timeline frame diagnostic (approximate_preview; zero side effects).",
        "required": ["vfxId"],
        "properties": {
            "vfxId": {"type": "string", "minLength": 1},
            "sampleCount": {"type": "integer", "minimum": 2, "maximum": 60, "default": 8},
            "targetPlatform": {"type": "string", "enum": ["mobile", "desktop", "console"], "default": "mobile"},
        },
        "additionalProperties": False,
    },
}

READS: frozenset[str] = frozenset({"effect.list", "effect.inspect", "effect.preview"})

LABELS: dict[str, str] = {
    "effect.list": "列出当前工程本地特效预设",
    "effect.inspect": "读取本地特效图层、时间线与预算详情",
    "effect.create": "创建当前工程本地分层特效预设",
    "effect.patch_layer": "局部修改单个特效图层参数",
    "effect.timeline": "配置本地特效时间线关键点与事件元数据",
    "effect.preview": "离线模拟特效时间线与粒子预算",
}

EFFECTS: dict[str, str] = {
    "effect.list": "read",
    "effect.inspect": "read",
    "effect.create": "create",
    "effect.patch_layer": "modify",
    "effect.timeline": "modify",
    "effect.preview": "read",
}


def _err(
    code: str,
    message: str,
    *,
    stage: str = "",
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = dict(data or {})
    payload.setdefault("ok", False)
    payload.setdefault("code", code)
    payload.setdefault("errorCode", code)
    payload.setdefault("error", message)
    if stage:
        payload.setdefault("stage", stage)
    return {
        "ok": False,
        "verified": False,
        "mutated": False,
        "status": "rejected",
        "code": code,
        "errorCode": code,
        "error": message,
        "summary": message,
        "data": payload,
    }


def _ok(
    summary: str,
    data: dict[str, Any],
    *,
    mutated: bool = False,
    verified: bool = True,
    status: str = "verified",
) -> dict[str, Any]:
    return {
        "ok": True,
        "verified": verified,
        "mutated": mutated,
        "status": status,
        "summary": summary,
        "data": data,
    }


def _resolve_store(agent: Any, ctx: dict[str, Any]) -> tuple[str, VfxWorkbenchManager | None, dict[str, Any] | None]:
    pid = str(ctx.get("projectId") or "").strip()
    if not pid:
        return ("", None, _err("SCOPE_CHANGED", "Active projectId is required for local VFX operations."))

    raw_store = ctx.get("vfxStore")
    if isinstance(raw_store, VfxWorkbenchManager):
        raw_store.reload_state()
        return (pid, raw_store, None)

    data_dir: Path | None = None
    if ctx.get("dataDir"):
        data_dir = Path(str(ctx["dataDir"])).resolve()
    elif getattr(agent, "cfg", None) is not None and getattr(agent.cfg, "data_dir", None):
        data_dir = Path(agent.cfg.data_dir).resolve()
    elif ctx.get("projectRoot") or ctx.get("root"):
        data_dir = Path(str(ctx.get("projectRoot") or ctx.get("root"))).resolve() / ".gamecraft"

    if data_dir is None:
        return (pid, None, _err("SCOPE_CHANGED", "Workbench data directory could not be resolved for local VFX operations."))

    mgr = workbench_service(VfxWorkbenchManager, data_dir)
    if hasattr(mgr, "reload_state"):
        mgr.reload_state()
    return (pid, mgr, None)


def _check_commit_boundary(ctx: dict[str, Any], stage: str) -> dict[str, Any] | None:
    boundary_fn = ctx.get("_checkCommitBoundary")
    if callable(boundary_fn):
        verdict = boundary_fn()
        if isinstance(verdict, dict) and verdict.get("ok") is False:
            code = str(verdict.get("code") or "SCOPE_CHANGED")
            msg = str(verdict.get("error") or verdict.get("message") or "Commit boundary rejected VFX mutation.")
            return _err(code, msg, stage=stage, data=verdict)
    if ctx.get("context_ok") is False:
        return _err("SCOPE_CHANGED", "Project scope changed before VFX mutation.", stage=stage)
    return None


def _accepts_kwarg(fn: Any, kw: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return kw in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def _preset_version(preset: dict[str, Any]) -> Any:
    if preset.get("versionId") is not None:
        return preset.get("versionId")
    if preset.get("version") is not None:
        return preset.get("version")
    return sum(int(ly.get("revision") or 1) for ly in preset.get("layers") or [])


def _check_preset_access(
    mgr: VfxWorkbenchManager,
    vfx_id: str,
    pid: str,
    *,
    write: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Strictly enforce project ownership regardless of whether manager has been upgraded with check_preset_project_access."""
    if hasattr(mgr, "check_preset_project_access"):
        chk_kwargs: dict[str, Any] = {}
        if _accepts_kwarg(mgr.check_preset_project_access, "for_write"):
            chk_kwargs["for_write"] = write
        if _accepts_kwarg(mgr.check_preset_project_access, "allow_shared_read"):
            chk_kwargs["allow_shared_read"] = not write
        raw_chk = mgr.check_preset_project_access(vfx_id, pid, **chk_kwargs)
        if isinstance(raw_chk, tuple) and len(raw_chk) == 2:
            preset_obj, access_err = raw_chk
            if isinstance(access_err, dict):
                code = str(access_err.get("code") or access_err.get("error") or "WRONG_PROJECT")
                if code == "SHARED_READONLY":
                    code = "CAPABILITY_DENIED"
                return (None, _err(code, str(access_err.get("message") or access_err.get("error") or f"Access denied for VFX preset '{vfx_id}'.")))
            if preset_obj is None:
                return (None, _err("NOT_FOUND", f"VFX preset not found: {vfx_id}"))
            return (preset_obj, None)
        if isinstance(raw_chk, dict) and not raw_chk.get("ok"):
            code = str(raw_chk.get("code") or raw_chk.get("error") or "WRONG_PROJECT")
            if code == "not_found":
                return (None, _err("NOT_FOUND", f"VFX preset not found: {vfx_id}"))
            if write and raw_chk.get("shared"):
                return (None, _err("CAPABILITY_DENIED", f"Shared preset '{vfx_id}' is read-only."))
            return (None, _err(code, str(raw_chk.get("message") or raw_chk.get("error") or f"Access denied for VFX preset '{vfx_id}'.")))

    if _accepts_kwarg(mgr.get_preset, "project_id"):
        preset = mgr.get_preset(vfx_id, project_id=pid)
    else:
        preset = mgr.get_preset(vfx_id)

    if not preset:
        return (None, _err("NOT_FOUND", f"VFX preset not found: {vfx_id}"))

    owner = str(preset.get("projectId") or "").strip()
    is_shared = bool(preset.get("shared")) or vfx_id in _DEFAULT_EXCLUDED_PRESET_IDS
    if write and is_shared and owner != pid:
        return (None, _err("CAPABILITY_DENIED", f"Shared preset '{vfx_id}' is read-only."))
    if owner and owner != pid:
        return (None, _err("WRONG_PROJECT", f"VFX preset '{vfx_id}' belongs to another project."))
    if not owner and not is_shared:
        return (None, _err("UNOWNED_PRESET", f"VFX preset '{vfx_id}' has no project owner."))
    if not owner and is_shared and write:
        return (None, _err("CAPABILITY_DENIED", f"Shared preset '{vfx_id}' cannot be modified."))
    return (preset, None)


def _check_expected_version(preset: dict[str, Any], expected: Any) -> dict[str, Any] | None:
    if expected is None or expected == "":
        return None
    cur = _preset_version(preset)
    if str(cur) != str(expected):
        return _err(
            "VERSION_CONFLICT",
            f"VFX preset '{preset.get('vfxId')}' version mismatch: expected {expected}, current {cur}.",
            data={"expectedVersion": expected, "currentVersion": cur, "conflict": True},
        )
    return None


def _bump_preset_version(mgr: VfxWorkbenchManager, vfx_id: str) -> None:
    """Increment preset-level version when the manager itself does not yet track it."""
    if not hasattr(mgr, "_state") or not hasattr(mgr, "_save"):
        return
    with mgr._lock:
        preset = (mgr._state.get("presets") or {}).get(vfx_id)
        if not isinstance(preset, dict):
            return
        cur = preset.get("version")
        preset["version"] = (int(cur) + 1) if isinstance(cur, (int, float)) else 2
        if isinstance(preset.get("versionId"), str) and preset["versionId"].startswith("v"):
            try:
                preset["versionId"] = f"v{int(preset['versionId'][1:]) + 1}"
            except ValueError:
                preset["versionId"] = f"v{preset['version']}"
        mgr._save()


def _estimate_budget(preset: dict[str, Any], target_platform: str = "mobile") -> dict[str, Any]:
    layers = [ly for ly in preset.get("layers") or [] if ly.get("enabled", True)]
    est_particles = 0.0
    light_count = 0
    for ly in layers:
        p = ly.get("params") if isinstance(ly.get("params"), dict) else {}
        ltype = str(ly.get("type") or "")
        if ltype == "particle":
            try:
                rate = max(0.0, float(p.get("rate", 10.0)))
                lifetime = max(0.0, float(p.get("lifetime", 1.0)))
            except (TypeError, ValueError):
                continue
            if math.isfinite(rate) and math.isfinite(lifetime):
                est_particles += rate * lifetime
        elif ltype == "light":
            light_count += 1
    plat = str(target_platform or "mobile").strip().lower()
    if plat not in ("mobile", "desktop", "console"):
        plat = "mobile"
    max_particles = 40.0 if plat == "mobile" else (120.0 if plat == "desktop" else 80.0)
    max_lights = 1 if plat == "mobile" else 3
    warnings: list[str] = []
    if est_particles > max_particles:
        warnings.append(f"Estimated peak particles {est_particles:.1f} exceeds {plat} budget {max_particles:.0f}.")
    if light_count > max_lights:
        warnings.append(f"Dynamic light layers {light_count} exceeds {plat} budget {max_lights}.")
    return {
        "targetPlatform": plat,
        "activeLayerCount": len(layers),
        "estimatedPeakParticles": round(est_particles, 1),
        "particleBudget": max_particles,
        "dynamicLightCount": light_count,
        "lightBudget": max_lights,
        "withinBudget": len(warnings) == 0,
        "warnings": warnings,
    }


def _reject_unknown_keys(args: dict[str, Any], allowed: frozenset[str], name: str) -> dict[str, Any] | None:
    extra = sorted(set(args.keys()) - allowed)
    if extra:
        return _err("INVALID_ARGS", f"{name}: unexpected field(s): {', '.join(extra)}")
    return None


def _handle_list(mgr: VfxWorkbenchManager, pid: str, args: dict[str, Any]) -> dict[str, Any]:
    include_shared = bool(args.get("includeShared", False))
    if _accepts_kwarg(mgr.list_presets, "project_id"):
        raw = mgr.list_presets(project_id=pid)
    else:
        raw = mgr.list_presets()

    effects: list[dict[str, Any]] = []
    for p in raw:
        vid = str(p.get("vfxId") or "")
        owner = str(p.get("projectId") or "").strip()
        is_shared = bool(p.get("shared")) or vid in _DEFAULT_EXCLUDED_PRESET_IDS
        if owner == pid:
            effects.append(p)
        elif include_shared and is_shared and not owner:
            effects.append(p)

    items = [
        {
            "vfxId": p.get("vfxId"),
            "name": p.get("name"),
            "projectId": p.get("projectId", ""),
            "layerCount": len(p.get("layers") or []),
            "version": _preset_version(p),
            "durationSec": float((p.get("timeline") or {}).get("durationSec", 0.0)),
            "cueCount": len((p.get("timeline") or {}).get("cues") or []),
            "bindingCount": len(p.get("eventBindings") or []),
        }
        for p in effects
    ]
    return _ok(
        f"当前工程（{pid}）共 {len(items)} 个本地特效预设。",
        {"projectId": pid, "count": len(items), "effects": items},
        mutated=False,
        verified=True,
    )


def _handle_inspect(mgr: VfxWorkbenchManager, pid: str, args: dict[str, Any]) -> dict[str, Any]:
    vid = str(args.get("vfxId") or "").strip()
    if not vid:
        return _err("INVALID_ARGS", "effect.inspect requires non-empty vfxId.")
    preset, err = _check_preset_access(mgr, vid, pid, write=False)
    if err:
        return err
    assert preset is not None
    if hasattr(mgr, "_ensure_preset_meta"):
        mgr._ensure_preset_meta(preset)
    budget = _estimate_budget(preset, "mobile")
    return _ok(
        f"已读取特效预设 '{vid}'（{len(preset.get('layers') or [])} 层，version={_preset_version(preset)}）。",
        {
            "projectId": pid,
            "vfxId": vid,
            "version": _preset_version(preset),
            "preset": preset,
            "budget": budget,
            "engineTriggered": False,
        },
        mutated=False,
        verified=True,
    )


def _handle_create(mgr: VfxWorkbenchManager, pid: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    bad = _reject_unknown_keys(args, _CREATE_ALLOWED_KEYS, "effect.create")
    if bad:
        return bad
    name = str(args.get("name") or "").strip()
    if not name:
        return _err("INVALID_ARGS", "effect.create requires non-empty name.")
    raw_layers = args.get("layers")
    if not isinstance(raw_layers, list) or not raw_layers:
        return _err("INVALID_ARGS", "effect.create requires a non-empty layers array.")
    for idx, ly in enumerate(raw_layers):
        if not isinstance(ly, dict):
            return _err("INVALID_ARGS", f"layers[{idx}] must be an object.")
        extra_ly = sorted(set(ly.keys()) - _LAYER_ALLOWED_KEYS)
        if extra_ly:
            return _err("INVALID_ARGS", f"layers[{idx}] has unexpected field(s): {', '.join(extra_ly)}")
        if str(ly.get("type") or "") not in VALID_VFX_LAYER_TYPES:
            return _err("INVALID_ARGS", f"layers[{idx}].type must be one of {list(VALID_VFX_LAYER_TYPES)}.")
        if not isinstance(ly.get("params"), dict) or not ly["params"]:
            return _err("INVALID_ARGS", f"layers[{idx}].params must be a non-empty object.")

    boundary_err = _check_commit_boundary(ctx, "effect.create")
    if boundary_err:
        return boundary_err

    req_vid = str(args.get("vfxId") or "").strip() or None
    if req_vid:
        existing = mgr.get_preset(req_vid) if not _accepts_kwarg(mgr.get_preset, "project_id") else (
            mgr._state.get("presets", {}).get(req_vid) if hasattr(mgr, "_state") else mgr.get_preset(req_vid, project_id=pid)
        )
        if existing:
            return _err("VFX_ID_CONFLICT", f"VFX preset '{req_vid}' already exists; refusing to overwrite.", stage="effect.create")

    try:
        preset = mgr.create_vfx_preset(
            name=name,
            layers=copy.deepcopy(raw_layers),
            description=str(args.get("description") or ""),
            vfx_id=req_vid,
            project_id=pid,
        )
    except ValueError as exc:
        msg = str(exc)
        code = "VFX_ID_CONFLICT" if "VFX_ID_CONFLICT" in msg else "INVALID_ARGS"
        return _err(code, msg, stage="effect.create")

    vid = str(preset["vfxId"])

    # Apply optional initial timeline & cues & event bindings
    tl_in = args.get("timeline")
    if isinstance(tl_in, dict):
        tl_kwargs: dict[str, Any] = {
            "duration_sec": float(tl_in.get("durationSec", 2.0)),
            "loop": bool(tl_in.get("loop", True)),
            "fps": int(tl_in.get("fps", 30)),
            "phases": tl_in.get("phases") if isinstance(tl_in.get("phases"), list) else None,
        }
        if _accepts_kwarg(mgr.configure_timeline, "project_id"):
            tl_kwargs["project_id"] = pid
        tl_res = mgr.configure_timeline(vid, **tl_kwargs)
        if not tl_res.get("ok"):
            return _err("INVALID_ARGS", str(tl_res.get("error") or "Invalid timeline config."), stage="effect.create")

    for cue in args.get("cues") or []:
        if not isinstance(cue, dict):
            return _err("INVALID_ARGS", "Each cue must be an object.", stage="effect.create")
        cue_kwargs: dict[str, Any] = {
            "time_sec": cue.get("timeSec", 0.0),
            "action_type": str(cue.get("actionType") or ""),
            "layer_id": str(cue.get("layerId") or ""),
            "params": cue.get("params") if isinstance(cue.get("params"), dict) else None,
            "phase": str(cue.get("phase") or ""),
            "label": str(cue.get("label") or ""),
        }
        if _accepts_kwarg(mgr.add_timeline_cue, "project_id"):
            cue_kwargs["project_id"] = pid
        cres = mgr.add_timeline_cue(vid, **cue_kwargs)
        if not cres.get("ok"):
            return _err("INVALID_ARGS", str(cres.get("error") or "Invalid timeline cue."), stage="effect.create")

    for binding in args.get("eventBindings") or []:
        if not isinstance(binding, dict):
            return _err("INVALID_ARGS", "Each eventBinding must be an object.", stage="effect.create")
        b_kwargs: dict[str, Any] = {
            "event_type": str(binding.get("eventType") or ""),
            "source_tag": str(binding.get("sourceTag") or ""),
            "socket_name": str(binding.get("socketName") or "Socket_VFX"),
            "cooldown_sec": binding.get("cooldownSec", 0.0),
            "pool_size": binding.get("poolSize", 8),
            "auto_cleanup_sec": binding.get("autoCleanupSec", 3.0),
            "conditions": binding.get("conditions") if isinstance(binding.get("conditions"), dict) else None,
        }
        if _accepts_kwarg(mgr.bind_event_trigger, "project_id"):
            b_kwargs["project_id"] = pid
        bres = mgr.bind_event_trigger(vid, **b_kwargs)
        if not bres.get("ok"):
            return _err("INVALID_ARGS", str(bres.get("error") or "Invalid event binding."), stage="effect.create")

    final_preset = mgr.get_preset(vid, project_id=pid) if _accepts_kwarg(mgr.get_preset, "project_id") else mgr.get_preset(vid)
    assert final_preset is not None
    if hasattr(mgr, "_ensure_preset_meta"):
        mgr._ensure_preset_meta(final_preset)
    return _ok(
        f"已在当前工程创建本地特效预设 '{vid}'（{len(final_preset.get('layers') or [])} 层）。",
        {
            "projectId": pid,
            "vfxId": vid,
            "version": _preset_version(final_preset),
            "preset": final_preset,
            "budget": _estimate_budget(final_preset, "mobile"),
            "localSaved": True,
            "engineTriggered": False,
            "scriptModified": False,
        },
        mutated=True,
        verified=True,
    )


def _handle_patch_layer(mgr: VfxWorkbenchManager, pid: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    bad = _reject_unknown_keys(args, _PATCH_LAYER_ALLOWED_KEYS, "effect.patch_layer")
    if bad:
        return bad
    vid = str(args.get("vfxId") or "").strip()
    lid = str(args.get("layerId") or "").strip()
    if not vid or not lid:
        return _err("INVALID_ARGS", "effect.patch_layer requires non-empty vfxId and layerId.")

    boundary_err = _check_commit_boundary(ctx, "effect.patch_layer")
    if boundary_err:
        return boundary_err

    preset, err = _check_preset_access(mgr, vid, pid, write=True)
    if err:
        return err
    assert preset is not None

    ver_err = _check_expected_version(preset, args.get("expectedVersion"))
    if ver_err:
        return ver_err

    patch: dict[str, Any] = {}
    if isinstance(args.get("patch"), dict):
        patch.update(copy.deepcopy(args["patch"]))
    for k in ("enabled", "delaySec", "loop", "trigger", "windSensitive", "params", "keyframes", "name"):
        if k in args:
            if k == "params" and isinstance(patch.get("params"), dict) and isinstance(args["params"], dict):
                patch["params"].update(copy.deepcopy(args["params"]))
            else:
                patch[k] = copy.deepcopy(args[k])
    if not patch:
        return _err("INVALID_ARGS", "effect.patch_layer requires at least one layer field to patch.")

    prev_layers = {str(ly.get("layerId")): copy.deepcopy(ly) for ly in preset.get("layers") or []}

    upd_kwargs: dict[str, Any] = {}
    if _accepts_kwarg(mgr.update_vfx_layer, "project_id"):
        upd_kwargs["project_id"] = pid
    if "expectedVersion" in args and _accepts_kwarg(mgr.update_vfx_layer, "expected_version_id"):
        upd_kwargs["expected_version_id"] = str(args["expectedVersion"])

    res = mgr.update_vfx_layer(vid, lid, patch, **upd_kwargs)
    if not res.get("ok"):
        code = str(res.get("code") or ("NOT_FOUND" if "not found" in str(res.get("error") or "").lower() else "INVALID_ARGS"))
        return _err(code, str(res.get("error") or "Failed to patch VFX layer."), stage="effect.patch_layer", data=res)

    updated_preset = res.get("preset") or {}
    if updated_preset.get("version") == preset.get("version") and updated_preset.get("versionId") == preset.get("versionId"):
        _bump_preset_version(mgr, vid)
        updated_preset = (mgr.get_preset(vid, project_id=pid) if _accepts_kwarg(mgr.get_preset, "project_id") else mgr.get_preset(vid)) or updated_preset

    updated_layer_id = str((res.get("updatedLayer") or {}).get("layerId") or lid)
    preserved_ids = [
        str(ly.get("layerId"))
        for ly in updated_preset.get("layers") or []
        if str(ly.get("layerId")) != updated_layer_id and prev_layers.get(str(ly.get("layerId"))) == ly
    ]
    return _ok(
        f"已局部更新特效 '{vid}' 的图层 '{updated_layer_id}'（其余 {len(preserved_ids)} 层保持不变）。",
        {
            "projectId": pid,
            "vfxId": vid,
            "layerId": updated_layer_id,
            "version": _preset_version(updated_preset),
            "updatedLayer": res.get("updatedLayer"),
            "preservedLayerIds": preserved_ids,
            "preset": updated_preset,
            "localSaved": True,
            "engineTriggered": False,
        },
        mutated=True,
        verified=True,
    )


def _handle_timeline(mgr: VfxWorkbenchManager, pid: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    bad = _reject_unknown_keys(args, _TIMELINE_ALLOWED_KEYS, "effect.timeline")
    if bad:
        return bad
    vid = str(args.get("vfxId") or "").strip()
    if not vid:
        return _err("INVALID_ARGS", "effect.timeline requires non-empty vfxId.")

    boundary_err = _check_commit_boundary(ctx, "effect.timeline")
    if boundary_err:
        return boundary_err

    preset, err = _check_preset_access(mgr, vid, pid, write=True)
    if err:
        return err
    assert preset is not None

    ver_err = _check_expected_version(preset, args.get("expectedVersion"))
    if ver_err:
        return ver_err

    if hasattr(mgr, "_ensure_preset_meta"):
        mgr._ensure_preset_meta(preset)

    has_tl_config = any(k in args for k in ("durationSec", "loop", "fps", "phases"))
    if has_tl_config:
        existing_tl = preset.get("timeline") or {}
        tl_kwargs: dict[str, Any] = {
            "duration_sec": args.get("durationSec", existing_tl.get("durationSec", 2.0)),
            "loop": args.get("loop", existing_tl.get("loop", True)),
            "fps": args.get("fps", existing_tl.get("fps", 30)),
            "phases": args.get("phases") if "phases" in args else existing_tl.get("phases"),
        }
        if _accepts_kwarg(mgr.configure_timeline, "project_id"):
            tl_kwargs["project_id"] = pid
        res = mgr.configure_timeline(vid, **tl_kwargs)
        if not res.get("ok"):
            return _err(str(res.get("code") or "INVALID_ARGS"), str(res.get("error") or "Invalid timeline config."), stage="effect.timeline", data=res)

    if args.get("replaceCues") and hasattr(mgr, "_state") and hasattr(mgr, "_save"):
        with mgr._lock:
            target = (mgr._state.get("presets") or {}).get(vid)
            if isinstance(target, dict):
                mgr._ensure_preset_meta(target)
                target["timeline"]["cues"] = []
                mgr._save()

    added_cues: list[dict[str, Any]] = []
    for cue in args.get("cues") or []:
        if not isinstance(cue, dict):
            return _err("INVALID_ARGS", "Each cue must be an object.", stage="effect.timeline")
        cue_kwargs: dict[str, Any] = {
            "time_sec": cue.get("timeSec", 0.0),
            "action_type": str(cue.get("actionType") or ""),
            "layer_id": str(cue.get("layerId") or ""),
            "params": cue.get("params") if isinstance(cue.get("params"), dict) else None,
            "phase": str(cue.get("phase") or ""),
            "label": str(cue.get("label") or ""),
        }
        if _accepts_kwarg(mgr.add_timeline_cue, "project_id"):
            cue_kwargs["project_id"] = pid
        cres = mgr.add_timeline_cue(vid, **cue_kwargs)
        if not cres.get("ok"):
            return _err(str(cres.get("code") or "INVALID_ARGS"), str(cres.get("error") or "Invalid cue."), stage="effect.timeline", data=cres)
        added_cues.append(cres["cue"])

    added_bindings: list[dict[str, Any]] = []
    for binding in args.get("eventBindings") or []:
        if not isinstance(binding, dict):
            return _err("INVALID_ARGS", "Each eventBinding must be an object.", stage="effect.timeline")
        b_kwargs: dict[str, Any] = {
            "event_type": str(binding.get("eventType") or ""),
            "source_tag": str(binding.get("sourceTag") or ""),
            "socket_name": str(binding.get("socketName") or "Socket_VFX"),
            "cooldown_sec": binding.get("cooldownSec", 0.0),
            "pool_size": binding.get("poolSize", 8),
            "auto_cleanup_sec": binding.get("autoCleanupSec", 3.0),
            "conditions": binding.get("conditions") if isinstance(binding.get("conditions"), dict) else None,
        }
        if _accepts_kwarg(mgr.bind_event_trigger, "project_id"):
            b_kwargs["project_id"] = pid
        bres = mgr.bind_event_trigger(vid, **b_kwargs)
        if not bres.get("ok"):
            return _err(str(bres.get("code") or "INVALID_ARGS"), str(bres.get("error") or "Invalid event binding."), stage="effect.timeline", data=bres)
        added_bindings.append(bres["binding"])

    _bump_preset_version(mgr, vid)
    updated = (mgr.get_preset(vid, project_id=pid) if _accepts_kwarg(mgr.get_preset, "project_id") else mgr.get_preset(vid)) or {}
    return _ok(
        f"已更新本地特效 '{vid}' 时间线元数据（新增 {len(added_cues)} 个 cue、{len(added_bindings)} 个事件绑定；未修改游戏脚本，未在引擎触发）。",
        {
            "projectId": pid,
            "vfxId": vid,
            "version": _preset_version(updated),
            "timeline": updated.get("timeline"),
            "addedCues": added_cues,
            "addedBindings": added_bindings,
            "eventBindings": updated.get("eventBindings") or [],
            "localSaved": True,
            "engineTriggered": False,
            "scriptModified": False,
        },
        mutated=True,
        verified=True,
    )


def _handle_preview(mgr: VfxWorkbenchManager, pid: str, args: dict[str, Any]) -> dict[str, Any]:
    vid = str(args.get("vfxId") or "").strip()
    if not vid:
        return _err("INVALID_ARGS", "effect.preview requires non-empty vfxId.")
    preset, err = _check_preset_access(mgr, vid, pid, write=False)
    if err:
        return err
    assert preset is not None

    sample_count = int(args.get("sampleCount", 8))
    target_platform = str(args.get("targetPlatform") or "mobile").strip().lower()

    tl_kwargs: dict[str, Any] = {"sample_count": sample_count}
    if _accepts_kwarg(mgr.preview_timeline_frames, "project_id"):
        tl_kwargs["project_id"] = pid
    frames_res = mgr.preview_timeline_frames(vid, **tl_kwargs)
    if not frames_res.get("ok"):
        return _err(str(frames_res.get("code") or "INVALID_ARGS"), str(frames_res.get("error") or "Timeline preview failed."), data=frames_res)

    budget_kwargs: dict[str, Any] = {"target_platform": target_platform}
    if _accepts_kwarg(mgr.audit_vfx_budget, "project_id"):
        budget_kwargs["project_id"] = pid
    budget_res = mgr.audit_vfx_budget(vid, **budget_kwargs)
    active_layers = [ly for ly in preset.get("layers") or [] if ly.get("enabled", True)]

    return _ok(
        f"已完成本地特效 '{vid}' 离线诊断（层数={len(active_layers)}，峰值粒子={budget_res.get('estimatedActiveParticles', 0)}，时长={frames_res.get('durationSec')}s）。",
        {
            "projectId": pid,
            "vfxId": vid,
            "previewFidelity": "approximate_preview",
            "fidelityNote": "Offline diagnostic only; not executed or rendered in a live game engine.",
            "activeLayerCount": len(active_layers),
            "peakParticles": budget_res.get("estimatedActiveParticles", 0),
            "estimatedActiveParticles": budget_res.get("estimatedActiveParticles", 0),
            "durationSec": frames_res.get("durationSec"),
            "fps": frames_res.get("fps"),
            "frames": frames_res.get("frames") or [],
            "budget": budget_res,
            "warnings": budget_res.get("warnings") or [],
            "engineTriggered": False,
        },
        mutated=False,
        verified=True,
    )


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    args = dict(args or {})
    ctx = dict(ctx or {})
    pid, mgr, err = _resolve_store(agent, ctx)
    if err or mgr is None:
        return err or _err("SCOPE_CHANGED", "VFX workbench unavailable.")

    if name == "effect.list":
        return _handle_list(mgr, pid, args)
    if name == "effect.inspect":
        return _handle_inspect(mgr, pid, args)
    if name == "effect.create":
        return _handle_create(mgr, pid, args, ctx)
    if name == "effect.patch_layer":
        return _handle_patch_layer(mgr, pid, args, ctx)
    if name == "effect.timeline":
        return _handle_timeline(mgr, pid, args, ctx)
    if name == "effect.preview":
        return _handle_preview(mgr, pid, args)
    return _err("TARGET_UNAVAILABLE", f"Unknown local effect tool: {name}")
