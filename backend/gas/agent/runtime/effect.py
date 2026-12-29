"""Local layered VFX editor & timeline runtime tools (P1-05 + b75d47c P0-B/P0-C/P1-A/P1-B).

Reuses `VfxWorkbenchManager` strictly through its atomic locked commit methods
with zero direct `_state`/`_save` access and zero Roblox Studio write permissions.
Exposes the uniform runtime tool contract:
`TOOLS`, `SCHEMAS`, `DETAILED_SCHEMAS`, `READS`, `LABELS`, `EFFECTS`, `invoke`, `undo`.
"""

from __future__ import annotations

import base64
import copy
import inspect
import json
import math
from pathlib import Path
from typing import Any, Callable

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
    {"vfxId", "layerId", "expectedVersion", "expectedVersionId", "baseVersion", "patch", "enabled", "delaySec", "loop", "trigger", "windSensitive", "params", "keyframes", "name"}
)
_TIMELINE_ALLOWED_KEYS = frozenset(
    {"vfxId", "expectedVersion", "expectedVersionId", "baseVersion", "durationSec", "loop", "fps", "phases", "cues", "eventBindings", "replaceCues"}
)
_UNDO_PREFIX = "effectundo:"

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
        "create a project-scoped local VFX preset atomically (rejects duplicate vfxId; never leaves residue)",
    ),
    (
        "effect.patch_layer",
        "{vfxId:str,layerId:str,expectedVersion?:str,baseVersion?:str,patch?:obj,enabled?:bool,delaySec?:num,"
        "loop?:bool,trigger?:str,windSensitive?:bool,params?:obj,keyframes?:arr,name?:str} "
        "patch one layer in place while preserving all other layers",
    ),
    (
        "effect.timeline",
        "{vfxId:str,expectedVersion?:str,baseVersion?:str,durationSec?:num,loop?:bool,fps?:int,phases?:Phase[],"
        "cues?:Cue[],eventBindings?:Binding[],replaceCues?:bool} "
        "atomically configure local VFX timeline phases, cues and event binding metadata (no script mutation)",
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
            "includeShared": {"type": "boolean", "default": False, "description": "Include read-only shared built-in presets."},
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
        "description": "Atomically create a layered local VFX preset with optional timeline phases, cues and event bindings. Validates everything before writing; fails with VFX_ID_CONFLICT on duplicate vfxId.",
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
        "description": "Partially update one layer of a local VFX preset under lock-internal CAS without modifying sibling layers.",
        "required": ["vfxId", "layerId"],
        "properties": {
            "vfxId": {"type": "string", "minLength": 1},
            "layerId": {"type": "string", "minLength": 1},
            "expectedVersion": {"type": ["integer", "string"], "description": "Optional versionId/revision guard enforced inside the write lock."},
            "expectedVersionId": {"type": "string", "description": "Alias for expectedVersion."},
            "baseVersion": {"type": ["integer", "string"], "description": "Alias for expectedVersion."},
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
        "description": "Atomically update local timeline phases, cues and event binding metadata under lock-internal CAS. Local metadata only; never edits game scripts or claims engine playback.",
        "required": ["vfxId"],
        "properties": {
            "vfxId": {"type": "string", "minLength": 1},
            "expectedVersion": {"type": ["integer", "string"]},
            "expectedVersionId": {"type": "string"},
            "baseVersion": {"type": ["integer", "string"], "description": "Alias for expectedVersion."},
            "durationSec": {"type": "number", "minimum": 0.1},
            "loop": {"type": "boolean"},
            "fps": {"type": "integer", "minimum": 10, "maximum": 120},
            "phases": {"type": "array"},
            "cues": {"type": "array"},
            "eventBindings": {"type": "array"},
            "replaceCues": {"type": "boolean", "default": False, "description": "Must be a JSON boolean (strings like 'false' are rejected)."},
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
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": True,
        "verified": verified,
        "mutated": mutated,
        "status": status,
        "summary": summary,
        "data": data,
    }
    if extra:
        out.update(extra)
    return out


def _encode_undo_token(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return _UNDO_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_undo_token(token: Any) -> dict[str, Any]:
    if not isinstance(token, str) or not token.startswith(_UNDO_PREFIX):
        raise ValueError("无效的本地特效撤销凭据。")
    body = token[len(_UNDO_PREFIX) :]
    pad = "=" * ((4 - len(body) % 4) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode((body + pad).encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise ValueError("本地特效撤销凭据已损坏。") from exc
    if not isinstance(data, dict) or data.get("op") not in ("delete", "restore"):
        raise ValueError("不支持的本地特效撤销类型。")
    return data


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
            msg = str(verdict.get("error") or verdict.get("message") or verdict.get("summary") or "Commit boundary rejected VFX mutation.")
            return _err(code, msg, stage=stage, data=verdict)
    ctx_ok = ctx.get("context_ok")
    if (callable(ctx_ok) and not ctx_ok()) or ctx_ok is False:
        return _err("SCOPE_CHANGED", "Project scope changed before VFX mutation.", stage=stage)
    return None


def _make_boundary_callback(ctx: dict[str, Any], stage: str) -> Callable[[], dict[str, Any] | None]:
    def _cb() -> dict[str, Any] | None:
        verdict = _check_commit_boundary(ctx, stage)
        if verdict is not None:
            return {"ok": False, "code": verdict.get("code") or "SCOPE_CHANGED", "error": verdict.get("error") or verdict.get("summary") or "Commit boundary rejected."}
        return None

    return _cb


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


def _map_access_code(raw_code: str) -> str:
    if raw_code == "SHARED_READONLY":
        return "CAPABILITY_DENIED"
    if raw_code == "not_found":
        return "NOT_FOUND"
    return raw_code or "WRONG_PROJECT"


def _check_preset_access(
    mgr: VfxWorkbenchManager,
    vfx_id: str,
    pid: str,
    *,
    write: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Strictly enforce project ownership via VfxWorkbenchManager."""
    chk_kwargs: dict[str, Any] = {}
    if _accepts_kwarg(mgr.check_preset_project_access, "for_write"):
        chk_kwargs["for_write"] = write
    if _accepts_kwarg(mgr.check_preset_project_access, "allow_shared_read"):
        chk_kwargs["allow_shared_read"] = not write
    raw_chk = mgr.check_preset_project_access(vfx_id, pid, **chk_kwargs)
    if isinstance(raw_chk, tuple) and len(raw_chk) == 2:
        preset_obj, access_err = raw_chk
        if isinstance(access_err, dict):
            code = _map_access_code(str(access_err.get("code") or access_err.get("error") or "WRONG_PROJECT"))
            return (None, _err(code, str(access_err.get("message") or access_err.get("error") or f"Access denied for VFX preset '{vfx_id}'.")))
        if preset_obj is None:
            return (None, _err("NOT_FOUND", f"VFX preset not found: {vfx_id}"))
        return (preset_obj, None)
    return (None, _err("NOT_FOUND", f"VFX preset not found: {vfx_id}"))


def _expected_version_arg(args: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    candidates: list[tuple[str, Any]] = []
    for key in ("expectedVersionId", "expectedVersion", "baseVersion"):
        if key in args and args[key] is not None and args[key] != "":
            candidates.append((key, args[key]))
    if not candidates:
        return (None, None)
    normalized: list[str] = []
    for key, raw in candidates:
        if isinstance(raw, bool) or not isinstance(raw, (str, int)):
            return (None, _err("INVALID_ARGUMENT", f"{key} must be a string or integer version identifier."))
        val = str(raw).strip()
        if val:
            normalized.append(val)
    if not normalized:
        return (None, None)
    if len(set(normalized)) > 1:
        return (
            None,
            _err(
                "INVALID_ARGUMENT",
                "Conflicting version guards supplied (expectedVersion / expectedVersionId / baseVersion).",
            ),
        )
    return (normalized[0], None)


def _require_bool(val: Any, field: str, stage: str) -> dict[str, Any] | None:
    if not isinstance(val, bool):
        return _err("INVALID_ARGUMENT", f"{field} must be a JSON boolean (true/false), got {type(val).__name__}.", stage=stage)
    return None


def _require_finite_num(val: Any, field: str, stage: str, *, min_val: float | None = None) -> dict[str, Any] | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return _err("INVALID_ARGUMENT", f"{field} must be a finite number.", stage=stage)
    num = float(val)
    if not math.isfinite(num):
        return _err("INVALID_ARGUMENT", f"{field} must be finite.", stage=stage)
    if min_val is not None and num < min_val:
        return _err("INVALID_ARGUMENT", f"{field} must be >= {min_val}.", stage=stage)
    return None


def _validate_timeline_fields(tl: dict[str, Any], stage: str) -> dict[str, Any] | None:
    if "durationSec" in tl:
        err = _require_finite_num(tl["durationSec"], "durationSec", stage, min_val=0.1)
        if err:
            return err
    if "loop" in tl:
        err = _require_bool(tl["loop"], "loop", stage)
        if err:
            return err
    if "fps" in tl:
        fps = tl["fps"]
        if isinstance(fps, bool) or not isinstance(fps, int) or fps < 10 or fps > 120:
            return _err("INVALID_ARGUMENT", "fps must be an integer between 10 and 120.", stage=stage)
    if "phases" in tl and tl["phases"] is not None:
        if not isinstance(tl["phases"], list) or any(not isinstance(ph, dict) for ph in tl["phases"]):
            return _err("INVALID_ARGUMENT", "phases must be an array of objects.", stage=stage)
    return None


def _validate_cues(cues: Any, stage: str) -> dict[str, Any] | None:
    if cues is None:
        return None
    if not isinstance(cues, list):
        return _err("INVALID_ARGUMENT", "cues must be an array of objects.", stage=stage)
    for idx, cue in enumerate(cues):
        if not isinstance(cue, dict):
            return _err("INVALID_ARGUMENT", f"cues[{idx}] must be an object.", stage=stage)
        action = str(cue.get("actionType") or "")
        if action not in VALID_TIMELINE_CUE_TYPES:
            return _err("INVALID_ARGUMENT", f"cues[{idx}].actionType '{action}' is invalid; expected one of {sorted(VALID_TIMELINE_CUE_TYPES)}.", stage=stage)
        err = _require_finite_num(cue.get("timeSec"), f"cues[{idx}].timeSec", stage, min_val=0.0)
        if err:
            return err
        if "params" in cue and cue["params"] is not None and not isinstance(cue["params"], dict):
            return _err("INVALID_ARGUMENT", f"cues[{idx}].params must be an object.", stage=stage)
    return None


def _validate_event_bindings(bindings: Any, stage: str) -> dict[str, Any] | None:
    if bindings is None:
        return None
    if not isinstance(bindings, list):
        return _err("INVALID_ARGUMENT", "eventBindings must be an array of objects.", stage=stage)
    for idx, b in enumerate(bindings):
        if not isinstance(b, dict):
            return _err("INVALID_ARGUMENT", f"eventBindings[{idx}] must be an object.", stage=stage)
        evt = str(b.get("eventType") or "")
        if evt not in VALID_VFX_EVENT_TYPES:
            return _err("INVALID_ARGUMENT", f"eventBindings[{idx}].eventType '{evt}' is invalid; expected one of {sorted(VALID_VFX_EVENT_TYPES)}.", stage=stage)
        if "cooldownSec" in b:
            err = _require_finite_num(b["cooldownSec"], f"eventBindings[{idx}].cooldownSec", stage, min_val=0.0)
            if err:
                return err
        if "autoCleanupSec" in b:
            err = _require_finite_num(b["autoCleanupSec"], f"eventBindings[{idx}].autoCleanupSec", stage, min_val=0.2)
            if err:
                return err
        if "poolSize" in b:
            ps = b["poolSize"]
            if isinstance(ps, bool) or not isinstance(ps, int) or ps < 1:
                return _err("INVALID_ARGUMENT", f"eventBindings[{idx}].poolSize must be an integer >= 1.", stage=stage)
        if "conditions" in b and b["conditions"] is not None and not isinstance(b["conditions"], dict):
            return _err("INVALID_ARGUMENT", f"eventBindings[{idx}].conditions must be an object.", stage=stage)
    return None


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
        return _err("INVALID_ARGUMENT", f"{name}: unexpected field(s): {', '.join(extra)}", stage=name)
    return None


def _handle_list(mgr: VfxWorkbenchManager, pid: str, args: dict[str, Any]) -> dict[str, Any]:
    if "includeShared" in args:
        err = _require_bool(args["includeShared"], "includeShared", "effect.list")
        if err:
            return err
    include_shared = bool(args.get("includeShared", False))
    raw = mgr.list_presets(project_id=pid, include_shared=include_shared)

    effects: list[dict[str, Any]] = []
    for p in raw:
        vid = str(p.get("vfxId") or "")
        owner = str(p.get("projectId") or "").strip()
        is_shared = bool(p.get("shared")) or vid in _DEFAULT_EXCLUDED_PRESET_IDS
        if owner == pid or (include_shared and is_shared and not owner):
            effects.append(p)

    items = [
        {
            "vfxId": p.get("vfxId"),
            "name": p.get("name"),
            "projectId": p.get("projectId", ""),
            "layerCount": len(p.get("layers") or []),
            "version": _preset_version(p),
            "versionId": p.get("versionId") or _preset_version(p),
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
        return _err("INVALID_ARGUMENT", "effect.inspect requires non-empty vfxId.", stage="effect.inspect")
    preset, err = _check_preset_access(mgr, vid, pid, write=False)
    if err:
        return err
    assert preset is not None
    if hasattr(mgr, "_ensure_preset_meta"):
        mgr._ensure_preset_meta(preset)
    budget = _estimate_budget(preset, "mobile")
    ver = _preset_version(preset)
    return _ok(
        f"已读取特效预设 '{vid}'（{len(preset.get('layers') or [])} 层，version={ver}）。",
        {
            "projectId": pid,
            "vfxId": vid,
            "version": ver,
            "versionId": ver,
            "preset": preset,
            "budget": budget,
            "engineTriggered": False,
        },
        mutated=False,
        verified=True,
    )


def _handle_create(mgr: VfxWorkbenchManager, pid: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    stage = "effect.create"
    bad = _reject_unknown_keys(args, _CREATE_ALLOWED_KEYS, stage)
    if bad:
        return bad
    name = str(args.get("name") or "").strip()
    if not name:
        return _err("INVALID_ARGUMENT", "effect.create requires non-empty name.", stage=stage)
    raw_layers = args.get("layers")
    if not isinstance(raw_layers, list) or not raw_layers:
        return _err("INVALID_ARGUMENT", "effect.create requires a non-empty layers array.", stage=stage)
    for idx, ly in enumerate(raw_layers):
        if not isinstance(ly, dict):
            return _err("INVALID_ARGUMENT", f"layers[{idx}] must be an object.", stage=stage)
        extra_ly = sorted(set(ly.keys()) - _LAYER_ALLOWED_KEYS)
        if extra_ly:
            return _err("INVALID_ARGUMENT", f"layers[{idx}] has unexpected field(s): {', '.join(extra_ly)}", stage=stage)
        if str(ly.get("type") or "") not in VALID_VFX_LAYER_TYPES:
            return _err("INVALID_ARGUMENT", f"layers[{idx}].type must be one of {list(VALID_VFX_LAYER_TYPES)}.", stage=stage)
        if not isinstance(ly.get("params"), dict) or not ly["params"]:
            return _err("INVALID_ARGUMENT", f"layers[{idx}].params must be a non-empty object.", stage=stage)
        for bf in ("enabled", "loop", "windSensitive"):
            if bf in ly:
                berr = _require_bool(ly[bf], f"layers[{idx}].{bf}", stage)
                if berr:
                    return berr
        if "delaySec" in ly:
            derr = _require_finite_num(ly["delaySec"], f"layers[{idx}].delaySec", stage, min_val=0.0)
            if derr:
                return derr

    tl_in = args.get("timeline")
    if tl_in is not None:
        if not isinstance(tl_in, dict):
            return _err("INVALID_ARGUMENT", "timeline must be an object.", stage=stage)
        tl_err = _validate_timeline_fields(tl_in, stage)
        if tl_err:
            return tl_err
    cues_err = _validate_cues(args.get("cues"), stage)
    if cues_err:
        return cues_err
    bind_err = _validate_event_bindings(args.get("eventBindings"), stage)
    if bind_err:
        return bind_err

    boundary_err = _check_commit_boundary(ctx, stage)
    if boundary_err:
        return boundary_err

    req_vid = str(args.get("vfxId") or "").strip() or None
    boundary_cb = _make_boundary_callback(ctx, stage)

    # Single atomic call: full validation + lock-internal duplicate/boundary check + single write
    try:
        create_kwargs: dict[str, Any] = {
            "name": name,
            "layers": copy.deepcopy(raw_layers),
            "description": str(args.get("description") or ""),
            "vfx_id": req_vid,
            "project_id": pid,
            "timeline": copy.deepcopy(tl_in) if isinstance(tl_in, dict) else None,
            "cues": copy.deepcopy(args["cues"]) if "cues" in args and args["cues"] is not None else None,
            "event_bindings": copy.deepcopy(args["eventBindings"]) if "eventBindings" in args and args["eventBindings"] is not None else None,
            "commit_boundary": boundary_cb,
        }
        call_kwargs = {k: v for k, v in create_kwargs.items() if _accepts_kwarg(mgr.create_vfx_preset, k)}
        res = mgr.create_vfx_preset(**call_kwargs)
    except ValueError as exc:
        msg = str(exc)
        if "VFX_ID_CONFLICT" in msg:
            code = "VFX_ID_CONFLICT"
        elif "SCOPE_CHANGED" in msg or "CONTEXT_CHANGED" in msg:
            code = "SCOPE_CHANGED"
        else:
            code = "INVALID_ARGUMENT"
        return _err(code, msg, stage=stage)

    if isinstance(res, dict) and res.get("ok") is False:
        code = _map_access_code(str(res.get("code") or "INVALID_ARGUMENT"))
        return _err(code, str(res.get("error") or res.get("message") or "Failed to create VFX preset."), stage=stage, data=res)

    final_preset = res.get("preset") if isinstance(res, dict) and isinstance(res.get("preset"), dict) else res
    if not isinstance(final_preset, dict) or not final_preset.get("vfxId"):
        return _err("INTERNAL_ERROR", "VFX manager returned invalid preset payload.", stage=stage)

    vid = str(final_preset["vfxId"])
    ver = str(final_preset.get("versionId") or _preset_version(final_preset))
    undo_token = _encode_undo_token(
        {
            "op": "delete",
            "vfxId": vid,
            "projectId": pid,
            "expectedVersionId": ver,
        }
    )
    return _ok(
        f"已在当前工程创建本地特效预设 '{vid}'（{len(final_preset.get('layers') or [])} 层）。",
        {
            "projectId": pid,
            "vfxId": vid,
            "version": ver,
            "versionId": ver,
            "preset": final_preset,
            "budget": _estimate_budget(final_preset, "mobile"),
            "localSaved": True,
            "engineTriggered": False,
            "scriptModified": False,
        },
        mutated=True,
        verified=True,
        extra={"undoToken": undo_token},
    )


def _handle_patch_layer(mgr: VfxWorkbenchManager, pid: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    stage = "effect.patch_layer"
    bad = _reject_unknown_keys(args, _PATCH_LAYER_ALLOWED_KEYS, stage)
    if bad:
        return bad
    vid = str(args.get("vfxId") or "").strip()
    lid = str(args.get("layerId") or "").strip()
    if not vid or not lid:
        return _err("INVALID_ARGUMENT", "effect.patch_layer requires non-empty vfxId and layerId.", stage=stage)

    expected_ver, exp_err = _expected_version_arg(args)
    if exp_err:
        return exp_err

    boundary_err = _check_commit_boundary(ctx, stage)
    if boundary_err:
        return boundary_err

    patch: dict[str, Any] = {}
    if "patch" in args and args["patch"] is not None:
        if not isinstance(args["patch"], dict):
            return _err("INVALID_ARGUMENT", "patch must be an object.", stage=stage)
        patch.update(copy.deepcopy(args["patch"]))
    for k in ("enabled", "delaySec", "loop", "trigger", "windSensitive", "params", "keyframes", "name"):
        if k in args:
            if k == "params" and isinstance(patch.get("params"), dict) and isinstance(args["params"], dict):
                patch["params"].update(copy.deepcopy(args["params"]))
            else:
                patch[k] = copy.deepcopy(args[k])
    if not patch:
        return _err("INVALID_ARGUMENT", "effect.patch_layer requires at least one layer field to patch.", stage=stage)
    for bf in ("enabled", "loop", "windSensitive"):
        if bf in patch:
            berr = _require_bool(patch[bf], bf, stage)
            if berr:
                return berr
    if "delaySec" in patch:
        derr = _require_finite_num(patch["delaySec"], "delaySec", stage, min_val=0.0)
        if derr:
            return derr

    preset_before, err = _check_preset_access(mgr, vid, pid, write=True)
    if err:
        return err
    assert preset_before is not None
    prev_layers = {str(ly.get("layerId")): copy.deepcopy(ly) for ly in preset_before.get("layers") or []}

    upd_kwargs: dict[str, Any] = {
        "project_id": pid,
        "commit_boundary": _make_boundary_callback(ctx, stage),
    }
    if expected_ver is not None:
        upd_kwargs["expected_version_id"] = expected_ver
    call_kwargs = {k: v for k, v in upd_kwargs.items() if _accepts_kwarg(mgr.update_vfx_layer, k)}

    res = mgr.update_vfx_layer(vid, lid, patch, **call_kwargs)
    if not res.get("ok"):
        code = _map_access_code(str(res.get("code") or ("NOT_FOUND" if "not found" in str(res.get("error") or "").lower() else "INVALID_ARGUMENT")))
        return _err(code, str(res.get("error") or res.get("message") or "Failed to patch VFX layer."), stage=stage, data=res)

    updated_preset = res.get("preset") or {}
    new_ver = str(res.get("versionId") or _preset_version(updated_preset))
    prev_preset = res.get("previousPreset") or preset_before
    prev_ver = str(res.get("previousVersionId") or _preset_version(prev_preset))

    updated_layer_id = str((res.get("updatedLayer") or {}).get("layerId") or lid)
    preserved_ids = [
        str(ly.get("layerId"))
        for ly in updated_preset.get("layers") or []
        if str(ly.get("layerId")) != updated_layer_id and prev_layers.get(str(ly.get("layerId"))) == ly
    ]
    undo_token = _encode_undo_token(
        {
            "op": "restore",
            "vfxId": vid,
            "projectId": pid,
            "previousPreset": prev_preset,
            "previousVersionId": prev_ver,
            "expectedCurrentVersionId": new_ver,
        }
    )
    return _ok(
        f"已局部更新特效 '{vid}' 的图层 '{updated_layer_id}'（其余 {len(preserved_ids)} 层保持不变）。",
        {
            "projectId": pid,
            "vfxId": vid,
            "layerId": updated_layer_id,
            "version": new_ver,
            "versionId": new_ver,
            "previousVersionId": prev_ver,
            "updatedLayer": res.get("updatedLayer"),
            "preservedLayerIds": preserved_ids,
            "preset": updated_preset,
            "localSaved": True,
            "engineTriggered": False,
        },
        mutated=True,
        verified=True,
        extra={"undoToken": undo_token},
    )


def _handle_timeline(mgr: VfxWorkbenchManager, pid: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    stage = "effect.timeline"
    bad = _reject_unknown_keys(args, _TIMELINE_ALLOWED_KEYS, stage)
    if bad:
        return bad
    vid = str(args.get("vfxId") or "").strip()
    if not vid:
        return _err("INVALID_ARGUMENT", "effect.timeline requires non-empty vfxId.", stage=stage)

    expected_ver, exp_err = _expected_version_arg(args)
    if exp_err:
        return exp_err

    # Strict validation BEFORE touching storage (zero partial clearing or mutation on invalid input)
    if "replaceCues" in args:
        rc_err = _require_bool(args["replaceCues"], "replaceCues", stage)
        if rc_err:
            return rc_err
    tl_err = _validate_timeline_fields(args, stage)
    if tl_err:
        return tl_err
    cues_err = _validate_cues(args.get("cues"), stage)
    if cues_err:
        return cues_err
    bind_err = _validate_event_bindings(args.get("eventBindings"), stage)
    if bind_err:
        return bind_err

    boundary_err = _check_commit_boundary(ctx, stage)
    if boundary_err:
        return boundary_err

    # Single atomic locked call to VfxWorkbenchManager.configure_timeline (preserves interposition hooks)
    tl_kwargs: dict[str, Any] = {
        "project_id": pid,
        "commit_boundary": _make_boundary_callback(ctx, stage),
    }
    if expected_ver is not None:
        tl_kwargs["expected_version_id"] = expected_ver
    if "durationSec" in args:
        tl_kwargs["duration_sec"] = args["durationSec"]
    if "loop" in args:
        tl_kwargs["loop"] = args["loop"]
    if "fps" in args:
        tl_kwargs["fps"] = args["fps"]
    if "phases" in args:
        tl_kwargs["phases"] = copy.deepcopy(args["phases"])
    if "cues" in args and args["cues"] is not None:
        tl_kwargs["cues"] = copy.deepcopy(args["cues"])
    if "replaceCues" in args:
        tl_kwargs["replace_cues"] = args["replaceCues"]
    if "eventBindings" in args and args["eventBindings"] is not None:
        tl_kwargs["event_bindings"] = copy.deepcopy(args["eventBindings"])

    call_kwargs = {k: v for k, v in tl_kwargs.items() if _accepts_kwarg(mgr.configure_timeline, k)}
    res = mgr.configure_timeline(vid, **call_kwargs)
    if not res.get("ok"):
        code = _map_access_code(str(res.get("code") or "INVALID_ARGUMENT"))
        return _err(code, str(res.get("error") or res.get("message") or "Timeline update rejected."), stage=stage, data=res)

    updated = res.get("preset") or mgr.get_preset(vid, project_id=pid) or {}
    new_ver = str(res.get("versionId") or _preset_version(updated))
    prev_ver = str(res.get("previousVersionId") or "")
    prev_preset = res.get("previousPreset")

    undo_extra: dict[str, Any] = {}
    if isinstance(prev_preset, dict):
        undo_extra["undoToken"] = _encode_undo_token(
            {
                "op": "restore",
                "vfxId": vid,
                "projectId": pid,
                "previousPreset": prev_preset,
                "previousVersionId": prev_ver,
                "expectedCurrentVersionId": new_ver,
            }
        )

    added_cues = list(res.get("addedCues") or [])
    added_bindings = list(res.get("addedBindings") or [])
    return _ok(
        f"已原子更新本地特效 '{vid}' 时间线元数据（新增 {len(added_cues)} 个 cue、{len(added_bindings)} 个事件绑定；未修改游戏脚本，未在引擎触发）。",
        {
            "projectId": pid,
            "vfxId": vid,
            "version": new_ver,
            "versionId": new_ver,
            "previousVersionId": prev_ver,
            "timeline": res.get("timeline") or updated.get("timeline"),
            "addedCues": added_cues,
            "addedBindings": added_bindings,
            "eventBindings": updated.get("eventBindings") or [],
            "localSaved": True,
            "engineTriggered": False,
            "scriptModified": False,
        },
        mutated=True,
        verified=True,
        extra=undo_extra,
    )


def _handle_preview(mgr: VfxWorkbenchManager, pid: str, args: dict[str, Any]) -> dict[str, Any]:
    vid = str(args.get("vfxId") or "").strip()
    if not vid:
        return _err("INVALID_ARGUMENT", "effect.preview requires non-empty vfxId.", stage="effect.preview")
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
        return _err(str(frames_res.get("code") or "INVALID_ARGUMENT"), str(frames_res.get("error") or "Timeline preview failed."), stage="effect.preview", data=frames_res)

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


def _handle_undo(mgr: VfxWorkbenchManager, pid: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Internal host-only undo handler routed by `transactions.undo_in_lock` (never exposed to LLM)."""
    stage = "effect.undo"
    boundary_err = _check_commit_boundary(ctx, stage)
    if boundary_err is not None:
        return boundary_err

    try:
        tok = _decode_undo_token(args.get("undoToken"))
    except ValueError as exc:
        return _err("INVALID_UNDO_TOKEN", str(exc), stage=stage)

    if str(tok.get("projectId") or "").strip() != pid:
        return _err("WRONG_PROJECT", "撤销凭据不属于当前工程，已拒绝跨工程撤销。", stage=stage)

    vid = str(tok.get("vfxId") or "").strip()
    if not vid:
        return _err("INVALID_UNDO_TOKEN", "撤销凭据缺少 vfxId。", stage=stage)

    boundary_cb = _make_boundary_callback(ctx, stage)
    op = tok.get("op")

    if op == "delete":
        exp_ver = str(tok.get("expectedVersionId") or "").strip()
        del_res = mgr.delete_vfx_preset(
            vid,
            expected_version_id=exp_ver,
            project_id=pid,
            commit_boundary=boundary_cb,
        )
        if not del_res.get("ok"):
            code = _map_access_code(str(del_res.get("code") or "VERSION_CONFLICT"))
            return _err(code, str(del_res.get("error") or del_res.get("message") or f"无法撤销创建特效 '{vid}'。"), stage=stage, data=del_res)
        return _ok(
            f"已撤回创建本地特效预设 '{vid}'。",
            {
                "projectId": pid,
                "vfxId": vid,
                "undoneOp": "create",
                "deleted": True,
                "readback": {"vfxId": vid, "exists": False},
            },
            mutated=True,
            verified=True,
        )

    if op == "restore":
        snapshot = tok.get("previousPreset")
        if not isinstance(snapshot, dict):
            return _err("INVALID_UNDO_TOKEN", "撤销凭据缺少 previousPreset 快照。", stage=stage)
        exp_cur = str(tok.get("expectedCurrentVersionId") or "").strip()
        rst_res = mgr.restore_preset_snapshot(
            vid,
            snapshot=copy.deepcopy(snapshot),
            expected_current_version_id=exp_cur,
            project_id=pid,
            commit_boundary=boundary_cb,
        )
        if not rst_res.get("ok"):
            code = _map_access_code(str(rst_res.get("code") or "VERSION_CONFLICT"))
            return _err(code, str(rst_res.get("error") or rst_res.get("message") or f"无法撤回特效 '{vid}' 的改动。"), stage=stage, data=rst_res)
        restored = rst_res.get("preset") or {}
        new_ver = str(rst_res.get("versionId") or _preset_version(restored))
        return _ok(
            f"已撤回本地特效 '{vid}' 的修改并恢复至快照版本（当前 versionId={new_ver}）。",
            {
                "projectId": pid,
                "vfxId": vid,
                "undoneOp": "restore",
                "version": new_ver,
                "versionId": new_ver,
                "preset": restored,
                "readback": {"vfxId": vid, "versionId": new_ver, "exists": True},
            },
            mutated=True,
            verified=True,
        )

    return _err("INVALID_UNDO_TOKEN", f"Unsupported undo op: {op}", stage=stage)


def undo(agent: Any, token_payload: dict[str, Any] | str, ctx: dict[str, Any]) -> dict[str, Any]:
    """Synchronous helper matching the b75d47c P1-B `effect.undo(agent, token_payload, ctx)` contract."""
    pid, mgr, err = _resolve_store(agent, dict(ctx or {}))
    if err or mgr is None:
        return err or _err("SCOPE_CHANGED", "VFX workbench unavailable.", stage="effect.undo")
    token = token_payload if isinstance(token_payload, str) else _encode_undo_token(dict(token_payload))
    return _handle_undo(mgr, pid, {"undoToken": token}, dict(ctx or {}))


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
    if name == "effect.undo":
        return _handle_undo(mgr, pid, args, ctx)
    return _err("TARGET_UNAVAILABLE", f"Unknown local effect tool: {name}")
