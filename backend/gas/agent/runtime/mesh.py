"""Controlled 3D mesh generation, GLB preflight, and PBR/Toon material runtime tools.

Exposes the uniform runtime tool contract (`TOOLS`, `SCHEMAS`, `READS`, `LABELS`,
`EFFECTS`, `invoke`). Available on all four project platforms for local authoring
without granting any Roblox Studio write permission.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import inspect
import json
import math
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any

from ...engines.asset_vfx_workbench import AssetWorkbenchManager
from ...engines.blender_runner import (
    find_blender_exe,
    find_mesh_qa_script,
    run_blender_mesh_qa,
    run_blender_script,
)
from ...engines.forma_runner import find_sculta_command, run_sculta_eval
from ...engines.glb_preflight import _parse_glb_json, inspect_glb_preflight
from ..creator_workbench_tools import workbench_service
from .. import editor_tasks as tasks
from .contracts import digest
from .editors import (
    build_model_frame_event,
    resolve_delivery_mode,
    resolve_model_frames_enabled,
    validate_model_frame_ack,
)

SCHEMA_VERSION = "1.0"

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_SAFE_IDENT_RE = re.compile(r"[^A-Za-z0-9_]")
_SCULTA_RESERVED = frozenset(
    {
        "def",
        "for",
        "in",
        "range",
        "box",
        "cyl",
        "cone",
        "sphere",
        "torus",
        "pipe",
        "gear",
        "mat",
        "color",
        "add",
        "cut",
        "intersect",
        "bevel",
        "move",
        "rot",
        "scale",
        "units",
        "del",
        "load",
        "true",
        "false",
        "pi",
    }
)

_GENERATE_ALLOWED_KEYS = frozenset(
    {
        "backend",
        "title",
        "name",
        "category",
        "primitives",
        "operations",
        "toonProfile",
        "previewSize",
        "runQa",
        "tags",
        "draftId",
        "baseVersion",
        "candidateId",
        "primitivePatches",
        "removePrimitives",
        "addPrimitives",
        "qaPage",
        "qaPageSize",
    }
)
_PRIMITIVE_ALLOWED_KEYS = frozenset(
    {
        "name",
        "type",
        "shape",
        "pos",
        "size",
        "rot",
        "radius",
        "radiusTop",
        "radiusBottom",
        "tubeRadius",
        "height",
        "segments",
        "color",
        "material",
        "metallic",
        "roughness",
        "emissiveColor",
        "emissiveStrength",
    }
)
_OP_ALLOWED_KEYS = frozenset(
    {
        "op",
        "target",
        "other",
        "edges",
        "width",
        "segments",
        "cuts",
        "axis",
        "angle",
    }
)
_TOON_ALLOWED_KEYS = frozenset(
    {
        "shading",
        "bands",
        "shadowThreshold",
        "shadowSoftness",
        "shadowTint",
        "rimColor",
        "rimStrength",
        "specularStep",
        "outline",
        "lightDirection",
        "lightAzimuth",
        "lightElevation",
    }
)
_OUTLINE_ALLOWED_KEYS = frozenset({"enabled", "width", "color"})
_MATERIAL_PATCH_ALLOWED_KEYS = frozenset(
    {
        "draftId",
        "baseVersion",
        "materialId",
        "baseColor",
        "metallic",
        "roughness",
        "normalStrength",
        "emissiveColor",
        "emissiveStrength",
        "robloxMaterial",
        "targetPart",
        "shading",
        "bands",
        "shadowThreshold",
        "shadowSoftness",
        "shadowTint",
        "rimColor",
        "rimStrength",
        "specularStep",
        "outline",
        "lightDirection",
        "toonProfile",
    }
)

_BLENDER_PRIMITIVES = frozenset({"box", "cube", "sphere", "ball", "cylinder", "cone", "torus", "plane", "wedge"})
_SCULTA_PRIMITIVES = frozenset({"box", "cube", "sphere", "ball", "cylinder", "cone", "torus", "pipe"})
_BLENDER_OPS = frozenset({"bevel", "subdivide", "mirror", "smooth_shade"})
_SCULTA_OPS = frozenset({"bevel", "cut", "add", "intersect"})
_SCULTA_EDGE_SELECTORS = frozenset({"vertical", "top_rim", "bottom_rim", "outer_rim", "sharp", "all"})

TOOLS: list[tuple[str, str]] = [
    (
        "mesh.capabilities",
        "{} read-only probe of local Blender, Sculta/Forma, and GLB preflight availability",
    ),
    (
        "mesh.inspect_glb",
        "{path?:str,draftId?:str,maxTriangles?:int,maxFileMb?:num,maxOriginDistance?:num} "
        "project-scoped GLB preflight and structure inspection",
    ),
    (
        "mesh.generate",
        "{backend?:'sculta'|'blender',title?:str,primitives?:Prim[],draftId?:str,baseVersion?:str,"
        "candidateId?:str,primitivePatches?:Patch[],removePrimitives?:(str|int)[],addPrimitives?:Prim[],"
        "operations?:Op[],toonProfile?:Toon,category?:str,previewSize?:int,runQa?:bool} "
        "sandboxed parametric mesh (pass primitives, OR draftId+baseVersion+primitivePatches to iterate same draft, OR candidateId+primitivePatches)",
    ),
    (
        "material.inspect",
        "{draftId:str,versionId?:str,materialId?:str} read draft material slots, PBR/toon profile and rig refs",
    ),
    (
        "material.patch",
        "{draftId:str,baseVersion:str,materialId?:str,baseColor?:hex,metallic?:num,roughness?:num,"
        "normalStrength?:num,emissiveColor?:hex,emissiveStrength?:num,robloxMaterial?:str,"
        "shading?:'pbr'|'toon',bands?:2..5,shadowThreshold?:num,shadowSoftness?:num,shadowTint?:hex,"
        "rimColor?:hex,rimStrength?:num,specularStep?:num,outline?:{enabled?:bool,width?:num,color?:hex},"
        "lightDirection?:[x,y,z]} patch material slot as new version",
    ),
]

SCHEMAS: dict[str, str] = dict(TOOLS)

READS: frozenset[str] = frozenset({"mesh.capabilities", "mesh.inspect_glb", "material.inspect"})

LABELS: dict[str, str] = {
    "mesh.capabilities": "探测本地 3D 建模后端能力",
    "mesh.inspect_glb": "预检工程内 GLB 网格与结构",
    "mesh.generate": "在受控沙箱中生成 3D 网格与草稿",
    "material.inspect": "读取草稿材质槽、三渲二与骨骼引用",
    "material.patch": "按版本局部修改材质或三渲二参数",
}

EFFECTS: dict[str, str] = {
    "mesh.capabilities": "read",
    "mesh.inspect_glb": "read",
    "mesh.generate": "create",
    "material.inspect": "read",
    "material.patch": "modify",
}

DETAILED_SCHEMAS: dict[str, dict[str, Any]] = {
    "mesh.capabilities": {
        "description": "Read-only probe of local Blender, Sculta/Forma, and GLB preflight availability. Never runs project scripts.",
        "args": {},
        "returns": ["installed", "accessible", "version", "supportedBackends", "supportedFormats", "supportedPrimitives", "supportedOperations", "reasonCode"],
    },
    "mesh.inspect_glb": {
        "description": "Project-scoped GLB preflight and structure inspection. Rejects out-of-scope paths and stale GLBs on geometry-modified drafts.",
        "args": {
            "path": {"type": "string", "required": False, "description": "Project-relative .glb path inside project root."},
            "draftId": {"type": "string", "required": False, "description": "Draft ID in the active project; rejects STALE_GLB_ARTIFACT if geometry changed."},
            "maxTriangles": {"type": "integer", "required": False, "default": 20000, "min": 1},
            "maxFileMb": {"type": "number", "required": False, "default": 20.0, "min": 0.01},
            "maxOriginDistance": {"type": "number", "required": False, "default": 5.0, "min": 0.0},
            "profile": {"type": "string", "required": False, "default": "roblox_default"},
        },
        "errorCodes": ["PATH_OUT_OF_SCOPE", "WRONG_PROJECT", "UNOWNED_DRAFT", "STALE_GLB_ARTIFACT", "NO_GLB_ARTIFACT", "INVALID_FORMAT"],
    },
    "mesh.generate": {
        "description": (
            "Sandboxed parametric mesh generation producing GLB + preview PNG + editable recipe source + immutable draft version. "
            "Provide EITHER full `primitives` OR `candidateId` + `primitivePatches` (retrying a failed candidate), "
            "OR `draftId` + `baseVersion` + `primitivePatches`/`removePrimitives`/`addPrimitives` "
            "(in-place iteration updating the SAME draftId as a new version while preserving untouched parts and manual overlays). "
            "Stages in temp dir and runs preflight + QA before publishing; arbitrary code/commands are forbidden."
        ),
        "coordinateSystem": "Y-up meters, right-handed; rotations in radians (auto-converted to Z-up for Blender/Sculta).",
        "args": {
            "backend": {"type": "string", "required": False, "enum": ["sculta", "blender"], "description": "Required for new draft; defaults to existing draft/candidate backend when iterating."},
            "title": {"type": "string", "required": False, "minLength": 1, "maxLength": 80, "description": "Required for new draft; defaults to existing draft/candidate title when iterating."},
            "draftId": {"type": "string", "required": False, "description": "Existing saved draftId to iterate in-place as a new version (must pass matching baseVersion)."},
            "baseVersion": {"type": "string", "required": False, "description": "Required with draftId: current draft versionId for optimistic concurrency."},
            "category": {"type": "string", "required": False, "default": "props", "maxLength": 40},
            "previewSize": {"type": "integer", "required": False, "default": 512, "min": 128, "max": 1024},
            "runQa": {"type": "boolean", "required": False, "default": True},
            "tags": {"type": "array", "required": False, "items": "string", "maxItems": 12},
            "primitives": {
                "type": "array",
                "required": False,
                "description": "Required when candidateId is omitted. Provide EITHER primitives OR candidateId + primitivePatches.",
                "minItems": 1,
                "maxItems": 64,
                "items": {
                    "name": {"type": "string", "required": False, "description": "Sanitized identifier; unique within recipe."},
                    "type": {
                        "type": "string",
                        "required": False,
                        "default": "box",
                        "enumByBackend": {
                            "blender": sorted(_BLENDER_PRIMITIVES),
                            "sculta": sorted(_SCULTA_PRIMITIVES),
                        },
                    },
                    "pos": {"type": "number[3]", "required": False, "default": [0.0, 0.5, 0.0], "min": -200.0, "max": 200.0, "unit": "m"},
                    "size": {"type": "number[3]", "required": False, "default": [1.0, 1.0, 1.0], "min": 0.01, "max": 200.0, "unit": "m"},
                    "rot": {"type": "number[3]", "required": False, "default": [0.0, 0.0, 0.0], "min": -62.84, "max": 62.84, "unit": "rad"},
                    "radius": {"type": "number", "required": False, "min": 0.005, "max": 100.0, "unit": "m"},
                    "radiusTop": {"type": "number", "required": False, "min": 0.0, "max": 100.0, "unit": "m"},
                    "radiusBottom": {"type": "number", "required": False, "min": 0.005, "max": 100.0, "unit": "m"},
                    "tubeRadius": {"type": "number", "required": False, "min": 0.005, "max": 50.0, "unit": "m"},
                    "height": {"type": "number", "required": False, "min": 0.01, "max": 200.0, "unit": "m"},
                    "segments": {"type": "integer", "required": False, "default": 24, "min": 6, "max": 64},
                    "color": {"type": "hex", "required": False, "default": "#c8a97e", "pattern": "^#[0-9a-fA-F]{6}$"},
                    "material": {"type": "string", "required": False, "default": "primary"},
                    "metallic": {"type": "number", "required": False, "default": 0.0, "min": 0.0, "max": 1.0},
                    "roughness": {"type": "number", "required": False, "default": 0.5, "min": 0.0, "max": 1.0},
                    "emissiveColor": {"type": "hex", "required": False, "default": "#000000"},
                    "emissiveStrength": {"type": "number", "required": False, "default": 0.0, "min": 0.0, "max": 10.0},
                },
            },
            "operations": {
                "type": "array",
                "required": False,
                "maxItems": 32,
                "items": {
                    "op": {
                        "type": "string",
                        "required": True,
                        "enumByBackend": {
                            "blender": sorted(_BLENDER_OPS),
                            "sculta": sorted(_SCULTA_OPS),
                        },
                    },
                    "target": {"type": "string", "required": True, "description": "Declared primitive name."},
                    "other": {"type": "string", "required": False, "description": "Required for sculta cut/add/intersect; different primitive name."},
                    "edges": {"type": "string", "required": False, "enum": sorted(_SCULTA_EDGE_SELECTORS), "default": "all"},
                    "width": {"type": "number", "required": False, "min": 0.001, "max": 5.0, "default": 0.04},
                    "segments": {"type": "integer", "required": False, "min": 1, "max": 6, "default": 2},
                    "cuts": {"type": "integer", "required": False, "min": 1, "max": 3, "default": 1},
                    "axis": {"type": "string", "required": False, "enum": ["x", "y", "z"], "default": "x"},
                    "angle": {"type": "number", "required": False, "min": 1.0, "max": 180.0, "default": 35.0, "unit": "deg"},
                },
            },
            "toonProfile": {
                "type": "object",
                "required": False,
                "fields": {
                    "shading": {"type": "string", "enum": ["pbr", "toon"], "default": "toon"},
                    "bands": {"type": "integer", "min": 2, "max": 5, "default": 3},
                    "shadowThreshold": {"type": "number", "min": 0.0, "max": 1.0, "default": 0.45},
                    "shadowSoftness": {"type": "number", "min": 0.0, "max": 1.0, "default": 0.06},
                    "shadowTint": {"type": "hex", "default": "#3a3e66"},
                    "rimColor": {"type": "hex", "default": "#ffffff"},
                    "rimStrength": {"type": "number", "min": 0.0, "max": 2.0, "default": 0.35},
                    "specularStep": {"type": "number", "min": 0.0, "max": 1.0, "default": 0.7},
                    "outline": {
                        "type": "object",
                        "fields": {
                            "enabled": {"type": "boolean", "default": False},
                            "width": {"type": "number", "min": 0.0, "max": 0.2, "default": 0.02},
                            "color": {"type": "hex", "default": "#1a1a24"},
                        },
                    },
                    "lightDirection": {"type": "number[3]", "default": [0.6, 0.8, 0.5], "description": "Non-zero vector."},
                    "lightAzimuth": {"type": "number", "min": -360.0, "max": 360.0, "unit": "deg"},
                    "lightElevation": {"type": "number", "min": -90.0, "max": 90.0, "unit": "deg"},
                },
            },
            "candidateId": {"type": "string", "required": False, "description": "Alternative to full primitives: failed-candidate ID scoped to (projectId, sessionId) to patch and retry."},
            "primitivePatches": {"type": "array", "required": False, "description": "Patch entries [{index?:int,name?:str,set?:obj,merge?:obj}] applied to the failed candidate. When both index and name are given, they must match."},
            "removePrimitives": {"type": "array", "required": False, "description": "Primitive names or indices to remove from the failed candidate."},
            "addPrimitives": {"type": "array", "required": False, "description": "New primitive objects appended to the failed candidate."},
            "qaPage": {"type": "integer", "required": False, "default": 1, "min": 1},
            "qaPageSize": {"type": "integer", "required": False, "default": 10, "min": 1, "max": 50},
        },
        "forbiddenArgs": ["code", "script", "python", "command", "shell", "exec", "eval"],
        "errorCodes": ["FORBIDDEN_ARGUMENT", "SCOPE_CHANGED", "VERSION_CONFLICT", "VERSION_LOCKED", "RECIPE_NOT_FOUND", "BACKEND_NOT_INSTALLED", "QA_OR_PREFLIGHT_FAILED"],
    },
    "material.inspect": {
        "description": "Read draft material slots, PBR/toon parameters, rig/sockets, and meshSource for the active project.",
        "args": {
            "draftId": {"type": "string", "required": True},
            "versionId": {"type": "string", "required": False},
            "materialId": {"type": "string", "required": False},
        },
    },
    "material.patch": {
        "description": "Optimistically patch one material slot using lock-internal version verification and commit boundary checks; creates a new version and supports undo.",
        "args": {
            "draftId": {"type": "string", "required": True},
            "baseVersion": {"type": "string", "required": True, "description": "Must match current draft versionId."},
            "materialId": {"type": "string", "required": False, "default": "primary"},
            "baseColor": {"type": "hex"},
            "metallic": {"type": "number", "min": 0.0, "max": 1.0},
            "roughness": {"type": "number", "min": 0.0, "max": 1.0},
            "normalStrength": {"type": "number", "min": 0.0, "max": 2.0},
            "emissiveColor": {"type": "hex"},
            "emissiveStrength": {"type": "number", "min": 0.0, "max": 10.0},
            "robloxMaterial": {"type": "string"},
            "targetPart": {"type": "string"},
            "shading": {"type": "string", "enum": ["pbr", "toon"]},
            "bands": {"type": "integer", "min": 2, "max": 5},
            "shadowThreshold": {"type": "number", "min": 0.0, "max": 1.0},
            "shadowSoftness": {"type": "number", "min": 0.0, "max": 1.0},
            "shadowTint": {"type": "hex"},
            "rimColor": {"type": "hex"},
            "rimStrength": {"type": "number", "min": 0.0, "max": 2.0},
            "specularStep": {"type": "number", "min": 0.0, "max": 1.0},
            "outline": {
                "type": "object",
                "fields": {
                    "enabled": {"type": "boolean"},
                    "width": {"type": "number", "min": 0.0, "max": 0.2},
                    "color": {"type": "hex"},
                },
            },
            "lightDirection": {"type": "number[3]"},
            "toonProfile": {"type": "object", "description": "Optional nested toon object merged before validation."},
        },
        "errorCodes": ["VERSION_CONFLICT", "VERSION_LOCKED", "WRONG_PROJECT", "UNOWNED_DRAFT", "SCOPE_CHANGED", "USER_STEER_PENDING"],
    },
}

_CAP_CACHE: dict[str, Any] = {}
_VERSION_PROBE_TIMEOUT_SEC = 10

_CANDIDATE_LOCK = threading.RLock()
_CANDIDATE_STORE: OrderedDict[tuple[str, str, str], dict[str, Any]] = OrderedDict()
_CANDIDATE_MAX_TOTAL = 64
_CANDIDATE_MAX_PER_SESSION = 8
_CANDIDATE_TTL_SEC = 3600.0
_VALIDATION_MAX_ISSUES = 30
_QA_CATEGORY_ORDER = (
    "unapplied_scale",
    "coplanar_overlap",
    "floating_part",
    "degenerate",
    "other",
)


def _candidate_session_key(ctx: dict[str, Any]) -> tuple[str, str]:
    pid = str(ctx.get("projectId") or "").strip()
    sid = str(ctx.get("sessionId") or ctx.get("turnId") or ctx.get("runId") or "default").strip()
    return pid, sid


def _prune_candidates_locked(now_ts: float) -> None:
    expired = [k for k, v in _CANDIDATE_STORE.items() if now_ts - float(v.get("createdAtMono") or 0.0) > _CANDIDATE_TTL_SEC]
    for k in expired:
        _CANDIDATE_STORE.pop(k, None)
    while len(_CANDIDATE_STORE) > _CANDIDATE_MAX_TOTAL:
        _CANDIDATE_STORE.popitem(last=False)


def _geometry_digest(recipe_args: dict[str, Any]) -> str:
    """Canonical digest of geometry-affecting recipe fields (primitives, operations, backend)."""
    payload = {
        "backend": str(recipe_args.get("backend") or "").strip().lower(),
        "primitives": recipe_args.get("primitives") or [],
        "operations": recipe_args.get("operations") or [],
    }
    return digest(payload)


def _save_failed_candidate(
    ctx: dict[str, Any],
    *,
    recipe_args: dict[str, Any],
    stage: str,
    validation: dict[str, Any] | None = None,
    qa_summary: dict[str, Any] | None = None,
    existing_candidate_id: str = "",
    qa_failed: bool | None = None,
    qa_required: bool = False,
    prior_revision: int = 0,
) -> tuple[str, int]:
    pid, sid = _candidate_session_key(ctx)
    if not pid:
        return "", 0
    now_ts = time.monotonic()
    cid = str(existing_candidate_id or "").strip() or f"mcand_{uuid.uuid4().hex[:10]}"
    geom_digest = _geometry_digest(recipe_args)
    with _CANDIDATE_LOCK:
        _prune_candidates_locked(now_ts)
        key = (pid, sid, cid)
        prev = _CANDIDATE_STORE.get(key)
        rev = max(prior_revision, int((prev or {}).get("candidateRevision") or 0)) + 1
        eff_qa_failed = bool(qa_failed) if qa_failed is not None else bool((prev or {}).get("qaFailed", False))
        eff_qa_required = bool(qa_required or eff_qa_failed or (prev or {}).get("qaRequired", False))
        record = {
            "candidateId": cid,
            "candidateRevision": rev,
            "projectId": pid,
            "sessionId": sid,
            "stage": stage,
            "recipe": copy.deepcopy(recipe_args),
            "validation": copy.deepcopy(validation),
            "qa": copy.deepcopy(qa_summary),
            "qaFailed": eff_qa_failed,
            "qaRequired": eff_qa_required,
            "geometryDigest": geom_digest,
            "createdAt": _now_iso(),
            "createdAtMono": now_ts,
        }
        if key in _CANDIDATE_STORE:
            _CANDIDATE_STORE.move_to_end(key)
        _CANDIDATE_STORE[key] = record
        # Enforce per-(projectId, sessionId) LRU cap.
        session_keys = [k for k in _CANDIDATE_STORE if k[0] == pid and k[1] == sid]
        while len(session_keys) > _CANDIDATE_MAX_PER_SESSION:
            old_k = session_keys.pop(0)
            _CANDIDATE_STORE.pop(old_k, None)
    return cid, rev


def _load_failed_candidate(ctx: dict[str, Any], candidate_id: str) -> dict[str, Any] | None:
    pid, sid = _candidate_session_key(ctx)
    cid = str(candidate_id or "").strip()
    if not pid or not cid:
        return None
    now_ts = time.monotonic()
    with _CANDIDATE_LOCK:
        _prune_candidates_locked(now_ts)
        key = (pid, sid, cid)
        rec = _CANDIDATE_STORE.get(key)
        if rec is None:
            return None
        _CANDIDATE_STORE.move_to_end(key)
        return copy.deepcopy(rec)


def _delete_failed_candidate(ctx: dict[str, Any], candidate_id: str) -> None:
    pid, sid = _candidate_session_key(ctx)
    cid = str(candidate_id or "").strip()
    if not pid or not cid:
        return
    with _CANDIDATE_LOCK:
        _CANDIDATE_STORE.pop((pid, sid, cid), None)


def _apply_candidate_patches(
    base_recipe: dict[str, Any],
    args: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Merge partial patches onto a failed candidate recipe; returns (merged_args, patch_issues)."""
    merged = copy.deepcopy(base_recipe)
    issues: list[dict[str, Any]] = []
    for key in ("backend", "title", "category", "previewSize", "runQa", "tags", "toonProfile", "operations"):
        if key in args and args[key] is not None:
            merged[key] = copy.deepcopy(args[key])
    if "name" in args and args["name"] is not None and "title" not in args:
        merged["title"] = copy.deepcopy(args["name"])
    if "primitives" in args and args["primitives"] is not None:
        merged["primitives"] = copy.deepcopy(args["primitives"])
        return merged, issues

    prims = merged.get("primitives")
    if not isinstance(prims, list):
        prims = []
    else:
        prims = copy.deepcopy(prims)

    def _find_idx(entry: Any) -> int | None:
        if isinstance(entry, int) and not isinstance(entry, bool):
            return entry if 0 <= entry < len(prims) else None
        if isinstance(entry, str):
            target_s = entry.strip()
            for i, p in enumerate(prims):
                if isinstance(p, dict) and str(p.get("name") or "").strip() == target_s:
                    return i
        return None

    patches = args.get("primitivePatches")
    if patches is not None:
        if not isinstance(patches, list):
            issues.append({
                "partIndex": None,
                "partName": "",
                "field": "primitivePatches",
                "actual": type(patches).__name__,
                "message": "primitivePatches must be an array",
            })
        else:
            for pi, patch in enumerate(patches):
                if not isinstance(patch, dict):
                    issues.append({
                        "partIndex": None,
                        "partName": "",
                        "field": f"primitivePatches[{pi}]",
                        "actual": type(patch).__name__,
                        "message": f"primitivePatches[{pi}] must be an object",
                    })
                    continue
                has_idx = "index" in patch and patch["index"] is not None
                has_name = bool(str(patch.get("name") or "").strip())
                req_name = str(patch.get("name") or "").strip()
                target_idx: int | None = None
                if has_idx:
                    raw_idx = patch["index"]
                    if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) and 0 <= raw_idx < len(prims):
                        target_idx = raw_idx
                        if has_name:
                            actual_obj = prims[target_idx] if isinstance(prims[target_idx], dict) else {}
                            actual_name = str(actual_obj.get("name") or "").strip()
                            if actual_name != req_name:
                                issues.append({
                                    "code": "INDEX_NAME_MISMATCH",
                                    "partIndex": target_idx,
                                    "partName": req_name,
                                    "index": target_idx,
                                    "requestedName": req_name,
                                    "actualName": actual_name,
                                    "field": f"primitivePatches[{pi}]",
                                    "actual": {"index": target_idx, "name": req_name},
                                    "message": (
                                        f"primitivePatches[{pi}] index/name mismatch: index {target_idx} "
                                        f"is '{actual_name}', not '{req_name}'"
                                    ),
                                })
                                continue
                elif has_name:
                    target_idx = _find_idx(req_name)
                if target_idx is None:
                    issues.append({
                        "partIndex": patch.get("index"),
                        "partName": req_name,
                        "field": f"primitivePatches[{pi}]",
                        "actual": patch.get("index") if has_idx else patch.get("name"),
                        "message": f"primitivePatches[{pi}] target not found in candidate primitives",
                    })
                    continue
                if not isinstance(prims[target_idx], dict):
                    prims[target_idx] = {}
                target_obj = prims[target_idx]
                updates = patch.get("set") if isinstance(patch.get("set"), dict) else None
                merges = patch.get("merge") if isinstance(patch.get("merge"), dict) else None
                if updates is None and merges is None:
                    inline_updates = {k: v for k, v in patch.items() if k not in ("index", "name")}
                    target_obj.update(copy.deepcopy(inline_updates))
                else:
                    if updates:
                        target_obj.update(copy.deepcopy(updates))
                    if merges:
                        target_obj.update(copy.deepcopy(merges))

    removals = args.get("removePrimitives")
    if removals is not None:
        if not isinstance(removals, list):
            issues.append({
                "partIndex": None,
                "partName": "",
                "field": "removePrimitives",
                "actual": type(removals).__name__,
                "message": "removePrimitives must be an array",
            })
        else:
            drop_indices: set[int] = set()
            for ri, rem in enumerate(removals):
                idx_hit = _find_idx(rem)
                if idx_hit is None:
                    issues.append({
                        "partIndex": rem if isinstance(rem, int) else None,
                        "partName": rem if isinstance(rem, str) else "",
                        "field": f"removePrimitives[{ri}]",
                        "actual": rem,
                        "message": f"removePrimitives[{ri}] target not found",
                    })
                else:
                    drop_indices.add(idx_hit)
            if drop_indices:
                prims = [p for i, p in enumerate(prims) if i not in drop_indices]

    additions = args.get("addPrimitives")
    if additions is not None:
        if not isinstance(additions, list):
            issues.append({
                "partIndex": None,
                "partName": "",
                "field": "addPrimitives",
                "actual": type(additions).__name__,
                "message": "addPrimitives must be an array",
            })
        else:
            prims.extend(copy.deepcopy(additions))

    merged["primitives"] = prims
    # Atomic rejection: if any patch entry errored (e.g. INDEX_NAME_MISMATCH), roll back to untouched base recipe!
    if issues:
        return copy.deepcopy(base_recipe), issues
    return merged, issues


def _classify_qa_error(msg: str) -> str:
    low = str(msg or "").lower()
    if "unapplied scale" in low or "non-uniform scale" in low or "scale=" in low or "缩放" in low:
        return "unapplied_scale"
    if "z-fighting" in low or "coplanar" in low or "共面" in low:
        return "coplanar_overlap"
    if "floating" in low or "detached" in low or "悬空" in low or "分离" in low:
        return "floating_part"
    if "degenerate" in low or "zero-area" in low or "zero area" in low or "退化" in low:
        return "degenerate"
    return "other"


def _build_qa_category_summary(
    raw_errors: list[Any],
    raw_warnings: list[Any],
    *,
    page: int = 1,
    page_size: int = 10,
) -> dict[str, Any]:
    errs = [str(x)[:260] for x in (raw_errors or [])]
    warns = [str(x)[:260] for x in (raw_warnings or [])]
    grouped: dict[str, list[str]] = {}
    for msg in errs:
        cat = _classify_qa_error(msg)
        grouped.setdefault(cat, []).append(msg)
    categories: dict[str, dict[str, Any]] = {}
    for cat in _QA_CATEGORY_ORDER:
        items = grouped.get(cat)
        if items:
            categories[cat] = {
                "count": len(items),
                "representatives": items[:3],
            }
    for cat, items in grouped.items():
        if cat not in categories:
            categories[cat] = {
                "count": len(items),
                "representatives": items[:3],
            }
    # Round-robin across categories so page 1 always exposes diverse error classes (not 10x identical scale errors).
    diverse: list[str] = []
    max_len = max((len(v) for v in grouped.values()), default=0)
    ordered_cats = [c for c in _QA_CATEGORY_ORDER if c in grouped] + [c for c in grouped if c not in _QA_CATEGORY_ORDER]
    for idx in range(max_len):
        for cat in ordered_cats:
            bucket = grouped[cat]
            if idx < len(bucket):
                diverse.append(bucket[idx])
    p_size = max(1, min(50, int(page_size)))
    p_num = max(1, int(page))
    start = (p_num - 1) * p_size
    page_items = diverse[start : start + p_size]
    total_pages = (len(diverse) + p_size - 1) // p_size if diverse else 1
    return {
        "errorCount": len(errs),
        "warningCount": len(warns),
        "categories": categories,
        "errors": page_items,
        "warnings": warns[:10],
        "page": p_num,
        "pageSize": p_size,
        "totalPages": total_pages,
        "hasMore": start + len(page_items) < len(diverse),
    }


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _err(
    code: str,
    message: str,
    *,
    stage: str = "",
    data: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = dict(data or {})
    payload.setdefault("ok", False)
    payload.setdefault("code", code)
    payload.setdefault("errorCode", code)
    payload.setdefault("error", message)
    if stage:
        payload.setdefault("stage", stage)
    out: dict[str, Any] = {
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
    if extra:
        out.update(extra)
    return out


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


def _finite_float(val: Any, field: str, lo: float | None = None, hi: float | None = None) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{field} must be a finite number")
    num = float(val)
    if not math.isfinite(num):
        raise ValueError(f"{field} must be finite")
    if lo is not None and num < lo:
        raise ValueError(f"{field} must be >= {lo}")
    if hi is not None and num > hi:
        raise ValueError(f"{field} must be <= {hi}")
    return num


def _hex_color(val: Any, field: str) -> str:
    txt = str(val or "").strip()
    if not _HEX_COLOR_RE.match(txt):
        raise ValueError(f"{field} must be a #RRGGBB hex color")
    return txt.lower()


def _vec3(
    val: Any,
    field: str,
    *,
    lo: float = -1000.0,
    hi: float = 1000.0,
    positive: bool = False,
    non_zero: bool = False,
) -> list[float]:
    if not isinstance(val, (list, tuple)) or len(val) != 3:
        raise ValueError(f"{field} must be a 3-element numeric array")
    out = [_finite_float(val[i], f"{field}[{i}]", lo, hi) for i in range(3)]
    if positive and any(v <= 0.0 for v in out):
        raise ValueError(f"{field} entries must be > 0")
    if non_zero and math.sqrt(sum(v * v for v in out)) < 1e-6:
        raise ValueError(f"{field} cannot be zero vector")
    return [round(v, 5) for v in out]


def _sanitize_ident(raw: Any, fallback: str) -> str:
    cleaned = _SAFE_IDENT_RE.sub("_", str(raw or "").strip())
    cleaned = cleaned.strip("_")
    if not cleaned:
        cleaned = fallback
    if cleaned[0].isdigit():
        cleaned = f"p_{cleaned}"
    if cleaned.lower() in _SCULTA_RESERVED:
        cleaned = f"p_{cleaned}"
    return cleaned[:48]


def _hex_to_rgb01(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.lstrip("#")
    return (
        round(int(h[0:2], 16) / 255.0, 4),
        round(int(h[2:4], 16) / 255.0, 4),
        round(int(h[4:6], 16) / 255.0, 4),
    )


def _store(ctx: dict[str, Any]) -> AssetWorkbenchManager:
    data_dir = ctx.get("dataDir")
    if not data_dir:
        raise ValueError("Host dataDir is required for asset workbench access.")
    return workbench_service(AssetWorkbenchManager, data_dir)


def _check_commit_boundary(ctx: dict[str, Any], stage: str) -> dict[str, Any] | None:
    """Enforce host commit boundary, cancelToken, steeringSeq, selection, and context_ok right before mutation."""
    abort = tasks.check_task_guard(
        ctx,
        stage=stage,
        initial_steering_seq=ctx.get("_initialSteeringSeq"),
        initial_selection=ctx.get("_initialSelection", tasks._UNSET),
    )
    if abort is not None:
        code = str(abort.get("code") or "SCOPE_CHANGED").upper()
        status = str(abort.get("status") or "stale_target")
        msg = str(abort.get("summary") or "提交边界校验未通过，已放弃本次写入。")
        extra_flags = {
            "status": status,
            "mutated": False,
            "verified": False,
            "localSaved": False,
            "draftSaved": False,
            "previewRendered": False,
            "canvasRendered": False,
            "canvasVisible": False,
            "studioApplied": False,
        }
        data_flags = {"code": code, "status": status}
        if code == "USER_STEER_PENDING":
            extra_flags["interruptedBySteer"] = True
            extra_flags["canReinitFromStep0"] = True
            data_flags["interruptedBySteer"] = True
            data_flags["canReinitFromStep0"] = True
        return _err(
            code,
            msg,
            stage=stage,
            data=data_flags,
            extra=extra_flags,
        )
    return None


def _encode_undo_token(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return "meshundo:" + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_undo_token(token: Any) -> dict[str, Any]:
    if not isinstance(token, str) or not token.startswith("meshundo:"):
        raise ValueError("无效的网格/材质撤销凭据。")
    body = token[len("meshundo:") :]
    pad = "=" * ((4 - len(body) % 4) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode((body + pad).encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise ValueError("网格/材质撤销凭据已损坏。") from exc
    if not isinstance(data, dict) or data.get("kind") not in ("mesh_generate", "mesh_generate_version", "material_patch"):
        raise ValueError("不支持的网格/材质撤销类型。")
    return data


async def _emit_model_frame_with_ack(
    ctx: dict[str, Any],
    *,
    draft_id: str,
    version_id: str,
    title: str,
    parts: list[dict[str, Any]],
    toon_profile: dict[str, Any] | None,
    materials: dict[str, dict[str, Any]],
    delivery_mode: str = "atomic_final",
) -> bool:
    """Emit compliant step=0 init (if not yet initialized) + step=1 model_frame; return True ONLY on verified ACK.

    Unified reads canonical camelCase `modelFrames` with backward-compatible `model_frames` fallback,
    respects GAMECRAFT_OPT_REALTIME_CANVAS=0, separates contentDigest / draftVersion / renderRevision,
    cleans up pending waiters on error/timeout, and refuses late frames after cancel/steering.
    """
    if not resolve_model_frames_enabled(ctx):
        return False
    emit = ctx.get("emit")
    if not callable(emit):
        return False
    if _check_commit_boundary(ctx, "mesh.model_frame") is not None:
        return False

    eff_mode = resolve_delivery_mode(delivery_mode or ctx.get("deliveryMode"), batch_count=1)
    pending = ctx.setdefault("_pendingModelFrames", {})
    acked_keys = ctx.setdefault("_ackedModelFrameKeys", set())
    strict_ack = bool(ctx.get("strictFrameAck"))
    base_render_rev = str(
        ctx.get("_frameRevision")
        or (ctx.get("modelContext") or {}).get("revision")
        or ""
    )

    async def _send_and_validate(ev: dict[str, Any], expected_base: str, expected_step: int) -> tuple[bool, str, dict[str, Any]]:
        fid = ev["frameId"]
        pending[fid] = {"step": ev["step"], "callId": ev["callId"], "draftId": ev["draftId"]}
        try:
            ack = await emit(ev)
        except Exception:
            return False, "EMIT_ERROR_OR_TIMEOUT", {}
        finally:
            pending.pop(fid, None)
        # Late frame guard: never accept ACK or revive state if cancelled/steered/scope drifted!
        if _check_commit_boundary(ctx, "mesh.model_frame_ack") is not None:
            return False, "LATE_FRAME_REJECTED", {}
        return validate_model_frame_ack(
            ev,
            ack,
            base_render_revision=expected_base,
            expected_step=expected_step,
            strict=strict_ack,
            acked_keys=acked_keys,
        )

    init_state_map = ctx.setdefault("_meshStep0Acked", {})
    init_key = (str(ctx.get("turnId") or ctx.get("runId") or ""), str(ctx.get("callId") or ""), draft_id)
    render_rev_after_step0 = base_render_rev
    if not init_state_map.get(init_key):
        step0_event = build_model_frame_event(
            ctx,
            step=0,
            title=title,
            parts=[],
            editing=False,
            base_render_revision=base_render_rev,
            draft_id=draft_id,
            draft_version=version_id,
            delivery_mode=eff_mode,
            label="创建模型",
        )
        ok0, reason0, info0 = await _send_and_validate(step0_event, base_render_rev, 0)
        if not ok0:
            ctx["_lastMeshFrameError"] = reason0
            ctx["canvasVisible"] = False
            ctx["canvasRendered"] = False
            ctx["previewRendered"] = False
            ctx["_previewFrameAcked"] = False
            return False
        render_rev_after_step0 = str(info0.get("renderRevision") or base_render_rev)
        init_state_map[init_key] = True
        ctx["_frameRevision"] = render_rev_after_step0

    step1_event = build_model_frame_event(
        ctx,
        step=1,
        title=title,
        parts=copy.deepcopy(parts),
        editing=False,
        base_render_revision=render_rev_after_step0,
        draft_id=draft_id,
        draft_version=version_id,
        delivery_mode=eff_mode,
        label="创建模型",
        materials=materials,
        toon_profile=toon_profile,
    )
    ok1, reason1, info1 = await _send_and_validate(step1_event, render_rev_after_step0, 1)
    if not ok1:
        ctx["_lastMeshFrameError"] = reason1
        ctx["canvasVisible"] = False
        ctx["canvasRendered"] = False
        ctx["previewRendered"] = False
        ctx["_previewFrameAcked"] = False
        return False

    ctx["_lastMeshFrameError"] = ""
    if info1.get("renderRevision"):
        ctx["_frameRevision"] = info1["renderRevision"]
    ctx["_previewFrameAcked"] = True
    ctx["canvasRendered"] = True
    ctx["previewRendered"] = True
    ctx["_modelStep"] = max(int(ctx.get("_modelStep") or 0), 1)
    ctx["lastDeliveryMode"] = eff_mode
    timing = ctx.setdefault("timing", {})
    if "firstPreviewAckMonotonic" not in timing:
        timing["firstPreviewAckMonotonic"] = time.monotonic()
        timing["firstPreviewAckCallId"] = ctx.get("callId")
        timing["firstPreviewAckSeq"] = 1
        timing["firstPreviewDeliveryMode"] = eff_mode
    if info1.get("visible"):
        ctx["canvasVisible"] = True
        if "firstVisibleMonotonic" not in timing:
            timing["firstVisibleMonotonic"] = time.monotonic()
    else:
        ctx["canvasVisible"] = False
    return True


def _resolve_project_scope(
    ctx: dict[str, Any],
    *,
    require_root: bool = False,
) -> tuple[str, Path | None, dict[str, Any] | None]:
    pid = str(ctx.get("projectId") or "").strip()
    if not pid:
        return "", None, _err("SCOPE_CHANGED", "当前未激活工程（缺少 projectId），已拒绝操作。")
    root_raw = ctx.get("projectRoot") or ctx.get("root")
    if not root_raw:
        if require_root:
            return pid, None, _err("SCOPE_CHANGED", "当前工程缺少有效根目录，已拒绝文件系统操作。")
        return pid, None, None
    return pid, Path(str(root_raw)).resolve(), None


def _resolve_safe_project_path(project_root: Path, raw_path: str) -> Path:
    if not isinstance(raw_path, str):
        raise PermissionError("路径参数必须为字符串。")
    if "\x00" in raw_path:
        raise PermissionError("路径包含非法空字节。")
    cleaned = raw_path.strip()
    if not cleaned:
        raise PermissionError("路径不能为空。")
    root_res = project_root.resolve()
    cand = Path(cleaned)
    resolved = cand.resolve() if cand.is_absolute() else (root_res / cand).resolve()
    if resolved == root_res or root_res not in resolved.parents:
        raise PermissionError(f"路径越界（不在当前工程根目录内）：{cleaned}")
    # Double-check relative_to for symlink/drive mismatch edge cases on Windows
    try:
        resolved.relative_to(root_res)
    except ValueError as exc:
        raise PermissionError(f"路径越界（不在当前工程根目录内）：{cleaned}") from exc
    return resolved


def _check_draft_access(
    store: AssetWorkbenchManager,
    draft_id: str,
    active_project_id: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    did = str(draft_id or "").strip()
    if not did:
        return None, _err("INVALID_ARGUMENT", "缺少必填参数 draftId。")
    pid = str(active_project_id or "").strip()
    if not pid:
        return None, _err("SCOPE_CHANGED", "当前未激活工程，禁止访问任何资产草稿。")
    raw_draft = store.get_draft(did)
    if raw_draft is None:
        return None, _err("DRAFT_NOT_FOUND", f"未找到资产草稿：{did}", data={"draftId": did})
    draft_pid = str(raw_draft.get("projectId") or "").strip()
    if not draft_pid:
        return None, _err(
            "UNOWNED_DRAFT",
            f"草稿 {did} 为无归属历史草稿，禁止自动读取或修改，请先通过显式认领流程绑定工程。",
            data={"draftId": did, "activeProjectId": pid},
        )
    if draft_pid != pid:
        return None, _err(
            "WRONG_PROJECT",
            f"草稿 {did} 不属于当前工程，已拒绝跨工程访问。",
            data={"draftId": did, "draftProjectId": draft_pid, "activeProjectId": pid},
        )
    if hasattr(store, "check_draft_project_access"):
        checked, denied = store.check_draft_project_access(did, pid, allow_shared_read=False)
        if denied is not None:
            raw_code = str(denied.get("code") or denied.get("error") or "WRONG_PROJECT").upper()
            return None, _err(
                raw_code,
                str(denied.get("detail") or denied.get("message") or "草稿工程归属校验未通过。"),
                data=dict(denied),
            )
        if checked is not None:
            return checked, None
    return raw_draft, None


def _run_version_probe(cmd: list[str]) -> tuple[bool, str, str]:
    """Read-only binary --version probe run in an isolated temp directory (never touches project files)."""
    kwargs: dict[str, Any] = {
        "cwd": tempfile.gettempdir(),
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": _VERSION_PROBE_TIMEOUT_SEC,
    }
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run([*cmd, "--version"], **kwargs)
    except FileNotFoundError:
        return False, "", "binary_not_found"
    except PermissionError:
        return False, "", "permission_denied"
    except subprocess.TimeoutExpired:
        return False, "", "version_probe_timeout"
    except OSError as exc:
        return False, "", f"os_error:{type(exc).__name__}"
    if proc.returncode != 0:
        return False, "", f"version_exit_{proc.returncode}"
    first_line = ""
    for stream in (proc.stdout or "", proc.stderr or ""):
        for line in stream.splitlines():
            s = line.strip()
            if s:
                first_line = s[:120]
                break
        if first_line:
            break
    return True, first_line, ""


def _probe_capabilities() -> dict[str, Any]:
    """Real read-only capability probe for Blender, Sculta/Forma, and GLB preflight."""
    checked_at = _now_iso()

    # Blender
    blender_info: dict[str, Any] = {
        "installed": False,
        "accessible": False,
        "version": "",
        "meshQaAvailable": False,
        "reasonCode": "",
        "supportedFormats": ["glb", "png"],
    }
    try:
        blender_exe = find_blender_exe()
        blender_info["installed"] = True
        ok_ver, ver, reason = _run_version_probe([blender_exe])
        blender_info["accessible"] = ok_ver
        blender_info["version"] = ver
        blender_info["reasonCode"] = "" if ok_ver else reason
        blender_info["meshQaAvailable"] = bool(ok_ver and find_mesh_qa_script() is not None)
    except FileNotFoundError:
        blender_info["reasonCode"] = "blender_not_installed"
    except Exception as exc:
        blender_info["reasonCode"] = f"blender_probe_error:{type(exc).__name__}"

    # Sculta / Forma
    sculta_info: dict[str, Any] = {
        "installed": False,
        "accessible": False,
        "engine": "",
        "version": "",
        "reasonCode": "",
        "supportedFormats": ["glb", "png"],
    }
    try:
        sculta_cmd, sculta_kind = find_sculta_command()
        sculta_info["installed"] = True
        sculta_info["engine"] = sculta_kind
        ok_ver, ver, reason = _run_version_probe(sculta_cmd)
        sculta_info["accessible"] = ok_ver
        sculta_info["version"] = ver
        sculta_info["reasonCode"] = "" if ok_ver else reason
    except FileNotFoundError:
        sculta_info["reasonCode"] = "sculta_not_installed"
    except Exception as exc:
        sculta_info["reasonCode"] = f"sculta_probe_error:{type(exc).__name__}"

    # Built-in zero-dependency GLB preflight
    glb_info: dict[str, Any] = {
        "installed": True,
        "accessible": True,
        "version": SCHEMA_VERSION,
        "reasonCode": "",
        "supportedFormats": ["glb"],
    }

    supported_backends: list[str] = []
    if sculta_info["installed"] and sculta_info["accessible"]:
        supported_backends.append("sculta")
    if blender_info["installed"] and blender_info["accessible"]:
        supported_backends.append("blender")

    any_backend = bool(supported_backends)
    reason_code = ""
    if not any_backend:
        reason_code = "no_mesh_backend_available"

    return {
        "ok": True,
        "installed": any_backend,
        "accessible": any_backend,
        "version": {
            "blender": blender_info["version"],
            "sculta": sculta_info["version"],
            "glbPreflight": glb_info["version"],
        },
        "supportedBackends": supported_backends,
        "supportedFormats": ["glb", "png"] if supported_backends else ["glb"],
        "supportedPrimitives": {
            "blender": sorted(_BLENDER_PRIMITIVES),
            "sculta": sorted(_SCULTA_PRIMITIVES),
        },
        "supportedOperations": {
            "blender": sorted(_BLENDER_OPS),
            "sculta": sorted(_SCULTA_OPS),
        },
        "toonProfileSupported": True,
        "arbitraryScriptExecution": False,
        "reasonCode": reason_code,
        "lastCheckedAt": checked_at,
        "backends": {
            "blender": blender_info,
            "sculta": sculta_info,
            "glbPreflight": glb_info,
        },
    }


def _extract_glb_structure(path: Path) -> dict[str, Any]:
    gltf, err = _parse_glb_json(path)
    if err or not isinstance(gltf, dict):
        return {
            "meshNames": [],
            "materialNames": [],
            "nodeNames": [],
            "hasSkins": False,
            "hasMorphTargets": False,
            "extensionsUsed": [],
        }
    meshes = gltf.get("meshes") or []
    mats = gltf.get("materials") or []
    nodes = gltf.get("nodes") or []
    mesh_names = [str(m.get("name") or f"Mesh_{i}") for i, m in enumerate(meshes[:64]) if isinstance(m, dict)]
    mat_names = [str(m.get("name") or f"Material_{i}") for i, m in enumerate(mats[:64]) if isinstance(m, dict)]
    node_names = [str(n.get("name") or f"Node_{i}") for i, n in enumerate(nodes[:64]) if isinstance(n, dict)]
    has_skins = bool(gltf.get("skins")) or any(isinstance(n, dict) and n.get("skin") is not None for n in nodes)
    has_morph = any(
        isinstance(p, dict) and bool(p.get("targets"))
        for m in meshes
        if isinstance(m, dict)
        for p in (m.get("primitives") or [])
    )
    exts = [str(x) for x in (gltf.get("extensionsUsed") or [])[:32] if isinstance(x, str)]
    return {
        "meshNames": mesh_names,
        "materialNames": mat_names,
        "nodeNames": node_names,
        "hasSkins": has_skins,
        "hasMorphTargets": has_morph,
        "extensionsUsed": exts,
    }


def _normalize_outline(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {"enabled": False, "width": 0.0, "color": "#1a1a24"}
    if not isinstance(raw, dict):
        raise ValueError("outline must be an object")
    extra = sorted(set(raw.keys()) - _OUTLINE_ALLOWED_KEYS)
    if extra:
        raise ValueError(f"Unsupported outline fields: {extra}")
    enabled = bool(raw.get("enabled", False))
    width = _finite_float(raw.get("width", 0.02 if enabled else 0.0), "outline.width", 0.0, 0.2)
    color = _hex_color(raw.get("color", "#1a1a24"), "outline.color")
    return {"enabled": enabled, "width": round(width, 4), "color": color}


def _normalize_toon_profile(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("toonProfile must be an object")
    extra = sorted(set(raw.keys()) - _TOON_ALLOWED_KEYS)
    if extra:
        raise ValueError(f"Unsupported toonProfile fields: {extra}")
    shading = str(raw.get("shading") or "toon").strip().lower()
    if shading not in ("pbr", "toon"):
        raise ValueError("toonProfile.shading must be 'pbr' or 'toon'")
    raw_bands = raw.get("bands", 3)
    if isinstance(raw_bands, bool) or not isinstance(raw_bands, (int, float)):
        raise ValueError("toonProfile.bands must be an integer between 2 and 5")
    bands = int(raw_bands)
    if bands != float(raw_bands) or bands < 2 or bands > 5:
        raise ValueError("toonProfile.bands must be an integer between 2 and 5")
    shadow_threshold = _finite_float(raw.get("shadowThreshold", 0.45), "toonProfile.shadowThreshold", 0.0, 1.0)
    shadow_softness = _finite_float(raw.get("shadowSoftness", 0.06), "toonProfile.shadowSoftness", 0.0, 1.0)
    shadow_tint = _hex_color(raw.get("shadowTint", "#3a3e66"), "toonProfile.shadowTint")
    rim_color = _hex_color(raw.get("rimColor", "#ffffff"), "toonProfile.rimColor")
    rim_strength = _finite_float(raw.get("rimStrength", 0.35), "toonProfile.rimStrength", 0.0, 2.0)
    specular_step = _finite_float(raw.get("specularStep", 0.7), "toonProfile.specularStep", 0.0, 1.0)
    outline = _normalize_outline(raw.get("outline"))
    light_dir = (
        _vec3(raw.get("lightDirection"), "toonProfile.lightDirection", lo=-100.0, hi=100.0, non_zero=True)
        if "lightDirection" in raw and raw.get("lightDirection") is not None
        else [0.6, 0.8, 0.5]
    )
    out: dict[str, Any] = {
        "shading": shading,
        "bands": bands,
        "shadowThreshold": round(shadow_threshold, 4),
        "shadowSoftness": round(shadow_softness, 4),
        "shadowTint": shadow_tint,
        "rimColor": rim_color,
        "rimStrength": round(rim_strength, 4),
        "specularStep": round(specular_step, 4),
        "outline": outline,
        "lightDirection": light_dir,
    }
    if "lightAzimuth" in raw and raw.get("lightAzimuth") is not None:
        out["lightAzimuth"] = round(_finite_float(raw["lightAzimuth"], "toonProfile.lightAzimuth", -360.0, 360.0), 3)
    if "lightElevation" in raw and raw.get("lightElevation") is not None:
        out["lightElevation"] = round(_finite_float(raw["lightElevation"], "toonProfile.lightElevation", -90.0, 90.0), 3)
    return out


def _normalize_primitives_collect(
    raw: Any,
    backend: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate all primitives in one pass and collect structured per-field issues."""
    issues: list[dict[str, Any]] = []
    if not isinstance(raw, list) or not raw:
        issues.append({
            "partIndex": None,
            "partName": "",
            "field": "primitives",
            "actual": None if not isinstance(raw, list) else 0,
            "minimum": 1,
            "message": "primitives must be a non-empty array",
        })
        return [], issues
    if len(raw) > 64:
        issues.append({
            "partIndex": None,
            "partName": "",
            "field": "primitives",
            "actual": len(raw),
            "maximum": 64,
            "message": "primitives count exceeds limit (64)",
        })
        return [], issues

    allowed_shapes = _BLENDER_PRIMITIVES if backend == "blender" else _SCULTA_PRIMITIVES
    seen_names: set[str] = set()
    normalized: list[dict[str, Any]] = []

    def _add_issue(
        idx: int,
        pname: str,
        field: str,
        actual: Any,
        message: str,
        *,
        minimum: float | None = None,
        maximum: float | None = None,
    ) -> None:
        item: dict[str, Any] = {
            "partIndex": idx,
            "partName": pname,
            "field": field,
            "actual": actual,
            "message": message,
        }
        if minimum is not None:
            item["minimum"] = minimum
        if maximum is not None:
            item["maximum"] = maximum
        issues.append(item)

    def _check_float(
        idx: int,
        pname: str,
        field_name: str,
        val: Any,
        lo: float,
        hi: float,
        default: float,
    ) -> float:
        full_field = f"primitives[{idx}].{field_name}"
        try:
            return _finite_float(val, full_field, lo, hi)
        except ValueError as exc:
            _add_issue(idx, pname, full_field, val, str(exc), minimum=lo, maximum=hi)
            return default

    def _check_vec3(
        idx: int,
        pname: str,
        field_name: str,
        val: Any,
        lo: float,
        hi: float,
        default: list[float],
        *,
        positive: bool = False,
    ) -> list[float]:
        full_field = f"primitives[{idx}].{field_name}"
        if not isinstance(val, (list, tuple)) or len(val) != 3:
            _add_issue(idx, pname, full_field, val, f"{full_field} must be a 3-element numeric array")
            return list(default)
        out = list(default)
        for comp in range(3):
            comp_val = val[comp]
            comp_field = f"{full_field}[{comp}]"
            try:
                num = _finite_float(comp_val, comp_field, lo, hi)
                if positive and num <= 0.0:
                    _add_issue(idx, pname, comp_field, comp_val, f"{comp_field} must be > 0", minimum=lo, maximum=hi)
                else:
                    out[comp] = round(num, 5)
            except ValueError as exc:
                _add_issue(idx, pname, comp_field, comp_val, str(exc), minimum=lo, maximum=hi)
        return out

    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            _add_issue(idx, "", f"primitives[{idx}]", item, f"primitives[{idx}] must be an object")
            continue
        pname = _sanitize_ident(item.get("name"), f"part_{idx + 1}")
        bad_keys = sorted(set(item.keys()) - _PRIMITIVE_ALLOWED_KEYS)
        if bad_keys:
            _add_issue(
                idx,
                pname,
                f"primitives[{idx}]",
                bad_keys,
                f"Unsupported primitive keys in primitives[{idx}]: {bad_keys}",
            )
        shape = str(item.get("type") or item.get("shape") or "box").strip().lower()
        if shape not in allowed_shapes:
            _add_issue(
                idx,
                pname,
                f"primitives[{idx}].type",
                shape,
                f"Unsupported primitive '{shape}' for backend '{backend}'. Allowed: {sorted(allowed_shapes)}",
            )
        if pname in seen_names:
            pname = f"{pname}_{idx + 1}"
        seen_names.add(pname)

        pos = _check_vec3(idx, pname, "pos", item.get("pos", [0.0, 0.5, 0.0]), -200.0, 200.0, [0.0, 0.5, 0.0])
        rot = _check_vec3(idx, pname, "rot", item.get("rot", [0.0, 0.0, 0.0]), -62.84, 62.84, [0.0, 0.0, 0.0])
        size = _check_vec3(idx, pname, "size", item.get("size", [1.0, 1.0, 1.0]), 0.01, 200.0, [1.0, 1.0, 1.0], positive=True)

        raw_color = item.get("color", "#c8a97e")
        try:
            color = _hex_color(raw_color, f"primitives[{idx}].color")
        except ValueError as exc:
            _add_issue(idx, pname, f"primitives[{idx}].color", raw_color, str(exc))
            color = "#c8a97e"
        mat_name = _sanitize_ident(item.get("material"), "primary")
        metallic = _check_float(idx, pname, "metallic", item.get("metallic", 0.0), 0.0, 1.0, 0.0)
        roughness = _check_float(idx, pname, "roughness", item.get("roughness", 0.5), 0.0, 1.0, 0.5)
        raw_em_col = item.get("emissiveColor", "#000000")
        try:
            emissive_color = _hex_color(raw_em_col, f"primitives[{idx}].emissiveColor")
        except ValueError as exc:
            _add_issue(idx, pname, f"primitives[{idx}].emissiveColor", raw_em_col, str(exc))
            emissive_color = "#000000"
        emissive_strength = _check_float(idx, pname, "emissiveStrength", item.get("emissiveStrength", 0.0), 0.0, 10.0, 0.0)

        entry: dict[str, Any] = {
            "name": pname,
            "type": shape,
            "pos": pos,
            "size": size,
            "rot": rot,
            "color": color,
            "material": mat_name,
            "metallic": round(metallic, 4),
            "roughness": round(roughness, 4),
            "emissiveColor": emissive_color,
            "emissiveStrength": round(emissive_strength, 4),
        }
        if "radius" in item and item["radius"] is not None:
            entry["radius"] = round(_check_float(idx, pname, "radius", item["radius"], 0.005, 100.0, 0.5), 5)
        if "radiusTop" in item and item["radiusTop"] is not None:
            entry["radiusTop"] = round(_check_float(idx, pname, "radiusTop", item["radiusTop"], 0.0, 100.0, 0.5), 5)
        if "radiusBottom" in item and item["radiusBottom"] is not None:
            entry["radiusBottom"] = round(_check_float(idx, pname, "radiusBottom", item["radiusBottom"], 0.005, 100.0, 0.5), 5)
        if "tubeRadius" in item and item["tubeRadius"] is not None:
            entry["tubeRadius"] = round(_check_float(idx, pname, "tubeRadius", item["tubeRadius"], 0.005, 50.0, 0.1), 5)
        if "height" in item and item["height"] is not None:
            entry["height"] = round(_check_float(idx, pname, "height", item["height"], 0.01, 200.0, 1.0), 5)
        if "segments" in item and item["segments"] is not None:
            raw_seg = item["segments"]
            if isinstance(raw_seg, bool) or not isinstance(raw_seg, (int, float)):
                _add_issue(
                    idx,
                    pname,
                    f"primitives[{idx}].segments",
                    raw_seg,
                    f"primitives[{idx}].segments must be an integer 6..64",
                    minimum=6,
                    maximum=64,
                )
            else:
                segs = int(raw_seg)
                if segs < 6 or segs > 64:
                    _add_issue(
                        idx,
                        pname,
                        f"primitives[{idx}].segments",
                        raw_seg,
                        f"primitives[{idx}].segments must be between 6 and 64",
                        minimum=6,
                        maximum=64,
                    )
                else:
                    entry["segments"] = segs
        normalized.append(entry)
    return normalized, issues


def _normalize_primitives(raw: Any, backend: str) -> list[dict[str, Any]]:
    normalized, issues = _normalize_primitives_collect(raw, backend)
    if issues:
        raise ValueError(issues[0]["message"])
    return normalized


def _normalize_operations(raw: Any, backend: str, valid_names: set[str]) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("operations must be an array")
    if len(raw) > 32:
        raise ValueError("operations count exceeds limit (32)")
    allowed_ops = _BLENDER_OPS if backend == "blender" else _SCULTA_OPS
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"operations[{idx}] must be an object")
        bad_keys = sorted(set(item.keys()) - _OP_ALLOWED_KEYS)
        if bad_keys:
            raise ValueError(f"Unsupported operation keys in operations[{idx}]: {bad_keys}")
        op_name = str(item.get("op") or "").strip().lower()
        if op_name not in allowed_ops:
            raise ValueError(f"Unsupported operation '{op_name}' for backend '{backend}'. Allowed: {sorted(allowed_ops)}")
        target = _sanitize_ident(item.get("target"), "")
        if not target or target not in valid_names:
            raise ValueError(f"operations[{idx}].target must reference a declared primitive name")
        entry: dict[str, Any] = {"op": op_name, "target": target}
        if op_name == "bevel":
            entry["width"] = round(_finite_float(item.get("width", 0.04), f"operations[{idx}].width", 0.001, 5.0), 5)
            segs = int(item.get("segments", 2))
            if segs < 1 or segs > 6:
                raise ValueError(f"operations[{idx}].segments must be 1..6")
            entry["segments"] = segs
            edges = str(item.get("edges") or "all").strip().lower()
            if backend == "sculta" and edges not in _SCULTA_EDGE_SELECTORS:
                raise ValueError(f"operations[{idx}].edges must be one of {sorted(_SCULTA_EDGE_SELECTORS)}")
            entry["edges"] = edges
        elif op_name == "subdivide":
            cuts = int(item.get("cuts", 1))
            if cuts < 1 or cuts > 3:
                raise ValueError(f"operations[{idx}].cuts must be 1..3")
            entry["cuts"] = cuts
        elif op_name == "mirror":
            axis = str(item.get("axis") or "x").strip().lower()
            if axis not in ("x", "y", "z"):
                raise ValueError(f"operations[{idx}].axis must be x, y, or z")
            entry["axis"] = axis
        elif op_name == "smooth_shade":
            entry["angle"] = round(_finite_float(item.get("angle", 35.0), f"operations[{idx}].angle", 1.0, 180.0), 2)
        elif op_name in ("cut", "add", "intersect"):
            other = _sanitize_ident(item.get("other"), "")
            if not other or other not in valid_names or other == target:
                raise ValueError(f"operations[{idx}].other must reference a different declared primitive name")
            entry["other"] = other
        out.append(entry)
    return out


def _build_sculta_script(primitives: list[dict[str, Any]], operations: list[dict[str, Any]]) -> str:
    """Build a strictly parameterized, server-generated Sculta-Pipe script (Z-up)."""
    lines: list[str] = ['units("m")']
    # Track declared primitive names for CSG ops and order dependencies first
    ops_by_target: dict[str, list[dict[str, Any]]] = {}
    deps: dict[str, list[str]] = {}
    for op in operations:
        ops_by_target.setdefault(op["target"], []).append(op)
        if op["op"] in ("cut", "add", "intersect") and op.get("other"):
            deps.setdefault(op["target"], []).append(op["other"])

    prim_map = {p["name"]: p for p in primitives}
    ordered: list[dict[str, Any]] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def _visit(pname: str) -> None:
        if pname in visited:
            return
        if pname in visiting:
            raise ValueError(f"Cyclic CSG operation involving '{pname}'")
        visiting.add(pname)
        for dep in deps.get(pname, []):
            if dep in prim_map:
                _visit(dep)
        visiting.discard(pname)
        visited.add(pname)
        ordered.append(prim_map[pname])

    for p in primitives:
        _visit(p["name"])

    for prim in ordered:
        name = prim["name"]
        shape = prim["type"]
        # Convert GameCraft Y-up (x, y, z) -> Sculta Z-up (x, -z, y)
        px, py, pz = prim["pos"]
        sx_y, sy_y, sz_y = prim["size"]
        rx, ry, rz = prim["rot"]
        at_expr = f"({px:.5f}, {-pz:.5f}, {py:.5f})"
        segs = int(prim.get("segments", 24))
        if shape in ("box", "cube"):
            expr = f"box({sx_y:.5f}, {sz_y:.5f}, {sy_y:.5f}, at={at_expr})"
        elif shape in ("sphere", "ball"):
            rad = float(prim.get("radius", max(sx_y, sy_y, sz_y) * 0.5))
            expr = f"sphere({rad:.5f}, at={at_expr})"
        elif shape == "cylinder":
            rad = float(prim.get("radius", max(sx_y, sz_y) * 0.5))
            hgt = float(prim.get("height", sy_y))
            expr = f"cyl({rad:.5f}, {hgt:.5f}, segs={segs}, at={at_expr})"
        elif shape == "cone":
            r0 = float(prim.get("radiusBottom", prim.get("radius", max(sx_y, sz_y) * 0.5)))
            r1 = float(prim.get("radiusTop", 0.0))
            hgt = float(prim.get("height", sy_y))
            expr = f"cone({r0:.5f}, {r1:.5f}, {hgt:.5f}, at={at_expr})"
        elif shape == "torus":
            maj_r = float(prim.get("radius", max(sx_y, sz_y) * 0.4))
            min_r = float(prim.get("tubeRadius", min(sx_y, sy_y, sz_y) * 0.15))
            expr = f"torus({maj_r:.5f}, {min_r:.5f}, at={at_expr})"
        elif shape == "pipe":
            ro = float(prim.get("radiusBottom", prim.get("radius", max(sx_y, sz_y) * 0.5)))
            ri = float(prim.get("radiusTop", ro * 0.6))
            hgt = float(prim.get("height", sy_y))
            expr = f"pipe({ro:.5f}, {ri:.5f}, {hgt:.5f}, at={at_expr})"
        else:
            raise ValueError(f"Unsupported Sculta primitive: {shape}")

        stages = [f"{name} = {expr}"]
        if any(abs(a) > 1e-5 for a in (rx, ry, rz)):
            stages.append(
                f"rot({math.degrees(rx):.3f}, {-math.degrees(rz):.3f}, {math.degrees(ry):.3f})"
            )
        for op in ops_by_target.get(name, []):
            op_name = op["op"]
            if op_name == "bevel":
                stages.append(f"bevel({op['edges']}, {op['width']:.5f}, segs={op['segments']})")
            elif op_name in ("cut", "add", "intersect"):
                stages.append(f"{op_name}({op['other']})")
        r, g, b = _hex_to_rgb01(prim["color"])
        mat_call = (
            f'mat("{prim["material"]}", color=({r}, {g}, {b}), '
            f'metallic={prim["metallic"]:.4f}, roughness={prim["roughness"]:.4f}'
        )
        if prim["emissiveStrength"] > 0.0:
            er, eg, eb = _hex_to_rgb01(prim["emissiveColor"])
            mat_call += f", emissive=({er}, {eg}, {eb}), emissive_strength={prim['emissiveStrength']:.4f}"
        mat_call += ")"
        stages.append(mat_call)
        lines.append("\n  | ".join(stages))
    return "\n\n".join(lines) + "\n"


def _validate_preview_png(png_path: Path, expected_size: int | None = None) -> tuple[bool, str]:
    """Verify preview.png exists, decodes cleanly as PNG, and matches expected dimensions when specified."""
    if not png_path.is_file():
        return False, "preview.png 不存在"
    try:
        if png_path.stat().st_size <= 0:
            return False, "preview.png 为空文件"
    except OSError as exc:
        return False, f"无法读取 preview.png：{exc}"
    try:
        from PIL import Image

        with Image.open(png_path) as im:
            im.verify()
        with Image.open(png_path) as im2:
            im2.load()
            if str(im2.format or "").upper() != "PNG":
                return False, f"preview.png 格式无效：{im2.format}"
            w, h = im2.size
            if w <= 0 or h <= 0:
                return False, f"preview.png 尺寸无效：{w}x{h}"
            if expected_size is not None and (w != expected_size or h != expected_size):
                return False, f"preview.png 尺寸不匹配（期望 {expected_size}x{expected_size}，实际 {w}x{h}）"
        return True, ""
    except Exception as exc:
        return False, f"preview.png 解码校验失败：{exc}"


def _build_blender_script(
    recipe: dict[str, Any],
    out_glb_path: Path,
    out_png_path: Path | None = None,
    preview_size: int = 512,
    *,
    cpu_only: bool = False,
) -> str:
    """Build a strictly parameterized, server-generated Blender 5.2 script (no user code interpolation)."""
    payload = {
        "primitives": recipe["primitives"],
        "operations": recipe["operations"],
        "toonProfile": recipe.get("toonProfile"),
        "outGlb": str(out_glb_path.resolve()),
        "outPng": str(out_png_path.resolve()) if out_png_path is not None else "",
        "previewSize": max(128, min(1024, int(preview_size))),
        "cpuOnly": bool(cpu_only),
    }
    payload_literal = repr(json.dumps(payload, ensure_ascii=True))
    return f'''# Auto-generated by GameCraft mesh runtime (parameterized recipe; no user Python)
import json
import math
import os
import bpy
import bmesh
from mathutils import Vector

RECIPE = json.loads({payload_literal})

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene

def _hex_to_linear_rgba(hx):
    h = hx.lstrip("#")
    def _s2l(c):
        v = c / 255.0
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    return (_s2l(int(h[0:2], 16)), _s2l(int(h[2:4], 16)), _s2l(int(h[4:6], 16)), 1.0)

def _get_or_create_material(prim, toon):
    mat_name = prim["material"]
    mat = bpy.data.materials.get(mat_name)
    if mat is None:
        mat = bpy.data.materials.new(name=mat_name)
        if getattr(mat, "node_tree", None) is None:
            mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF") if getattr(mat, "node_tree", None) else None
        if bsdf is not None:
            bsdf.inputs["Base Color"].default_value = _hex_to_linear_rgba(prim["color"])
            if "Metallic" in bsdf.inputs:
                bsdf.inputs["Metallic"].default_value = float(prim["metallic"])
            if "Roughness" in bsdf.inputs:
                bsdf.inputs["Roughness"].default_value = float(prim["roughness"])
            if float(prim.get("emissiveStrength", 0.0)) > 0.0:
                if "Emission Color" in bsdf.inputs:
                    bsdf.inputs["Emission Color"].default_value = _hex_to_linear_rgba(prim["emissiveColor"])
                if "Emission Strength" in bsdf.inputs:
                    bsdf.inputs["Emission Strength"].default_value = float(prim["emissiveStrength"])
        if toon:
            mat["gc_toon_shading"] = str(toon.get("shading", "toon"))
            mat["gc_toon_bands"] = int(toon.get("bands", 3))
            mat["gc_toon_shadow_threshold"] = float(toon.get("shadowThreshold", 0.45))
            mat["gc_toon_shadow_softness"] = float(toon.get("shadowSoftness", 0.06))
            mat["gc_toon_shadow_tint"] = str(toon.get("shadowTint", "#3a3e66"))
            mat["gc_toon_rim_color"] = str(toon.get("rimColor", "#ffffff"))
            mat["gc_toon_rim_strength"] = float(toon.get("rimStrength", 0.35))
            mat["gc_toon_specular_step"] = float(toon.get("specularStep", 0.7))
            outline = toon.get("outline") or {{}}
            mat["gc_toon_outline_enabled"] = bool(outline.get("enabled", False))
            mat["gc_toon_outline_width"] = float(outline.get("width", 0.0))
            mat["gc_toon_outline_color"] = str(outline.get("color", "#1a1a24"))
    return mat

def _make_wedge(name):
    bm = bmesh.new()
    v0 = bm.verts.new((-0.5, -0.5, -0.5))
    v1 = bm.verts.new((0.5, -0.5, -0.5))
    v2 = bm.verts.new((0.5, 0.5, -0.5))
    v3 = bm.verts.new((-0.5, 0.5, -0.5))
    v4 = bm.verts.new((-0.5, 0.5, 0.5))
    v5 = bm.verts.new((0.5, 0.5, 0.5))
    bm.faces.new((v0, v3, v2, v1))
    bm.faces.new((v0, v1, v5, v4))
    bm.faces.new((v3, v4, v5, v2))
    bm.faces.new((v0, v4, v3))
    bm.faces.new((v1, v2, v5))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(obj)
    return obj

objects = {{}}
toon = RECIPE.get("toonProfile")

for prim in RECIPE["primitives"]:
    name = prim["name"]
    shape = prim["type"]
    px, py, pz = prim["pos"]
    sx, sy, sz = prim["size"]
    rx, ry, rz = prim["rot"]
    # Convert GameCraft Y-up (x, y, z) -> Blender Z-up (x, -z, y)
    loc = (px, -pz, py)
    segs = int(prim.get("segments", 24))
    if shape in ("box", "cube"):
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=loc)
        obj = bpy.context.active_object
        obj.scale = (sx, sz, sy)
    elif shape in ("sphere", "ball"):
        rad = float(prim.get("radius", max(sx, sy, sz) * 0.5))
        bpy.ops.mesh.primitive_uv_sphere_add(segments=segs, ring_count=max(8, segs // 2), radius=rad, location=loc)
        obj = bpy.context.active_object
    elif shape == "cylinder":
        rad = float(prim.get("radius", max(sx, sz) * 0.5))
        hgt = float(prim.get("height", sy))
        bpy.ops.mesh.primitive_cylinder_add(vertices=segs, radius=rad, depth=hgt, location=loc)
        obj = bpy.context.active_object
    elif shape == "cone":
        r1 = float(prim.get("radiusBottom", prim.get("radius", max(sx, sz) * 0.5)))
        r2 = float(prim.get("radiusTop", 0.0))
        hgt = float(prim.get("height", sy))
        bpy.ops.mesh.primitive_cone_add(vertices=segs, radius1=r1, radius2=r2, depth=hgt, location=loc)
        obj = bpy.context.active_object
    elif shape == "torus":
        maj_r = float(prim.get("radius", max(sx, sz) * 0.4))
        min_r = float(prim.get("tubeRadius", min(sx, sy, sz) * 0.15))
        bpy.ops.mesh.primitive_torus_add(
            major_segments=segs,
            minor_segments=max(8, segs // 2),
            major_radius=maj_r,
            minor_radius=min_r,
            location=loc,
        )
        obj = bpy.context.active_object
    elif shape == "plane":
        bpy.ops.mesh.primitive_plane_add(size=1.0, location=loc)
        obj = bpy.context.active_object
        obj.scale = (sx, sz, 1.0)
    elif shape == "wedge":
        obj = _make_wedge(name)
        obj.location = loc
        obj.scale = (sx, sz, sy)
    else:
        raise ValueError(f"Unsupported shape: {{shape}}")
    obj.name = name
    obj.rotation_euler = (rx, -rz, ry)
    bpy.context.view_layer.update()
    mat = _get_or_create_material(prim, toon)
    if obj.data.materials:
        obj.data.materials[0] = mat
    else:
        obj.data.materials.append(mat)
    objects[name] = obj

bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

for op in RECIPE.get("operations") or []:
    obj = objects.get(op["target"])
    if obj is None:
        continue
    op_name = op["op"]
    if op_name == "bevel":
        mod = obj.modifiers.new(name="GC_Bevel", type="BEVEL")
        mod.width = float(op.get("width", 0.04))
        mod.segments = int(op.get("segments", 2))
        mod.limit_method = "ANGLE"
    elif op_name == "subdivide":
        mod = obj.modifiers.new(name="GC_Subsurf", type="SUBSURF")
        mod.levels = int(op.get("cuts", 1))
        mod.render_levels = int(op.get("cuts", 1))
    elif op_name == "mirror":
        mod = obj.modifiers.new(name="GC_Mirror", type="MIRROR")
        axis = op.get("axis", "x")
        mod.use_axis = (axis == "x", axis == "z", axis == "y")
    elif op_name == "smooth_shade":
        for poly in obj.data.polygons:
            poly.use_smooth = True

bpy.ops.object.select_all(action="SELECT")
bpy.ops.export_scene.gltf(
    filepath=RECIPE["outGlb"],
    export_format="GLB",
    export_yup=True,
    export_apply=True,
    export_materials="EXPORT",
)

if RECIPE.get("outPng"):
    try:
        mesh_objs = [o for o in scene.objects if o.type == "MESH"]
        if mesh_objs:
            pts = [o.matrix_world @ Vector(c) for o in mesh_objs for c in o.bound_box]
            bmin = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
            bmax = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
            center = (bmin + bmax) * 0.5
            ext = bmax - bmin
            radius = max(ext.length * 0.5, 0.5)
        else:
            center = Vector((0.0, 0.0, 0.5))
            radius = 1.0
        cam_data = bpy.data.cameras.new("GC_PreviewCam")
        cam_data.lens = 50.0
        cam_obj = bpy.data.objects.new("GC_PreviewCam", cam_data)
        scene.collection.objects.link(cam_obj)
        scene.camera = cam_obj
        dist = radius * 2.8
        cam_obj.location = center + Vector((dist * 0.72, -dist * 0.85, dist * 0.52))
        cam_obj.rotation_euler = (center - cam_obj.location).to_track_quat("-Z", "Y").to_euler()
        key_data = bpy.data.lights.new("GC_KeySun", type="SUN")
        key_data.energy = 3.2
        key_obj = bpy.data.objects.new("GC_KeySun", key_data)
        scene.collection.objects.link(key_obj)
        key_obj.rotation_euler = (math.radians(48.0), math.radians(15.0), math.radians(32.0))
        fill_data = bpy.data.lights.new("GC_FillSun", type="SUN")
        fill_data.energy = 1.1
        fill_obj = bpy.data.objects.new("GC_FillSun", fill_data)
        scene.collection.objects.link(fill_obj)
        fill_obj.rotation_euler = (math.radians(65.0), math.radians(-20.0), math.radians(-140.0))
        world = bpy.data.worlds.new("GC_PreviewWorld")
        if getattr(world, "node_tree", None) is None:
            world.use_nodes = True
        bg = world.node_tree.nodes.get("Background") if getattr(world, "node_tree", None) else None
        if bg is not None:
            bg.inputs["Color"].default_value = (0.14, 0.16, 0.2, 1.0)
            bg.inputs["Strength"].default_value = 0.75
        scene.world = world
        # Prefer headless-safe CPU Cycles directly (Blender 5.2 static enum_items omits dynamic Cycles)
        engine_candidates = ("CYCLES", "BLENDER_WORKBENCH") if RECIPE.get("cpuOnly") else ("CYCLES", "BLENDER_WORKBENCH", "BLENDER_EEVEE", "BLENDER_EEVEE_NEXT")
        selected_engine = ""
        for eng in engine_candidates:
            try:
                scene.render.engine = eng
                selected_engine = eng
                break
            except Exception:
                continue
        if selected_engine == "CYCLES" and hasattr(scene, "cycles"):
            scene.cycles.device = "CPU"
            scene.cycles.samples = 8
            if hasattr(scene.cycles, "use_denoising"):
                scene.cycles.use_denoising = False
            if hasattr(scene.cycles, "use_adaptive_sampling"):
                scene.cycles.use_adaptive_sampling = False
            if hasattr(scene.cycles, "max_bounces"):
                scene.cycles.max_bounces = 4
        psize = int(RECIPE.get("previewSize") or 512)
        scene.render.resolution_x = psize
        scene.render.resolution_y = psize
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = "PNG"
        scene.render.filepath = RECIPE["outPng"]
        bpy.ops.render.render(write_still=True)
    except Exception:
        if RECIPE.get("outPng") and os.path.exists(RECIPE["outPng"]):
            try:
                os.remove(RECIPE["outPng"])
            except OSError:
                pass
        raise
'''


def _build_draft_parts(
    primitives: list[dict[str, Any]],
    toon_profile: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for prim in primitives:
        shape = prim["type"]
        if shape == "cube":
            wb_shape = "block"
        elif shape in ("box", "wedge", "cylinder", "cone"):
            wb_shape = "block" if shape == "box" else shape
        elif shape in ("sphere", "ball"):
            wb_shape = "ball"
        else:
            wb_shape = "block"
        part: dict[str, Any] = {
            "name": prim["name"],
            "shape": wb_shape,
            "pos": list(prim["pos"]),
            "size": list(prim["size"]),
            "rot": list(prim["rot"]),
            "color": prim["color"],
            "material": prim["material"],
            "roughness": prim["roughness"],
            "metallic": prim["metallic"],
            "sourceShape": shape,
        }
        if toon_profile is not None:
            part["toonProfile"] = copy.deepcopy(toon_profile)
        parts.append(part)
    return parts


def _build_materials_map(
    primitives: list[dict[str, Any]],
    toon_profile: dict[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    mats: dict[str, dict[str, Any]] = {}
    for prim in primitives:
        mid = prim["material"]
        if mid in mats:
            continue
        entry: dict[str, Any] = {
            "materialId": mid,
            "baseColor": prim["color"],
            "metallic": prim["metallic"],
            "roughness": prim["roughness"],
            "normalStrength": 0.3,
            "emissiveColor": prim["emissiveColor"],
            "emissiveStrength": prim["emissiveStrength"],
            "robloxMaterial": "SmoothPlastic",
        }
        if toon_profile is not None:
            entry.update(copy.deepcopy(toon_profile))
        mats[mid] = entry
    return mats


def _compute_bounds_dims(primitives: list[dict[str, Any]]) -> list[float]:
    bmin = [math.inf, math.inf, math.inf]
    bmax = [-math.inf, -math.inf, -math.inf]
    for prim in primitives:
        px, py, pz = prim["pos"]
        sx, sy, sz = prim["size"]
        for k, (p, s) in enumerate(((px, sx), (py, sy), (pz, sz))):
            bmin[k] = min(bmin[k], p - s * 0.5)
            bmax[k] = max(bmax[k], p + s * 0.5)
    dims = [max(0.1, round(bmax[k] - bmin[k], 4)) for k in range(3)]
    return dims


def _persist_draft_mesh_meta(
    store: AssetWorkbenchManager,
    draft_id: str,
    *,
    mesh_source: dict[str, Any],
    toon_profile: dict[str, Any] | None,
    materials: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Atomically attach meshSource, toonProfile, and initial material slots onto a newly created draft."""
    with store._lock:
        draft = store._state.get("drafts", {}).get(draft_id)
        if draft is None:
            raise KeyError(f"draft not found: {draft_id}")
        store._ensure_draft_meta(draft)
        draft["meshSource"] = copy.deepcopy(mesh_source)
        draft["materials"] = copy.deepcopy(materials)
        if toon_profile is not None:
            draft["toonProfile"] = copy.deepcopy(toon_profile)
        # Keep part-level toonProfile synchronized with its referenced material slot / draft default
        for part in draft.get("parts") or []:
            if not isinstance(part, dict):
                continue
            mat_id = str(part.get("material") or part.get("materialId") or "").strip()
            slot = materials.get(mat_id) if mat_id else None
            if isinstance(slot, dict) and slot.get("shading") is not None:
                part["toonProfile"] = copy.deepcopy(
                    {k: slot[k] for k in _TOON_ALLOWED_KEYS if k in slot and slot[k] is not None}
                )
            elif toon_profile is not None:
                part["toonProfile"] = copy.deepcopy(toon_profile)
        draft["localSaved"] = True
        draft["previewRendered"] = False
        draft["studioApplied"] = False
        draft["updatedAt"] = _now_iso()
        store._save()
    return store.get_draft(draft_id) or {}


def _invoke_material_update(
    store: AssetWorkbenchManager,
    draft_id: str,
    patch: dict[str, Any],
) -> dict[str, Any]:
    """Call AssetWorkbenchManager.update_material_profile passing all supported PBR, Toon, and concurrency kwargs."""
    sig = inspect.signature(store.update_material_profile)
    params = sig.parameters
    accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())

    candidate_kwargs: dict[str, Any] = {
        "material_id": patch["materialId"],
    }
    pbr_map = {
        "baseColor": "base_color",
        "metallic": "metallic",
        "roughness": "roughness",
        "normalStrength": "normal_strength",
        "emissiveColor": "emissive_color",
        "emissiveStrength": "emissive_strength",
        "robloxMaterial": "roblox_material",
        "targetPart": "target_part",
    }
    for src_k, dst_k in pbr_map.items():
        if src_k in patch:
            candidate_kwargs[dst_k] = patch[src_k]

    toon_map = {
        "shading": "shading",
        "bands": "bands",
        "shadowThreshold": "shadow_threshold",
        "shadowSoftness": "shadow_softness",
        "shadowTint": "shadow_tint",
        "rimColor": "rim_color",
        "rimStrength": "rim_strength",
        "specularStep": "specular_step",
        "outline": "outline",
        "lightDirection": "light_direction",
    }
    filtered_toon: dict[str, Any] = {}
    for src_k, dst_k in toon_map.items():
        if src_k in patch:
            filtered_toon[src_k] = patch[src_k]
            if accepts_kwargs or dst_k in params:
                candidate_kwargs[dst_k] = patch[src_k]
            elif src_k in params:
                candidate_kwargs[src_k] = patch[src_k]
    if filtered_toon and ("toon_profile" in params or accepts_kwargs):
        candidate_kwargs["toon_profile"] = filtered_toon

    # Concurrency, project isolation, commit boundary, and part sync kwargs (P0-02 / P1-01 / P1-04)
    guard_map = {
        "expectedVersionId": "expected_version_id",
        "projectId": "project_id",
        "commitBoundary": "commit_boundary",
        "syncPartsToon": "sync_parts_toon",
    }
    for src_k, dst_k in guard_map.items():
        if src_k in patch and patch[src_k] is not None and (accepts_kwargs or dst_k in params):
            candidate_kwargs[dst_k] = patch[src_k]

    # Only pass keys accepted by the actual method signature when **kwargs is absent
    call_kwargs = (
        candidate_kwargs
        if accepts_kwargs
        else {k: v for k, v in candidate_kwargs.items() if k in params}
    )
    return store.update_material_profile(draft_id, **call_kwargs)


def _handle_capabilities() -> dict[str, Any]:
    caps = _probe_capabilities()
    summary = (
        f"本地 3D 能力探测完成：可用后端 {', '.join(caps['supportedBackends']) or '无'}；"
        f"GLB 预检可用。"
    )
    return _ok(summary, caps, mutated=False, verified=True, status="ok", extra=caps)


def _handle_inspect_glb(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    allowed = {"path", "draftId", "maxTriangles", "maxFileMb", "maxOriginDistance", "profile"}
    unknown = sorted(set(args.keys()) - allowed)
    if unknown:
        return _err("INVALID_ARGUMENT", f"不支持的参数：{unknown}", stage="mesh.inspect_glb")

    pid, project_root, scope_err = _resolve_project_scope(ctx, require_root=True)
    if scope_err is not None or project_root is None:
        return scope_err or _err("SCOPE_CHANGED", "缺少工程作用域。")

    raw_path = str(args.get("path") or "").strip()
    raw_draft_id = str(args.get("draftId") or "").strip()
    if not raw_path and not raw_draft_id:
        return _err("INVALID_ARGUMENT", "必须提供 path（工程内相对路径）或 draftId。", stage="mesh.inspect_glb")

    draft_meta: dict[str, Any] | None = None
    if raw_draft_id and not raw_path:
        try:
            store = _store(ctx)
        except Exception as exc:
            return _err("STORE_UNAVAILABLE", str(exc), stage="mesh.inspect_glb")
        draft, denied = _check_draft_access(store, raw_draft_id, pid)
        if denied is not None:
            return denied
        draft_meta = draft if isinstance(draft, dict) else None
        mesh_src = (draft or {}).get("meshSource") if isinstance(draft, dict) else None
        mesh_src_dict = mesh_src if isinstance(mesh_src, dict) else {}
        if mesh_src_dict.get("geometryStale") is True:
            stale_reason = str(mesh_src_dict.get("staleReason") or "GEOMETRY_MODIFIED")
            return _err(
                "STALE_GLB_ARTIFACT",
                f"草稿 {raw_draft_id} 几何已修改（{stale_reason}），原 GLB 已失效，禁止继续把旧 GLB 当作当前产物。",
                stage="mesh.inspect_glb",
                data={
                    "draftId": raw_draft_id,
                    "geometryStale": True,
                    "staleReason": stale_reason,
                    "supersededGlbPath": mesh_src_dict.get("supersededGlbPath") or "",
                    "supersededGlbSha256": mesh_src_dict.get("supersededGlbSha256") or "",
                },
                extra={
                    "geometryStale": True,
                    "staleReason": stale_reason,
                    "draftId": raw_draft_id,
                },
            )
        raw_path = str(mesh_src_dict.get("glbPath") or "").strip()
        if not raw_path:
            if mesh_src_dict.get("supersededGlbPath"):
                return _err(
                    "STALE_GLB_ARTIFACT",
                    f"草稿 {raw_draft_id} 当前无有效 GLB 产物（旧 GLB 已失效，需按新几何重新生成）。",
                    stage="mesh.inspect_glb",
                    data={
                        "draftId": raw_draft_id,
                        "geometryStale": True,
                        "supersededGlbPath": mesh_src_dict.get("supersededGlbPath"),
                    },
                    extra={"geometryStale": True, "draftId": raw_draft_id},
                )
            return _err(
                "NO_GLB_ARTIFACT",
                f"草稿 {raw_draft_id} 尚未关联 GLB 产物。",
                stage="mesh.inspect_glb",
                data={"draftId": raw_draft_id},
            )

    try:
        target_path = _resolve_safe_project_path(project_root, raw_path)
    except PermissionError as exc:
        return _err("PATH_OUT_OF_SCOPE", str(exc), stage="mesh.inspect_glb", data={"path": raw_path})

    if target_path.suffix.lower() != ".glb":
        return _err(
            "INVALID_FORMAT",
            f"仅支持检查 .glb 文件：{target_path.name}",
            stage="mesh.inspect_glb",
            data={"path": raw_path},
        )
    if not target_path.is_file():
        return _err(
            "FILE_NOT_FOUND",
            f"GLB 文件不存在：{raw_path}",
            stage="mesh.inspect_glb",
            data={"path": raw_path},
        )

    try:
        max_tris = int(args.get("maxTriangles", 20000))
        max_mb = float(args.get("maxFileMb", 20.0))
        max_dist = float(args.get("maxOriginDistance", 5.0))
    except (TypeError, ValueError):
        return _err("INVALID_ARGUMENT", "预算参数必须为有限数值。", stage="mesh.inspect_glb")
    if max_tris <= 0 or not math.isfinite(max_mb) or max_mb <= 0 or not math.isfinite(max_dist) or max_dist < 0:
        return _err("INVALID_ARGUMENT", "预算参数超出合理范围。", stage="mesh.inspect_glb")

    budget_profile = str(args.get("profile") or "roblox_default").strip()
    pf = inspect_glb_preflight(
        target_path,
        max_triangles=max_tris,
        max_file_mb=max_mb,
        max_origin_distance=max_dist,
    )
    structure = _extract_glb_structure(target_path)
    metrics = pf.get("metrics") or {}
    errors = list(pf.get("errors") or [])
    warnings = list(pf.get("warnings") or [])
    issues = [
        {"severity": "error", "code": "glb_preflight", "message": msg} for msg in errors
    ] + [
        {"severity": "warning", "code": "glb_preflight", "message": msg} for msg in warnings
    ]
    rel_path = target_path.relative_to(project_root).as_posix()
    sha256 = hashlib.sha256(target_path.read_bytes()).hexdigest()

    data = {
        "ok": bool(pf.get("passed")),
        "path": rel_path,
        "sha256": sha256,
        "passed": bool(pf.get("passed")),
        "triangles": int(metrics.get("triangleCount") or 0),
        "assetTriangles": int(metrics.get("assetTriangleCount") or 0),
        "instanceTriangles": int(metrics.get("instanceTriangleCount") or 0),
        "meshCount": int(metrics.get("meshCount") or 0),
        "meshInstanceCount": int(metrics.get("meshInstanceCount") or 0),
        "materialCount": int(metrics.get("materialCount") or 0),
        "materials": structure["materialNames"],
        "meshNames": structure["meshNames"],
        "nodeNames": structure["nodeNames"],
        "nodeCount": int(metrics.get("nodeCount") or 0),
        "textureCount": int(metrics.get("textureCount") or 0),
        "bounds": metrics.get("bounds"),
        "localBounds": metrics.get("localBounds"),
        "worldBounds": metrics.get("worldBounds"),
        "worldBoundsUnknown": bool(metrics.get("worldBoundsUnknown", False)),
        "hasSkins": structure["hasSkins"],
        "hasMorphTargets": structure["hasMorphTargets"],
        "extensionsUsed": structure["extensionsUsed"],
        "fileSizeBytes": int(metrics.get("fileSizeBytes") or 0),
        "fileSizeMb": float(metrics.get("fileSizeMb") or 0.0),
        "errors": errors,
        "warnings": warnings,
        "issues": issues,
        "targetBudgetProfile": budget_profile,
        "budget": {
            "maxTriangles": max_tris,
            "maxFileMb": max_mb,
            "maxOriginDistance": max_dist,
        },
        "targetCompatibility": "not_tested",
    }
    if raw_draft_id:
        data["draftId"] = raw_draft_id
        if isinstance(draft_meta, dict):
            data["versionId"] = str(draft_meta.get("versionId") or "")
            data["hasManualChanges"] = bool(draft_meta.get("hasManualChanges", False))
            ms_meta = draft_meta.get("meshSource") if isinstance(draft_meta.get("meshSource"), dict) else {}
            if ms_meta.get("backend"):
                data["backend"] = str(ms_meta["backend"])
            if ms_meta.get("previewImagePath"):
                data["previewImagePath"] = str(ms_meta["previewImagePath"])
            recipe_rel = str(ms_meta.get("recipePath") or "").strip()
            if recipe_rel:
                try:
                    recipe_abs = _resolve_safe_project_path(project_root, recipe_rel)
                    if recipe_abs.is_file():
                        recipe_obj = json.loads(recipe_abs.read_text(encoding="utf-8"))
                        if isinstance(recipe_obj, dict):
                            r_prims = recipe_obj.get("primitives")
                            if isinstance(r_prims, list):
                                data["recipePrimitives"] = r_prims
                                data["primitiveNames"] = [
                                    str(p.get("name") or "")
                                    for p in r_prims
                                    if isinstance(p, dict) and p.get("name")
                                ]
                            if isinstance(recipe_obj.get("operations"), list):
                                data["recipeOperations"] = recipe_obj["operations"]
                            data["canIterateInPlace"] = True
                except (PermissionError, OSError, ValueError):
                    pass
    summary = (
        f"GLB 预检{'通过' if data['passed'] else '未通过'}：{rel_path}（"
        f"{data['triangles']} 三角面，{data['meshCount']} 网格，{data['materialCount']} 材质，"
        f"{len(warnings)} 告警，{len(errors)} 错误）。"
    )
    return _ok(
        summary,
        data,
        mutated=False,
        verified=bool(data["passed"]),
        status="verified" if data["passed"] else "preflight_failed",
        extra=data,
    )


async def _handle_generate(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    t_total_start = time.perf_counter()
    if "_initialSteeringSeq" not in ctx:
        ctx["_initialSteeringSeq"] = tasks.read_steering_seq(ctx)
    if "_initialSelection" not in ctx and "selection" in ctx:
        ctx["_initialSelection"] = copy.deepcopy(ctx["selection"])
    unknown = sorted(set(args.keys()) - _GENERATE_ALLOWED_KEYS)
    if unknown:
        return _err(
            "FORBIDDEN_ARGUMENT",
            f"禁止传入未授权参数：{unknown}（mesh.generate 仅接受结构化原语与参数化配方，不执行任意命令或用户脚本）。",
            stage="mesh.generate",
            data={"rejectedKeys": unknown},
        )

    pid, project_root, scope_err = _resolve_project_scope(ctx, require_root=True)
    if scope_err is not None or project_root is None:
        return scope_err or _err("SCOPE_CHANGED", "缺少工程作用域。")

    req_candidate_id = str(args.get("candidateId") or "").strip()
    req_draft_id = str(args.get("draftId") or "").strip()
    req_base_version = str(args.get("baseVersion") or "").strip()
    effective_args: dict[str, Any] = copy.deepcopy(args)
    patch_issues: list[dict[str, Any]] = []
    loaded_cand: dict[str, Any] | None = None
    prior_cand_rev = 0
    if req_candidate_id:
        loaded_cand = _load_failed_candidate(ctx, req_candidate_id)
        if loaded_cand is None:
            return _err(
                "CANDIDATE_NOT_FOUND",
                f"未找到当前会话工程内的失败候选配方：{req_candidate_id}（可能已过期、已转正或属于其他工程/会话）。",
                stage="mesh.generate",
                data={"candidateId": req_candidate_id, "draftId": "", "localSaved": False},
            )
        cand_draft_id = str(loaded_cand.get("recipe", {}).get("draftId") or "").strip()
        if req_draft_id and cand_draft_id and req_draft_id != cand_draft_id:
            return _err(
                "INVALID_ARGUMENT",
                f"candidateId 绑定草稿 {cand_draft_id}，与传入 draftId={req_draft_id} 冲突。",
                stage="mesh.generate",
            )
        prior_cand_rev = int(loaded_cand.get("candidateRevision") or 0)
        effective_args, patch_issues = _apply_candidate_patches(loaded_cand["recipe"], args)
        if cand_draft_id and not req_draft_id:
            req_draft_id = cand_draft_id
            effective_args["draftId"] = cand_draft_id
        if not req_base_version and effective_args.get("baseVersion"):
            req_base_version = str(effective_args.get("baseVersion") or "").strip()
    elif req_draft_id:
        if not req_base_version:
            return _err(
                "INVALID_ARGUMENT",
                "同草稿迭代必须同时提供 baseVersion（当前草稿 versionId）以防并发覆盖。",
                stage="mesh.generate",
                data={"draftId": req_draft_id, "localSaved": False},
            )
        try:
            pre_store = _store(ctx)
            if hasattr(pre_store, "reload_state"):
                pre_store.reload_state()
        except Exception as exc:
            return _err("STORE_UNAVAILABLE", str(exc), stage="mesh.generate")
        existing_draft, denied = _check_draft_access(pre_store, req_draft_id, pid)
        if denied is not None or existing_draft is None:
            return denied or _err("DRAFT_NOT_FOUND", f"未找到草稿：{req_draft_id}", stage="mesh.generate")
        if existing_draft.get("versionLocked"):
            return _err(
                "VERSION_LOCKED",
                "草稿已锁定版本，请先解锁后再迭代。",
                stage="mesh.generate",
                data={"draftId": req_draft_id, "versionId": str(existing_draft.get("versionId") or "")},
            )
        cur_vid_pre = str(existing_draft.get("versionId") or "").strip()
        if req_base_version != cur_vid_pre:
            return _err(
                "VERSION_CONFLICT",
                f"草稿版本已变化（传入 baseVersion={req_base_version}，当前 versionId={cur_vid_pre}），请重新读取后再迭代。",
                stage="mesh.generate",
                data={"draftId": req_draft_id, "baseVersion": req_base_version, "currentVersionId": cur_vid_pre},
            )
        ms_pre = existing_draft.get("meshSource") if isinstance(existing_draft.get("meshSource"), dict) else {}
        base_recipe: dict[str, Any] | None = None
        recipe_rel_pre = str(ms_pre.get("recipePath") or "").strip()
        if recipe_rel_pre:
            try:
                recipe_abs_pre = _resolve_safe_project_path(project_root, recipe_rel_pre)
                if recipe_abs_pre.is_file():
                    loaded_r = json.loads(recipe_abs_pre.read_text(encoding="utf-8"))
                    if isinstance(loaded_r, dict):
                        base_recipe = loaded_r
            except (PermissionError, OSError, ValueError):
                base_recipe = None
        if base_recipe is None:
            if args.get("primitives") is not None:
                base_recipe = {
                    "backend": str(args.get("backend") or ms_pre.get("backend") or "blender"),
                    "title": str(args.get("title") or existing_draft.get("name") or "Mesh"),
                    "category": str(args.get("category") or existing_draft.get("category") or "props"),
                    "primitives": [],
                    "operations": [],
                    "toonProfile": existing_draft.get("toonProfile"),
                    "tags": list(existing_draft.get("tags") or []),
                }
            else:
                return _err(
                    "RECIPE_NOT_FOUND",
                    f"草稿 {req_draft_id} 缺少可迭代的参数化 recipe.json，无法应用局部补丁；请传入完整 primitives 或新建草稿。",
                    stage="mesh.generate",
                    data={"draftId": req_draft_id},
                )
        effective_args, patch_issues = _apply_candidate_patches(base_recipe, args)
        effective_args["draftId"] = req_draft_id
        effective_args["baseVersion"] = req_base_version
    elif req_base_version:
        return _err(
            "INVALID_ARGUMENT",
            "传入 baseVersion 时必须同时指定 draftId。",
            stage="mesh.generate",
        )

    # If retrying a failed candidate tied to an existing draftId, re-check version before expensive compute
    if req_draft_id and req_candidate_id:
        try:
            pre_store = _store(ctx)
            if hasattr(pre_store, "reload_state"):
                pre_store.reload_state()
            existing_draft, denied = _check_draft_access(pre_store, req_draft_id, pid)
            if denied is not None or existing_draft is None:
                return denied or _err("DRAFT_NOT_FOUND", f"未找到草稿：{req_draft_id}", stage="mesh.generate")
            if existing_draft.get("versionLocked"):
                return _err("VERSION_LOCKED", "草稿已锁定版本，无法继续迭代。", stage="mesh.generate")
            cur_vid_pre = str(existing_draft.get("versionId") or "").strip()
            if req_base_version and req_base_version != cur_vid_pre:
                return _err(
                    "VERSION_CONFLICT",
                    f"草稿版本已变化（期望 baseVersion={req_base_version}，当前 versionId={cur_vid_pre}），请重新读取后再迭代。",
                    stage="mesh.generate",
                    data={"draftId": req_draft_id, "baseVersion": req_base_version, "currentVersionId": cur_vid_pre},
                )
        except Exception as exc:
            return _err("STORE_UNAVAILABLE", str(exc), stage="mesh.generate")

    backend = str(effective_args.get("backend") or "").strip().lower()
    if backend not in ("sculta", "blender"):
        return _err("INVALID_ARGUMENT", "backend 必须是 'sculta' 或 'blender'。", stage="mesh.generate")

    title = str(effective_args.get("title") or effective_args.get("name") or "").strip()
    if not title:
        return _err("INVALID_ARGUMENT", "缺少资产名称 title。", stage="mesh.generate")
    title = title[:80]

    category = str(effective_args.get("category") or "props").strip()[:40] or "props"
    run_qa = bool(effective_args.get("runQa", True))

    # A2: Failed-QA candidates MUST be re-validated by QA; forbid promoting via runQa=False!
    if loaded_cand is not None and (loaded_cand.get("qaFailed") or loaded_cand.get("qaRequired")) and not run_qa:
        cand_id, cand_rev = _save_failed_candidate(
            ctx,
            recipe_args=effective_args,
            stage="qa",
            qa_summary=loaded_cand.get("qa"),
            existing_candidate_id=req_candidate_id,
            qa_failed=bool(loaded_cand.get("qaFailed", True)),
            qa_required=True,
            prior_revision=prior_cand_rev,
        )
        total_ms = round((time.perf_counter() - t_total_start) * 1000.0, 2)
        timing = {"validateMs": 0.0, "generateMs": 0.0, "qaMs": 0.0, "totalMs": total_ms}
        fail_data = {
            "backend": backend,
            "draftId": "",
            "localSaved": False,
            "verified": False,
            "qaPassed": False,
            "qaExecuted": False,
            "candidateId": cand_id,
            "candidateRevision": cand_rev,
            "canPatchCandidate": bool(cand_id),
            "timing": timing,
        }
        return _err(
            "QA_REVALIDATION_REQUIRED",
            "该候选配方此前未通过网格 QA，禁止以 runQa=False 跳过 QA 转正为正式草稿；请修复几何并重新执行 QA。",
            stage="mesh.generate",
            data=fail_data,
            extra={**fail_data, "mutated": False, "studioApplied": False, "previewRendered": False, "targetCompatibility": "not_tested"},
        )
    try:
        preview_size = int(effective_args.get("previewSize", 512))
    except (TypeError, ValueError):
        return _err("INVALID_ARGUMENT", "previewSize 必须是整数。", stage="mesh.generate")
    preview_size = max(128, min(1024, preview_size))

    try:
        qa_page = max(1, int(args.get("qaPage", 1)))
        qa_page_size = max(1, min(50, int(args.get("qaPageSize", 10))))
    except (TypeError, ValueError):
        qa_page, qa_page_size = 1, 10

    t_val_start = time.perf_counter()
    primitives, val_issues = _normalize_primitives_collect(effective_args.get("primitives"), backend)
    all_issues = list(patch_issues) + list(val_issues)
    valid_names = {p["name"] for p in primitives}
    operations: list[dict[str, Any]] = []
    toon_profile: dict[str, Any] | None = None
    if effective_args.get("operations") is not None:
        try:
            operations = _normalize_operations(effective_args.get("operations"), backend, valid_names)
        except ValueError as exc:
            all_issues.append({
                "partIndex": None,
                "partName": "",
                "field": "operations",
                "actual": None,
                "message": str(exc),
            })
    if effective_args.get("toonProfile") is not None:
        try:
            toon_profile = _normalize_toon_profile(effective_args["toonProfile"])
        except ValueError as exc:
            all_issues.append({
                "partIndex": None,
                "partName": "",
                "field": "toonProfile",
                "actual": None,
                "message": str(exc),
            })
    validate_ms = round((time.perf_counter() - t_val_start) * 1000.0, 2)

    if all_issues:
        shown = all_issues[:_VALIDATION_MAX_ISSUES]
        validation_report: dict[str, Any] = {
            "valid": False,
            "issueCount": len(all_issues),
            "shownCount": len(shown),
            "issues": shown,
            "truncated": len(all_issues) > len(shown),
        }
        cand_id, cand_rev = _save_failed_candidate(
            ctx,
            recipe_args=effective_args,
            stage="validation",
            validation=validation_report,
            existing_candidate_id=req_candidate_id,
            qa_failed=bool((loaded_cand or {}).get("qaFailed", False)),
            qa_required=bool((loaded_cand or {}).get("qaRequired", False)),
            prior_revision=prior_cand_rev,
        )
        total_ms = round((time.perf_counter() - t_total_start) * 1000.0, 2)
        timing = {"validateMs": validate_ms, "generateMs": 0.0, "qaMs": 0.0, "totalMs": total_ms}
        preview_msgs = "; ".join(it["message"] for it in shown[:3])
        extra_note = f"（共 {len(all_issues)} 项错误，已列出前 {len(shown)} 项）" if len(all_issues) > len(shown) else f"（共 {len(all_issues)} 项错误）"
        summary = f"参数校验未通过 {extra_note}：{preview_msgs}"
        fail_data = {
            "backend": backend,
            "draftId": "",
            "localSaved": False,
            "candidateId": cand_id,
            "candidateRevision": cand_rev,
            "canPatchCandidate": bool(cand_id),
            "validation": validation_report,
            "timing": timing,
        }
        return _err(
            "INVALID_ARGUMENT",
            summary,
            stage="mesh.generate",
            data=fail_data,
            extra={
                "draftId": "",
                "localSaved": False,
                "candidateId": cand_id,
                "candidateRevision": cand_rev,
                "canPatchCandidate": bool(cand_id),
                "validation": validation_report,
                "timing": timing,
            },
        )

    try:
        store = _store(ctx)
    except Exception as exc:
        return _err("STORE_UNAVAILABLE", str(exc), stage="mesh.generate")

    # Stage in isolated temporary directory strictly inside project root.
    # Nothing is published into .gamecraft/assets/ or AssetWorkbenchManager until
    # boundary checks, GLB preflight, and Blender Mesh QA all pass.
    job_id = uuid.uuid4().hex[:10]
    assets_root = project_root / ".gamecraft" / "assets"
    tmp_root = project_root / ".gamecraft" / ".tmp"
    tmp_dir = tmp_root / f"mesh_{job_id}"
    job_dir = assets_root / f"mesh_{job_id}"
    published = False
    generate_ms = 0.0
    qa_ms = 0.0
    try:
        root_res = project_root.resolve()
        if root_res not in tmp_dir.resolve().parents or root_res not in job_dir.resolve().parents:
            return _err("PATH_OUT_OF_SCOPE", "生成目录越界。", stage="mesh.generate")
        tmp_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return _err("IO_ERROR", f"创建临时沙箱目录失败：{exc}", stage="mesh.generate")

    try:
        boundary_err = _check_commit_boundary(ctx, "mesh.generate")
        if boundary_err is not None:
            boundary_err["draftId"] = ""
            return boundary_err

        recipe: dict[str, Any] = {
            "schemaVersion": "gamecraft.mesh_recipe.v1",
            "jobId": job_id,
            "backend": backend,
            "title": title,
            "category": category,
            "primitives": primitives,
            "operations": operations,
            "toonProfile": toon_profile,
            "createdAt": _now_iso(),
        }
        rel_dir = job_dir.relative_to(project_root).as_posix()
        rel_recipe = f"{rel_dir}/recipe.json"
        rel_glb = f"{rel_dir}/model.glb"
        rel_editable = f"{rel_dir}/source.sculta" if backend == "sculta" else f"{rel_dir}/source.py"
        rel_png: str | None = None

        tmp_recipe_path = tmp_dir / "recipe.json"
        tmp_glb_path = tmp_dir / "model.glb"
        tmp_png_path = tmp_dir / "preview.png"
        tmp_editable_path = tmp_dir / ("source.sculta" if backend == "sculta" else "source.py")
        tmp_rel_editable = tmp_editable_path.relative_to(project_root).as_posix()
        tmp_rel_glb = tmp_glb_path.relative_to(project_root).as_posix()
        tmp_rel_png = tmp_png_path.relative_to(project_root).as_posix()

        tmp_recipe_path.write_text(json.dumps(recipe, ensure_ascii=False, indent=2), encoding="utf-8")

        # Generate server-authored safe script
        t_gen_start = time.perf_counter()
        cpu_retried = False
        try:
            if backend == "sculta":
                source_text = _build_sculta_script(primitives, operations)
                tmp_editable_path.write_text(source_text, encoding="utf-8")
                runner_res = await asyncio.to_thread(
                    run_sculta_eval,
                    project_root,
                    script_path=tmp_rel_editable,
                    out_mesh=tmp_rel_glb,
                    render_png=tmp_rel_png,
                    size=preview_size,
                    scene=True,
                    strict=True,
                    timeout=90,
                )
            else:
                source_text = _build_blender_script(
                    recipe,
                    tmp_glb_path,
                    out_png_path=tmp_png_path,
                    preview_size=preview_size,
                    cpu_only=False,
                )
                tmp_editable_path.write_text(source_text, encoding="utf-8")
                runner_res = await asyncio.to_thread(
                    run_blender_script,
                    tmp_dir,
                    code=source_text,
                    factory_startup=True,
                    timeout=120,
                )
                # Bounded single isolated CPU retry on unexpected native crash (never on cancel/scope-change/timeout)
                rc_first = runner_res.get("returncode")
                if not runner_res.get("ok") and rc_first not in (0, 124, None):
                    retry_boundary_err = _check_commit_boundary(ctx, "mesh.generate")
                    if retry_boundary_err is not None:
                        retry_boundary_err["draftId"] = ""
                        retry_boundary_err["data"]["draftId"] = ""
                        retry_boundary_err["data"]["localSaved"] = False
                        retry_boundary_err["data"]["jobId"] = job_id
                        return retry_boundary_err
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                    tmp_dir = tmp_root / f"mesh_{job_id}_cpu"
                    if root_res not in tmp_dir.resolve().parents:
                        return _err("PATH_OUT_OF_SCOPE", "重试临时目录越界。", stage="mesh.generate")
                    tmp_dir.mkdir(parents=True, exist_ok=True)
                    tmp_recipe_path = tmp_dir / "recipe.json"
                    tmp_glb_path = tmp_dir / "model.glb"
                    tmp_png_path = tmp_dir / "preview.png"
                    tmp_editable_path = tmp_dir / "source.py"
                    tmp_recipe_path.write_text(json.dumps(recipe, ensure_ascii=False, indent=2), encoding="utf-8")
                    source_text = _build_blender_script(
                        recipe,
                        tmp_glb_path,
                        out_png_path=tmp_png_path,
                        preview_size=preview_size,
                        cpu_only=True,
                    )
                    tmp_editable_path.write_text(source_text, encoding="utf-8")
                    cpu_retried = True
                    runner_res = await asyncio.to_thread(
                        run_blender_script,
                        tmp_dir,
                        code=source_text,
                        factory_startup=True,
                        timeout=120,
                    )
        except FileNotFoundError as exc:
            return _err(
                "BACKEND_NOT_INSTALLED",
                f"后端 {backend} 未安装：{exc}",
                stage="mesh.generate",
                data={"backend": backend, "jobId": job_id, "draftId": "", "localSaved": False},
                extra={"draftId": "", "localSaved": False, "studioApplied": False, "previewRendered": False, "targetCompatibility": "not_tested"},
            )
        except PermissionError as exc:
            return _err(
                "PATH_OUT_OF_SCOPE",
                str(exc),
                stage="mesh.generate",
                extra={"draftId": "", "localSaved": False, "studioApplied": False, "previewRendered": False, "targetCompatibility": "not_tested"},
            )
        except Exception as exc:
            return _err(
                "BACKEND_EXECUTION_ERROR",
                f"后端 {backend} 执行异常：{exc}",
                stage="mesh.generate",
                data={"backend": backend, "jobId": job_id, "draftId": "", "localSaved": False},
                extra={"draftId": "", "localSaved": False, "studioApplied": False, "previewRendered": False, "targetCompatibility": "not_tested"},
            )

        generate_ms = round((time.perf_counter() - t_gen_start) * 1000.0, 2)

        # P1-01: Mandatory post-compute boundary re-check before QA publish or draft creation
        boundary_err = _check_commit_boundary(ctx, "mesh.generate")
        if boundary_err is not None:
            boundary_err["draftId"] = ""
            boundary_err["data"]["draftId"] = ""
            boundary_err["data"]["localSaved"] = False
            boundary_err["data"]["jobId"] = job_id
            return boundary_err

        if (
            not runner_res.get("ok")
            or runner_res.get("returncode") not in (0, None)
            or not tmp_glb_path.is_file()
            or tmp_glb_path.stat().st_size == 0
        ):
            diag = runner_res.get("diagnosis") or {}
            err_kind = str(diag.get("errorKind") or "generation_failed")
            return _err(
                err_kind.upper(),
                str(diag.get("fixHint") or runner_res.get("stderr") or f"{backend} 生成 GLB 失败。"),
                stage="mesh.generate",
                data={
                    "backend": backend,
                    "jobId": job_id,
                    "draftId": "",
                    "localSaved": False,
                    "returncode": runner_res.get("returncode"),
                    "cpuRetried": cpu_retried,
                    "errorKind": err_kind,
                    "stderrTail": str(runner_res.get("stderr") or "")[-600:],
                },
                extra={"draftId": "", "localSaved": False, "studioApplied": False, "previewRendered": False, "targetCompatibility": "not_tested"},
            )

        # Strict PNG decode & dimension integrity check BEFORE publishing (never treat raw existence as valid!)
        preview_valid = False
        if tmp_png_path.is_file():
            expected_png_size = preview_size if backend == "blender" else None
            preview_valid, png_err = _validate_preview_png(tmp_png_path, expected_size=expected_png_size)
            if not preview_valid:
                return _err(
                    "PREVIEW_INVALID",
                    f"{backend} 预览图校验未通过，已放弃发布草稿：{png_err}",
                    stage="mesh.generate",
                    data={
                        "backend": backend,
                        "jobId": job_id,
                        "draftId": "",
                        "localSaved": False,
                        "previewError": png_err,
                        "cpuRetried": cpu_retried,
                    },
                    extra={"draftId": "", "localSaved": False, "studioApplied": False, "previewRendered": False, "targetCompatibility": "not_tested"},
                )

        # Mandatory GLB preflight check on the staged artifact
        glb_bytes = tmp_glb_path.read_bytes()
        glb_sha256 = hashlib.sha256(glb_bytes).hexdigest()
        pf = inspect_glb_preflight(tmp_glb_path)
        metrics = pf.get("metrics") or {}
        triangles = int(metrics.get("triangleCount") or 0)
        mesh_count = int(metrics.get("meshCount") or 0)
        preflight_passed = bool(pf.get("passed"))

        # Optional/automatic Blender Mesh QA BEFORE publishing or creating any draft
        qa_executed = False
        qa_passed: bool | None = None
        qa_summary: dict[str, Any] | None = None
        if run_qa and preflight_passed:
            t_qa_start = time.perf_counter()
            qa_res = await asyncio.to_thread(
                run_blender_mesh_qa,
                tmp_dir,
                model_path=tmp_glb_path,
                profile="game",
                timeout=90,
            )
            qa_ms = round((time.perf_counter() - t_qa_start) * 1000.0, 2)
            if qa_res.get("available"):
                qa_executed = bool(qa_res.get("ok"))
                qa_passed = bool(qa_res.get("passed")) if qa_executed else False
                rep = qa_res.get("report") if isinstance(qa_res.get("report"), dict) else {}
                cat_info = _build_qa_category_summary(
                    list(rep.get("errors") or []) if rep else [],
                    list(rep.get("warnings") or []) if rep else [],
                    page=qa_page,
                    page_size=qa_page_size,
                )
                qa_summary = {
                    "executed": qa_executed,
                    "passed": qa_passed,
                    **cat_info,
                    "error": qa_res.get("error") if not qa_executed else "",
                }
            else:
                qa_summary = {
                    "executed": False,
                    "passed": None,
                    "reason": str(qa_res.get("error") or "Blender QA 不可用"),
                }

        # P1-02: QA / preflight failure MUST NOT persist any draft or publish files!
        overall_ok = preflight_passed and (qa_passed is not False)
        if not overall_ok:
            cand_id, cand_rev = _save_failed_candidate(
                ctx,
                recipe_args=effective_args,
                stage="qa",
                qa_summary=qa_summary,
                existing_candidate_id=req_candidate_id,
                qa_failed=True,
                qa_required=True,
                prior_revision=prior_cand_rev,
            )
            total_ms = round((time.perf_counter() - t_total_start) * 1000.0, 2)
            timing = {
                "validateMs": validate_ms,
                "generateMs": generate_ms,
                "qaMs": qa_ms,
                "totalMs": total_ms,
            }
            fail_receipt: dict[str, Any] = {
                "ok": False,
                "draftId": "",
                "versionId": "",
                "backend": backend,
                "jobId": job_id,
                "candidateId": cand_id,
                "candidateRevision": cand_rev,
                "canPatchCandidate": bool(cand_id),
                "glbPath": "",
                "editableSourcePath": "",
                "recipePath": "",
                "previewImagePath": None,
                "glbSha256": glb_sha256,
                "triangles": triangles,
                "meshCount": mesh_count,
                "preflightPassed": preflight_passed,
                "preflight": pf,
                "qaExecuted": qa_executed,
                "qaPassed": qa_passed,
                "qa": qa_summary,
                "timing": timing,
                "localSaved": False,
                "previewRendered": False,
                "studioApplied": False,
                "targetCompatibility": "not_tested",
            }
            cat_brief = ""
            if isinstance(qa_summary, dict) and isinstance(qa_summary.get("categories"), dict) and qa_summary["categories"]:
                cat_brief = "（" + ", ".join(
                    f"{k}:{v['count']}" for k, v in qa_summary["categories"].items()
                ) + "）"
            fail_summary = (
                f"{backend} 网格预检或 QA 未通过{cat_brief}（{triangles} 三角面，"
                f"预检{'通过' if preflight_passed else '未通过'}，"
                f"QA {'通过' if qa_passed is True else ('未通过' if qa_passed is False else '未执行')}），"
                f"未保存正式草稿，临时产物已清理。"
            )
            return _err(
                "QA_OR_PREFLIGHT_FAILED",
                fail_summary,
                stage="mesh.generate",
                data=fail_receipt,
                extra={**fail_receipt, "mutated": False, "verified": False},
            )

        # Final commit boundary re-check immediately before publishing artifacts & creating draft
        boundary_err = _check_commit_boundary(ctx, "mesh.generate")
        if boundary_err is not None:
            boundary_err["draftId"] = ""
            boundary_err["data"]["draftId"] = ""
            boundary_err["data"]["localSaved"] = False
            boundary_err["data"]["jobId"] = job_id
            return boundary_err

        # Atomic publish from temp staging dir into .gamecraft/assets/mesh_<job_id>/
        assets_root.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp_dir), str(job_dir))
        published = True
        if preview_valid and (job_dir / "preview.png").is_file():
            rel_png = f"{rel_dir}/preview.png"

        parts = _build_draft_parts(primitives, toon_profile)
        materials = _build_materials_map(primitives, toon_profile)
        dims = _compute_bounds_dims(primitives)
        primary_color = primitives[0]["color"]
        tags_raw = effective_args.get("tags")
        tags = [str(t)[:32] for t in tags_raw[:12] if isinstance(t, str) and t.strip()] if isinstance(tags_raw, list) else []
        if backend not in tags:
            tags.append(backend)
        if toon_profile and toon_profile.get("shading") == "toon" and "toon" not in tags:
            tags.append("toon")

        # P0-A: snapshot exact generated file manifest (relPath, sha256, size) BEFORE creating/updating draft/undo token
        generated_artifacts = _snapshot_generated_artifacts(job_dir, project_root)

        def _rollback_just_published() -> None:
            if published and job_dir.is_dir():
                for art in generated_artifacts:
                    try:
                        fpath = _resolve_safe_project_path(project_root, art["relPath"])
                        if fpath.is_file():
                            fpath.unlink(missing_ok=True)
                    except (PermissionError, OSError):
                        pass
                try:
                    if not any(job_dir.iterdir()):
                        job_dir.rmdir()
                except OSError:
                    pass

        mesh_source = {
            "backend": backend,
            "jobId": job_id,
            "recipePath": rel_recipe,
            "editableSourcePath": rel_editable,
            "glbPath": rel_glb,
            "previewImagePath": rel_png,
            "glbSha256": glb_sha256,
            "fileSizeBytes": len(glb_bytes),
            "triangles": triangles,
            "meshCount": mesh_count,
            "preflightPassed": preflight_passed,
            "qaExecuted": qa_executed,
            "qaPassed": qa_passed,
            "geometryStale": False,
            "generatedArtifacts": generated_artifacts,
            "generatedAt": _now_iso(),
        }

        draft_id = ""
        previous_version_id = ""
        iterated_in_place = False
        preserved_manual_changes = False
        try:
            if req_draft_id:
                iterated_in_place = True
                upd_res = store.update_draft_mesh_version(
                    req_draft_id,
                    expected_version_id=req_base_version,
                    project_id=pid,
                    name=title,
                    category=category,
                    dimensions=dims,
                    color_hex=primary_color,
                    parts=parts,
                    tags=tags,
                    mesh_source=mesh_source,
                    materials=materials,
                    toon_profile=toon_profile,
                    commit_boundary=ctx.get("_checkCommitBoundary"),
                )
                if not upd_res.get("ok"):
                    _rollback_just_published()
                    err_code = str(upd_res.get("code") or upd_res.get("error") or "DRAFT_PERSIST_FAILED").upper()
                    return _err(
                        err_code,
                        str(upd_res.get("message") or upd_res.get("error") or "同草稿网格迭代落盘失败，已回滚本次发布产物。"),
                        stage="mesh.generate",
                        data=dict(upd_res),
                        extra={"draftId": req_draft_id, "localSaved": False, "studioApplied": False, "previewRendered": False, "targetCompatibility": "not_tested"},
                    )
                draft_id = str(upd_res["draftId"])
                version_id = str(upd_res["versionId"])
                previous_version_id = str(upd_res.get("previousVersionId") or req_base_version)
                preserved_manual_changes = bool(upd_res.get("preservedManualChanges", False))
                draft = upd_res.get("draft") or store.get_draft(draft_id) or {}
            else:
                draft_base = store.create_asset_draft(
                    name=title,
                    category=category,
                    dimensions=dims,
                    color_hex=primary_color,
                    parts=parts,
                    tags=tags,
                    project_id=pid,
                )
                draft_id = str(draft_base["draftId"])
                draft = _persist_draft_mesh_meta(
                    store,
                    draft_id,
                    mesh_source=mesh_source,
                    toon_profile=toon_profile,
                    materials=materials,
                )
                version_id = str(draft.get("versionId") or draft_base["versionId"])
        except Exception as exc:
            _rollback_just_published()
            return _err(
                "DRAFT_PERSIST_FAILED",
                f"草稿落盘失败，已回滚本次发布产物：{exc}",
                stage="mesh.generate",
                extra={"draftId": req_draft_id, "localSaved": False, "studioApplied": False, "previewRendered": False, "targetCompatibility": "not_tested"},
            )

        preview_rendered = await _emit_model_frame_with_ack(
            ctx,
            draft_id=draft_id,
            version_id=version_id,
            title=title,
            parts=draft.get("parts") or parts,
            toon_profile=toon_profile,
            materials=materials,
            delivery_mode="atomic_final",
        )
        if preview_rendered:
            with store._lock:
                stored = store._state.get("drafts", {}).get(draft_id)
                if stored is not None and stored.get("versionId") == version_id:
                    stored["previewRendered"] = True
                    store._save()

        if iterated_in_place:
            undo_token = _encode_undo_token(
                {
                    "kind": "mesh_generate_version",
                    "draftId": draft_id,
                    "projectId": pid,
                    "targetVersionId": previous_version_id,
                    "expectedCurrentVersionId": version_id,
                    "assetDir": rel_dir,
                    "generatedArtifacts": generated_artifacts,
                }
            )
        else:
            undo_token = _encode_undo_token(
                {
                    "kind": "mesh_generate",
                    "draftId": draft_id,
                    "projectId": pid,
                    "expectedVersionId": version_id,
                    "assetDir": rel_dir,
                    "generatedArtifacts": generated_artifacts,
                }
            )
        if req_candidate_id:
            _delete_failed_candidate(ctx, req_candidate_id)

        total_ms = round((time.perf_counter() - t_total_start) * 1000.0, 2)
        timing = {
            "validateMs": validate_ms,
            "generateMs": generate_ms,
            "qaMs": qa_ms,
            "totalMs": total_ms,
        }
        receipt: dict[str, Any] = {
            "ok": True,
            "draftId": draft_id,
            "versionId": version_id,
            "draftVersion": version_id,
            **({"previousVersionId": previous_version_id} if iterated_in_place else {}),
            "iteratedInPlace": iterated_in_place,
            "preservedManualChanges": preserved_manual_changes,
            "primitiveNames": [p["name"] for p in primitives],
            "contentDigest": digest(draft.get("parts") or parts),
            "renderRevision": str(ctx.get("_frameRevision") or ""),
            "deliveryMode": "atomic_final",
            "backend": backend,
            "jobId": job_id,
            **({"candidateId": req_candidate_id, "candidateRevision": prior_cand_rev + 1, "recoveredFromCandidateId": req_candidate_id} if req_candidate_id else {}),
            "glbPath": rel_glb,
            "editableSourcePath": rel_editable,
            "recipePath": rel_recipe,
            "previewImagePath": rel_png,
            "glbSha256": glb_sha256,
            "triangles": triangles,
            "meshCount": mesh_count,
            "preflightPassed": preflight_passed,
            "preflight": pf,
            "qaExecuted": qa_executed,
            "qaPassed": qa_passed,
            "qa": qa_summary,
            "timing": timing,
            "meshSource": mesh_source,
            "toonProfile": toon_profile,
            "localSaved": True,
            "draftSaved": True,
            "draftVersionState": "assigned" if version_id else "unassigned",
            "previewRendered": bool(preview_rendered),
            "canvasRendered": bool(preview_rendered),
            "canvasVisible": bool(preview_rendered and ctx.get("canvasVisible") is True),
            "recoveryAvailable": True,
            "studioApplied": False,
            "targetCompatibility": "not_tested",
        }
        summary = (
            (
                f"已在原草稿 {draft_id} 上通过 {backend} 迭代生成新版本 {version_id}（原版本 {previous_version_id}，"
                f"{triangles} 三角面，预检通过，QA {'通过' if qa_passed is True else '未执行'}，"
                f"{'已保留手工修改，' if preserved_manual_changes else ''}"
                f"{'预览图已生成，' if rel_png else ''}"
                f"{'预览已确认' if preview_rendered else '预览未重绘'}，未应用到 Studio）。"
            )
            if iterated_in_place
            else (
                f"已在受控沙箱通过 {backend} 生成 3D 网格「{title}」（{triangles} 三角面，"
                f"预检通过，QA {'通过' if qa_passed is True else '未执行'}），"
                f"已保存草稿 {draft_id}（{'预览图已生成，' if rel_png else ''}"
                f"{'预览已确认' if preview_rendered else '预览未重绘'}，"
                f"未应用到 Studio，目标兼容待测试）。"
            )
        )
        return _ok(
            summary,
            receipt,
            mutated=True,
            verified=True,
            status="verified",
            extra={**receipt, "undoToken": undo_token},
        )
    finally:
        if not published and tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        # Clean empty .tmp container quietly
        try:
            if tmp_root.is_dir() and not any(tmp_root.iterdir()):
                tmp_root.rmdir()
        except OSError:
            pass


def _handle_material_inspect(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    allowed = {"draftId", "versionId", "materialId"}
    unknown = sorted(set(args.keys()) - allowed)
    if unknown:
        return _err("INVALID_ARGUMENT", f"不支持的参数：{unknown}", stage="material.inspect")

    pid, _root, scope_err = _resolve_project_scope(ctx, require_root=False)
    if scope_err is not None:
        return scope_err
    try:
        store = _store(ctx)
    except Exception as exc:
        return _err("STORE_UNAVAILABLE", str(exc), stage="material.inspect")

    draft_id = str(args.get("draftId") or "").strip()
    draft, denied = _check_draft_access(store, draft_id, pid)
    if denied is not None or draft is None:
        return denied or _err("DRAFT_NOT_FOUND", f"未找到草稿：{draft_id}")

    req_vid = str(args.get("versionId") or "").strip()
    is_historical = False
    view_state: dict[str, Any] = draft
    if req_vid and req_vid != str(draft.get("versionId") or ""):
        v_res = store.get_draft_version(draft_id, req_vid)
        if not v_res.get("ok"):
            return _err(
                str(v_res.get("error") or "VERSION_NOT_FOUND").upper(),
                f"未找到草稿 {draft_id} 的版本 {req_vid}。",
                stage="material.inspect",
                data={"draftId": draft_id, "versionId": req_vid},
            )
        ver_obj = v_res.get("version") or {}
        view_state = ver_obj.get("state") or {}
        is_historical = True

    materials = copy.deepcopy(view_state.get("materials") or {})
    material_filter = str(args.get("materialId") or "").strip()
    if material_filter:
        if material_filter not in materials:
            return _err(
                "MATERIAL_NOT_FOUND",
                f"草稿 {draft_id} 中不存在材质槽：{material_filter}",
                stage="material.inspect",
                data={"draftId": draft_id, "materialId": material_filter, "availableMaterials": sorted(materials.keys())},
            )
        selected_materials = {material_filter: materials[material_filter]}
    else:
        selected_materials = materials

    toon_profile = copy.deepcopy(view_state.get("toonProfile") or draft.get("toonProfile"))
    rig = copy.deepcopy(view_state.get("rig") or {"rigType": "None", "bones": [], "sockets": []})
    sockets = copy.deepcopy(view_state.get("vfxSockets") or rig.get("sockets") or [])
    parts = view_state.get("parts") or []
    part_refs = [
        {"name": p.get("name"), "material": p.get("material"), "shape": p.get("shape")}
        for p in parts
        if isinstance(p, dict)
    ]

    data = {
        "ok": True,
        "draftId": draft_id,
        "versionId": req_vid or str(draft.get("versionId") or ""),
        "currentVersionId": str(draft.get("versionId") or ""),
        "isHistoricalVersion": is_historical,
        "materials": selected_materials,
        "materialIds": sorted(materials.keys()),
        "toonProfile": toon_profile,
        "rig": rig,
        "sockets": sockets,
        "partCount": len(parts),
        "partRefs": part_refs[:64],
        "meshSource": copy.deepcopy(draft.get("meshSource")),
        "localSaved": bool(draft.get("localSaved", True)),
        "studioApplied": bool(draft.get("studioApplied", False)),
    }
    summary = (
        f"已读取草稿 {draft_id}（版本 {data['versionId']}）："
        f"{len(selected_materials)} 个材质槽，骨骼类型 {rig.get('rigType') or 'None'}，"
        f"{len(rig.get('bones') or [])} 根骨骼，{len(sockets)} 个挂点。"
    )
    return _ok(summary, data, mutated=False, verified=True, status="verified", extra=data)


def _handle_material_patch(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(args.keys()) - _MATERIAL_PATCH_ALLOWED_KEYS)
    if unknown:
        return _err("INVALID_ARGUMENT", f"不支持的参数：{unknown}", stage="material.patch")

    pid, _root, scope_err = _resolve_project_scope(ctx, require_root=False)
    if scope_err is not None:
        return scope_err
    # P0-02 + P1-01: Check commit boundary before reading/writing
    boundary_err = _check_commit_boundary(ctx, "material.patch")
    if boundary_err is not None:
        return boundary_err

    try:
        store = _store(ctx)
        if hasattr(store, "reload_state"):
            store.reload_state()
    except Exception as exc:
        return _err("STORE_UNAVAILABLE", str(exc), stage="material.patch")

    draft_id = str(args.get("draftId") or "").strip()
    base_version = str(args.get("baseVersion") or "").strip()
    if not draft_id:
        return _err("INVALID_ARGUMENT", "缺少必填参数 draftId。", stage="material.patch")
    if not base_version:
        return _err("INVALID_ARGUMENT", "缺少必填参数 baseVersion（必须提供当前草稿版本以防覆盖）。", stage="material.patch")

    draft, denied = _check_draft_access(store, draft_id, pid)
    if denied is not None or draft is None:
        return denied or _err("DRAFT_NOT_FOUND", f"未找到草稿：{draft_id}")

    cur_vid = str(draft.get("versionId") or "").strip()
    if base_version != cur_vid:
        return _err(
            "VERSION_CONFLICT",
            f"草稿版本已变化（传入 baseVersion={base_version}，当前 versionId={cur_vid}），请重新读取后再修改。",
            stage="material.patch",
            data={"draftId": draft_id, "baseVersion": base_version, "currentVersionId": cur_vid},
        )
    if draft.get("versionLocked"):
        return _err(
            "VERSION_LOCKED",
            "草稿已锁定版本，请先解锁再修改材质。",
            stage="material.patch",
            data={"draftId": draft_id, "versionId": cur_vid},
        )

    material_id = str(args.get("materialId") or "primary").strip()
    if not material_id or len(material_id) > 64:
        return _err("INVALID_ARGUMENT", "materialId 非法。", stage="material.patch")

    patch: dict[str, Any] = {"materialId": material_id}
    try:
        if "baseColor" in args and args["baseColor"] is not None:
            patch["baseColor"] = _hex_color(args["baseColor"], "baseColor")
        if "metallic" in args and args["metallic"] is not None:
            patch["metallic"] = _finite_float(args["metallic"], "metallic", 0.0, 1.0)
        if "roughness" in args and args["roughness"] is not None:
            patch["roughness"] = _finite_float(args["roughness"], "roughness", 0.0, 1.0)
        if "normalStrength" in args and args["normalStrength"] is not None:
            patch["normalStrength"] = _finite_float(args["normalStrength"], "normalStrength", 0.0, 2.0)
        if "emissiveColor" in args and args["emissiveColor"] is not None:
            patch["emissiveColor"] = _hex_color(args["emissiveColor"], "emissiveColor")
        if "emissiveStrength" in args and args["emissiveStrength"] is not None:
            patch["emissiveStrength"] = _finite_float(args["emissiveStrength"], "emissiveStrength", 0.0, 10.0)
        if "robloxMaterial" in args and args["robloxMaterial"] is not None:
            patch["robloxMaterial"] = str(args["robloxMaterial"]).strip()[:48]
        if "targetPart" in args and args["targetPart"] is not None:
            patch["targetPart"] = str(args["targetPart"]).strip()[:64]

        # Collect toon/cel fields from either nested toonProfile or flat arguments
        merged_toon: dict[str, Any] = {}
        existing_mat = (draft.get("materials") or {}).get(material_id) or {}
        if isinstance(draft.get("toonProfile"), dict):
            merged_toon.update(draft["toonProfile"])
        for k in _TOON_ALLOWED_KEYS:
            if k in existing_mat and existing_mat[k] is not None:
                merged_toon[k] = existing_mat[k]
        if args.get("toonProfile") is not None:
            if not isinstance(args["toonProfile"], dict):
                raise ValueError("toonProfile must be an object")
            incoming_tp = args["toonProfile"]
            for k, v in incoming_tp.items():
                if k == "outline" and isinstance(v, dict) and isinstance(merged_toon.get("outline"), dict):
                    merged_toon["outline"] = {**merged_toon["outline"], **v}
                else:
                    merged_toon[k] = v
        explicit_toon_keys: list[str] = []
        for k in _TOON_ALLOWED_KEYS:
            if k in args and args[k] is not None:
                if k == "outline" and isinstance(args[k], dict) and isinstance(merged_toon.get("outline"), dict):
                    merged_toon["outline"] = {**merged_toon["outline"], **args[k]}
                else:
                    merged_toon[k] = args[k]
                explicit_toon_keys.append(k)
        has_toon_update = (args.get("toonProfile") is not None) or bool(explicit_toon_keys)
        norm_toon: dict[str, Any] | None = None
        if has_toon_update:
            norm_toon = _normalize_toon_profile(merged_toon)
            for k, v in norm_toon.items():
                if k in explicit_toon_keys or (isinstance(args.get("toonProfile"), dict) and k in args["toonProfile"]):
                    patch[k] = v
            if "shading" not in patch:
                patch["shading"] = norm_toon["shading"]
    except ValueError as exc:
        return _err("INVALID_ARGUMENT", str(exc), stage="material.patch")

    if len(patch) == 1:
        return _err("INVALID_ARGUMENT", "未提供任何要修改的材质或三渲二字段。", stage="material.patch")

    before_parts_digest = digest(draft.get("parts") or [])
    before_rig_digest = digest(draft.get("rig") or {})
    before_mats = copy.deepcopy(draft.get("materials") or {})
    other_slot_ids = sorted(k for k in before_mats.keys() if k != material_id)
    before_other_digest = digest({k: before_mats[k] for k in other_slot_ids})

    # Attach atomic version, project, commit-boundary, and part-toon sync guards for lock-internal verification
    patch["expectedVersionId"] = base_version
    patch["projectId"] = pid
    patch["commitBoundary"] = ctx.get("_checkCommitBoundary")
    patch["syncPartsToon"] = True

    upd = _invoke_material_update(store, draft_id, patch)
    if not upd.get("ok"):
        raw_err = str(upd.get("code") or upd.get("error") or "MATERIAL_PATCH_FAILED")
        err_code = raw_err.upper()
        extra_fail: dict[str, Any] = {
            "mutated": False,
            "verified": False,
            "localSaved": False,
            "previewRendered": False,
            "studioApplied": False,
        }
        if upd.get("status"):
            extra_fail["status"] = upd["status"]
        return _err(
            err_code,
            str(upd.get("message") or upd.get("error") or "材质修改失败。"),
            stage="material.patch",
            data=dict(upd),
            extra=extra_fail,
        )

    after_draft = store.get_draft(draft_id) or {}
    new_vid = str(upd.get("versionId") or after_draft.get("versionId") or "").strip()
    if not new_vid or new_vid == cur_vid:
        return _err(
            "VERSION_NOT_ADVANCED",
            "材质更新未生成新版本，已拒绝报告成功。",
            stage="material.patch",
            data={"draftId": draft_id, "previousVersionId": cur_vid, "currentVersionId": new_vid},
            extra={"mutated": False, "verified": False, "localSaved": False},
        )

    # P1-04 fallback sync ONLY if underlying workbench didn't support sync_parts_toon
    sig_params = inspect.signature(store.update_material_profile).parameters
    if norm_toon is not None and "sync_parts_toon" not in sig_params:
        with store._lock:
            stored = store._state.get("drafts", {}).get(draft_id)
            if stored is not None and str(stored.get("versionId") or "") == new_vid:
                mat_obj = stored.setdefault("materials", {}).setdefault(material_id, {})
                for tk, tv in norm_toon.items():
                    mat_obj[tk] = copy.deepcopy(tv)
                stored["toonProfile"] = copy.deepcopy(norm_toon)
                for part in stored.get("parts") or []:
                    if not isinstance(part, dict):
                        continue
                    part_mat = str(part.get("material") or part.get("materialId") or "").strip()
                    if part_mat == material_id or (not part_mat and material_id == "primary"):
                        part["toonProfile"] = copy.deepcopy(norm_toon)
                stored["updatedAt"] = _now_iso()
                store._save()
        after_draft = store.get_draft(draft_id) or {}

    after_rig_digest = digest(after_draft.get("rig") or {})
    after_mats = after_draft.get("materials") or {}
    after_other_digest = digest({k: after_mats[k] for k in other_slot_ids if k in after_mats})
    # Check geometry fields of parts stayed untouched (toonProfile may legitimately sync)
    def _geom_parts(plist: Any) -> list[dict[str, Any]]:
        out = []
        for p in plist or []:
            if isinstance(p, dict):
                out.append({k: v for k, v in p.items() if k != "toonProfile"})
        return out

    parts_geom_preserved = digest(_geom_parts(draft.get("parts"))) == digest(_geom_parts(after_draft.get("parts")))
    parts_exact_preserved = before_parts_digest == digest(after_draft.get("parts") or [])
    updated_material = copy.deepcopy(after_mats.get(material_id) or upd.get("material") or {})

    affected = [f"materials.{material_id}.{k}" for k in sorted(patch.keys()) if k not in ("materialId", "targetPart", "expectedVersionId", "projectId", "commitBoundary", "syncPartsToon")]
    if norm_toon is not None:
        affected.append("toonProfile")
    rig = after_draft.get("rig") or {}
    unchanged = {
        "partsPreserved": parts_geom_preserved,
        "partsExactPreserved": parts_exact_preserved,
        "partsCount": len(after_draft.get("parts") or []),
        "otherMaterialSlots": other_slot_ids,
        "otherMaterialSlotsPreserved": before_other_digest == after_other_digest,
        "rigPreserved": before_rig_digest == after_rig_digest,
        "rigType": rig.get("rigType") or "None",
        "boneCount": len(rig.get("bones") or []),
        "socketCount": len(rig.get("sockets") or after_draft.get("vfxSockets") or []),
    }

    undo_token = _encode_undo_token(
        {
            "kind": "material_patch",
            "draftId": draft_id,
            "projectId": pid,
            "targetVersionId": cur_vid,
            "expectedCurrentVersionId": new_vid,
        }
    )
    receipt = {
        "ok": True,
        "draftId": draft_id,
        "previousVersionId": cur_vid,
        "versionId": new_vid,
        "materialId": material_id,
        "material": updated_material,
        "toonProfile": copy.deepcopy(after_draft.get("toonProfile")),
        "affected": affected,
        "unchanged": unchanged,
        "localSaved": True,
        "previewRendered": False,
        "studioApplied": False,
        "targetCompatibility": "not_tested",
    }
    summary = (
        f"已更新草稿 {draft_id} 材质槽 {material_id}（版本 {cur_vid} -> {new_vid}，"
        f"修改 {len(affected)} 项，部件几何/其他材质槽/骨骼完整保留，预览未重绘，未应用到 Studio）。"
    )
    return _ok(
        summary,
        receipt,
        mutated=True,
        verified=True,
        status="verified",
        extra={**receipt, "undoToken": undo_token},
    )


def _snapshot_generated_artifacts(job_dir: Path, project_root: Path) -> list[dict[str, Any]]:
    """Record exact file manifest (relPath, sha256, size) for every file created by this job."""
    root_res = project_root.resolve()
    job_res = job_dir.resolve()
    if root_res not in job_res.parents:
        raise PermissionError(f"Generated artifact directory escapes project root: {job_dir}")
    entries: list[dict[str, Any]] = []
    for item in sorted(job_res.rglob("*"), key=lambda p: p.as_posix()):
        if item.is_symlink():
            raise PermissionError(f"Unexpected symlink inside generated artifact directory: {item.name}")
        if not item.is_file():
            continue
        raw = item.read_bytes()
        entries.append(
            {
                "relPath": item.relative_to(root_res).as_posix(),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "size": len(raw),
            }
        )
    return entries


def _check_artifact_manifest_for_undo(
    *,
    project_root: Path,
    asset_dir_rel: str,
    manifest: Any,
    draft_id: str,
    store: AssetWorkbenchManager,
) -> tuple[list[Path] | None, Path | None, dict[str, Any] | None]:
    """Verify exact artifact ownership, integrity, zero extra files, and zero shared refs before undo deletion."""
    if not isinstance(manifest, list) or not manifest:
        return None, None, _err(
            "MISSING_ARTIFACT_MANIFEST",
            f"草稿 {draft_id} 缺少生成产物清单（旧记录），已保守拒绝删除磁盘文件与目录。",
            stage="mesh.undo",
            data={"draftId": draft_id, "assetDir": asset_dir_rel, "preservedFiles": []},
        )
    try:
        target_dir = _resolve_safe_project_path(project_root, asset_dir_rel)
    except PermissionError as exc:
        return None, None, _err(
            "PATH_OUT_OF_SCOPE",
            str(exc),
            stage="mesh.undo",
            data={"draftId": draft_id, "assetDir": asset_dir_rel},
        )
    root_res = project_root.resolve()
    assets_base = (root_res / ".gamecraft" / "assets").resolve()
    if assets_base not in target_dir.parents:
        return None, None, _err(
            "PATH_OUT_OF_SCOPE",
            f"撤销目标目录不在 .gamecraft/assets/ 内，已拒绝删除：{asset_dir_rel}",
            stage="mesh.undo",
            data={"draftId": draft_id, "assetDir": asset_dir_rel},
        )

    expected_map: dict[str, dict[str, Any]] = {}
    for entry in manifest:
        if not isinstance(entry, dict):
            return None, None, _err(
                "MISSING_ARTIFACT_MANIFEST",
                f"草稿 {draft_id} 产物清单条目损坏，已保守拒绝删除磁盘文件。",
                stage="mesh.undo",
                data={"draftId": draft_id, "assetDir": asset_dir_rel},
            )
        rel = str(entry.get("relPath") or "").strip().replace("\\", "/")
        sha = str(entry.get("sha256") or "").strip().lower()
        sz = entry.get("size")
        if not rel or not sha or isinstance(sz, bool) or not isinstance(sz, int) or sz < 0:
            return None, None, _err(
                "MISSING_ARTIFACT_MANIFEST",
                f"草稿 {draft_id} 产物清单字段不完整，已保守拒绝删除磁盘文件。",
                stage="mesh.undo",
                data={"draftId": draft_id, "assetDir": asset_dir_rel},
            )
        expected_map[rel] = {"sha256": sha, "size": sz}

    # Check if any other draft references this directory or any file in the manifest
    shared_refs: list[str] = []
    norm_dir = target_dir.relative_to(root_res).as_posix().rstrip("/") + "/"
    all_drafts = store._state.get("drafts") or {}
    for other_id, other in all_drafts.items():
        if other_id == draft_id or not isinstance(other, dict):
            continue
        ms = other.get("meshSource") if isinstance(other.get("meshSource"), dict) else {}
        for ref_key in ("glbPath", "recipePath", "editableSourcePath", "previewImagePath", "supersededGlbPath"):
            rv = str(ms.get(ref_key) or "").strip().replace("\\", "/")
            if rv and (rv in expected_map or rv.startswith(norm_dir)):
                shared_refs.append(other_id)
                break
        if other_id not in shared_refs:
            for item in ms.get("generatedArtifacts") or []:
                if isinstance(item, dict):
                    rv = str(item.get("relPath") or "").strip().replace("\\", "/")
                    if rv in expected_map or rv.startswith(norm_dir):
                        shared_refs.append(other_id)
                        break
    if shared_refs:
        return None, None, _err(
            "SHARED_ARTIFACT_REFERENCED",
            f"生成产物正被其他草稿引用（{', '.join(sorted(set(shared_refs))[:5])}），已保留全部文件与目录。",
            stage="mesh.undo",
            data={
                "draftId": draft_id,
                "assetDir": asset_dir_rel,
                "sharedDraftIds": sorted(set(shared_refs)),
                "preservedFiles": sorted(expected_map.keys()),
            },
        )

    # Scan actual disk tree inside target_dir (never recursively delete unknown/modified files!)
    if not target_dir.exists():
        # Directory already gone; allow safe draft removal with empty delete list
        return [], target_dir, None

    actual_files: dict[str, Path] = {}
    extra_files: list[str] = []
    for disk_item in sorted(target_dir.rglob("*"), key=lambda p: p.as_posix()):
        if disk_item.is_symlink():
            extra_files.append(disk_item.relative_to(root_res).as_posix())
            continue
        if disk_item.is_file():
            rel = disk_item.relative_to(root_res).as_posix()
            actual_files[rel] = disk_item
            if rel not in expected_map:
                extra_files.append(rel)

    if extra_files:
        return None, None, _err(
            "EXTRA_USER_FILES_PRESENT",
            f"产物目录中存在非本次生成的新增文件（{', '.join(extra_files[:6])}），已拒绝删除并完整保留目录与草稿。",
            stage="mesh.undo",
            data={
                "draftId": draft_id,
                "assetDir": asset_dir_rel,
                "extraFiles": extra_files,
                "preservedFiles": sorted(actual_files.keys()),
            },
        )

    modified_files: list[str] = []
    files_to_delete: list[Path] = []
    for rel, exp in expected_map.items():
        disk_path = actual_files.get(rel)
        if disk_path is None:
            # Verify path resolves inside target_dir
            modified_files.append(f"{rel} (missing)")
            continue
        try:
            raw = disk_path.read_bytes()
        except OSError:
            modified_files.append(f"{rel} (unreadable)")
            continue
        actual_sha = hashlib.sha256(raw).hexdigest()
        if len(raw) != exp["size"] or actual_sha != exp["sha256"]:
            modified_files.append(rel)
            continue
        files_to_delete.append(disk_path)

    if modified_files:
        return None, None, _err(
            "MANUAL_ARTIFACT_MODIFIED",
            f"检测到生成产物已被人工修改或缺失（{', '.join(modified_files[:6])}），已拒绝删除并完整保留所有文件与草稿。",
            stage="mesh.undo",
            data={
                "draftId": draft_id,
                "assetDir": asset_dir_rel,
                "modifiedFiles": modified_files,
                "preservedFiles": sorted(actual_files.keys()),
            },
        )

    return files_to_delete, target_dir, None


def _handle_undo(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Internal host-only undo handler invoked by transactions.undo_in_lock (never exposed to LLM)."""
    boundary_err = _check_commit_boundary(ctx, "mesh.undo")
    if boundary_err is not None:
        return boundary_err

    pid, project_root, scope_err = _resolve_project_scope(ctx, require_root=False)
    if scope_err is not None:
        return scope_err
    try:
        tok = _decode_undo_token(args.get("undoToken"))
    except ValueError as exc:
        return _err("INVALID_UNDO_TOKEN", str(exc), stage="mesh.undo")

    if str(tok.get("projectId") or "").strip() != pid:
        return _err("WRONG_PROJECT", "撤销凭据不属于当前工程，已拒绝跨工程撤销。", stage="mesh.undo")

    try:
        store = _store(ctx)
        if hasattr(store, "reload_state"):
            store.reload_state()
    except Exception as exc:
        return _err("STORE_UNAVAILABLE", str(exc), stage="mesh.undo")

    draft_id = str(tok.get("draftId") or "").strip()
    kind = tok["kind"]
    if kind == "mesh_generate":
        expected_vid = str(tok.get("expectedVersionId") or "").strip()
        asset_dir_rel = str(tok.get("assetDir") or "").strip()
        draft, denied = _check_draft_access(store, draft_id, pid)
        if denied is not None or draft is None:
            return denied or _err("DRAFT_NOT_FOUND", f"未找到草稿：{draft_id}", stage="mesh.undo")
        if str(draft.get("versionId") or "") != expected_vid:
            return _err(
                "VERSION_CONFLICT",
                f"草稿 {draft_id} 已被后续修改（当前 {draft.get('versionId')}，期望 {expected_vid}），已保留现场。",
                stage="mesh.undo",
            )
        # Prefer token manifest; fall back to draft meshSource manifest only if identical
        manifest = tok.get("generatedArtifacts")
        if not manifest:
            ms = draft.get("meshSource") if isinstance(draft.get("meshSource"), dict) else {}
            manifest = ms.get("generatedArtifacts")

        # P0-A: Strictly forbid unconditional shutil.rmtree! Verify exact disk tree BEFORE mutating draft or disk.
        files_to_delete: list[Path] = []
        target_dir: Path | None = None
        if asset_dir_rel:
            if project_root is None:
                return _err(
                    "SCOPE_CHANGED",
                    "缺少工程根目录，无法校验生成产物完整性，已保守拒绝撤销删除。",
                    stage="mesh.undo",
                    data={"draftId": draft_id, "assetDir": asset_dir_rel},
                )
            checked_files, checked_dir, art_err = _check_artifact_manifest_for_undo(
                project_root=project_root,
                asset_dir_rel=asset_dir_rel,
                manifest=manifest,
                draft_id=draft_id,
                store=store,
            )
            if art_err is not None:
                return art_err
            files_to_delete = checked_files or []
            target_dir = checked_dir

        if hasattr(store, "archive_or_delete_draft"):
            res = store.archive_or_delete_draft(
                draft_id,
                expected_version_id=expected_vid,
                project_id=pid,
            )
            if not res.get("ok"):
                return _err(
                    str(res.get("code") or res.get("error") or "UNDO_CONFLICT").upper(),
                    str(res.get("message") or res.get("error") or "草稿已被修改，无法自动撤销。"),
                    stage="mesh.undo",
                    data=dict(res),
                )
        else:
            with store._lock:
                store._state.get("drafts", {}).pop(draft_id, None)
                store._save()

        # Delete ONLY exact verified manifest files, then remove subdirectories/job dir ONLY if strictly empty.
        deleted_files: list[str] = []
        delete_errors: list[str] = []
        root_res = project_root.resolve() if project_root is not None else None
        for fpath in files_to_delete:
            try:
                if fpath.is_file():
                    fpath.unlink()
                    if root_res is not None:
                        deleted_files.append(fpath.relative_to(root_res).as_posix())
                    else:
                        deleted_files.append(fpath.name)
            except OSError as exc:
                delete_errors.append(f"{fpath.name}: {exc}")

        if target_dir is not None and target_dir.is_dir():
            # Clean empty nested dirs bottom-up, never rmtree
            for subdir in sorted(
                (p for p in target_dir.rglob("*") if p.is_dir()),
                key=lambda p: len(p.parts),
                reverse=True,
            ):
                try:
                    if not any(subdir.iterdir()):
                        subdir.rmdir()
                except OSError:
                    pass
            try:
                if not any(target_dir.iterdir()):
                    target_dir.rmdir()
            except OSError:
                pass

        if delete_errors:
            return _err(
                "ARTIFACT_CLEANUP_PARTIAL",
                f"草稿 {draft_id} 已撤回，但部分产物文件清理失败：{', '.join(delete_errors[:4])}",
                stage="mesh.undo",
                data={
                    "draftId": draft_id,
                    "deletedFiles": deleted_files,
                    "deleteErrors": delete_errors,
                    "undoneKind": "mesh_generate",
                },
                extra={"mutated": True, "verified": False, "status": "partial"},
            )
        return _ok(
            f"已撤回网格生成草稿 {draft_id} 并安全清理 {len(deleted_files)} 个未修改生成产物。",
            {"draftId": draft_id, "deletedFiles": deleted_files, "undoneKind": "mesh_generate"},
            mutated=True,
            verified=True,
            status="verified",
        )

    if kind == "mesh_generate_version":
        target_vid = str(tok.get("targetVersionId") or "").strip()
        expected_cur_vid = str(tok.get("expectedCurrentVersionId") or "").strip()
        asset_dir_rel = str(tok.get("assetDir") or "").strip()
        draft, denied = _check_draft_access(store, draft_id, pid)
        if denied is not None or draft is None:
            return denied or _err("DRAFT_NOT_FOUND", f"未找到草稿：{draft_id}", stage="mesh.undo")
        if str(draft.get("versionId") or "") != expected_cur_vid:
            return _err(
                "VERSION_CONFLICT",
                f"草稿 {draft_id} 已被后续修改（当前 {draft.get('versionId')}，期望 {expected_cur_vid}），已保留现场。",
                stage="mesh.undo",
            )
        manifest = tok.get("generatedArtifacts")
        if not manifest:
            ms = draft.get("meshSource") if isinstance(draft.get("meshSource"), dict) else {}
            manifest = ms.get("generatedArtifacts")

        files_to_delete: list[Path] = []
        target_dir: Path | None = None
        if asset_dir_rel:
            if project_root is None:
                return _err(
                    "SCOPE_CHANGED",
                    "缺少工程根目录，无法校验迭代产物完整性，已保守拒绝撤销删除。",
                    stage="mesh.undo",
                    data={"draftId": draft_id, "assetDir": asset_dir_rel},
                )
            checked_files, checked_dir, art_err = _check_artifact_manifest_for_undo(
                project_root=project_root,
                asset_dir_rel=asset_dir_rel,
                manifest=manifest,
                draft_id=draft_id,
                store=store,
            )
            if art_err is not None:
                return art_err
            files_to_delete = checked_files or []
            target_dir = checked_dir

        res = store.rollback_mesh_version(
            draft_id,
            target_version_id=target_vid,
            expected_current_version_id=expected_cur_vid,
            project_id=pid,
        )
        if not res.get("ok"):
            return _err(
                str(res.get("code") or res.get("error") or "UNDO_CONFLICT").upper(),
                str(res.get("message") or res.get("error") or "草稿版本已变化，无法自动撤销。"),
                stage="mesh.undo",
                data=dict(res),
            )
        new_vid = str(res.get("versionId") or "")

        deleted_files: list[str] = []
        delete_errors: list[str] = []
        root_res = project_root.resolve() if project_root is not None else None
        for fpath in files_to_delete:
            try:
                if fpath.is_file():
                    fpath.unlink()
                    if root_res is not None:
                        deleted_files.append(fpath.relative_to(root_res).as_posix())
                    else:
                        deleted_files.append(fpath.name)
            except OSError as exc:
                delete_errors.append(f"{fpath.name}: {exc}")

        if target_dir is not None and target_dir.is_dir():
            for subdir in sorted(
                (p for p in target_dir.rglob("*") if p.is_dir()),
                key=lambda p: len(p.parts),
                reverse=True,
            ):
                try:
                    if not any(subdir.iterdir()):
                        subdir.rmdir()
                except OSError:
                    pass
            try:
                if not any(target_dir.iterdir()):
                    target_dir.rmdir()
            except OSError:
                pass

        if delete_errors:
            return _err(
                "ARTIFACT_CLEANUP_PARTIAL",
                f"草稿 {draft_id} 已恢复至 {target_vid}，但部分迭代产物清理失败：{', '.join(delete_errors[:4])}",
                stage="mesh.undo",
                data={
                    "draftId": draft_id,
                    "restoredFromVersionId": target_vid,
                    "versionId": new_vid,
                    "deletedFiles": deleted_files,
                    "deleteErrors": delete_errors,
                    "undoneKind": "mesh_generate_version",
                },
                extra={"mutated": True, "verified": False, "status": "partial"},
            )
        return _ok(
            f"已撤回草稿 {draft_id} 的同草稿网格迭代，恢复至 {target_vid} 快照（新版本 {new_vid}），并安全清理 {len(deleted_files)} 个未修改迭代产物。",
            {
                "draftId": draft_id,
                "restoredFromVersionId": target_vid,
                "versionId": new_vid,
                "deletedFiles": deleted_files,
                "undoneKind": "mesh_generate_version",
            },
            mutated=True,
            verified=True,
            status="verified",
        )

    # kind == "material_patch"
    target_vid = str(tok.get("targetVersionId") or "").strip()
    expected_cur_vid = str(tok.get("expectedCurrentVersionId") or "").strip()
    if hasattr(store, "rollback_material_version"):
        res = store.rollback_material_version(
            draft_id,
            target_version_id=target_vid,
            expected_current_version_id=expected_cur_vid,
            project_id=pid,
        )
        if not res.get("ok"):
            return _err(
                str(res.get("code") or res.get("error") or "UNDO_CONFLICT").upper(),
                str(res.get("message") or res.get("error") or "材质版本已变化，无法自动撤销。"),
                stage="mesh.undo",
                data=dict(res),
            )
        new_vid = str(res.get("versionId") or "")
    else:
        draft, denied = _check_draft_access(store, draft_id, pid)
        if denied is not None or draft is None:
            return denied or _err("DRAFT_NOT_FOUND", f"未找到草稿：{draft_id}", stage="mesh.undo")
        if str(draft.get("versionId") or "") != expected_cur_vid:
            return _err(
                "VERSION_CONFLICT",
                f"草稿 {draft_id} 已被后续修改（当前 {draft.get('versionId')}，期望 {expected_cur_vid}），已保留人工修改。",
                stage="mesh.undo",
            )
        with store._lock:
            stored = store._state.get("drafts", {}).get(draft_id)
            if stored is None:
                return _err("DRAFT_NOT_FOUND", f"未找到草稿：{draft_id}", stage="mesh.undo")
            store._ensure_draft_meta(stored)
            prev = next((v for v in stored.get("versions") or [] if v.get("versionId") == target_vid), None)
            if prev is None:
                return _err("VERSION_NOT_FOUND", f"未找到历史版本 {target_vid}。", stage="mesh.undo")
            st = copy.deepcopy(prev.get("state") or {})
            stored["materials"] = copy.deepcopy(st.get("materials") or {})
            if "toonProfile" in st:
                stored["toonProfile"] = copy.deepcopy(st.get("toonProfile"))
            else:
                stored.pop("toonProfile", None)
            if "colorHex" in st:
                stored["colorHex"] = st["colorHex"]
            for p in stored.get("parts") or []:
                if not isinstance(p, dict):
                    continue
                mid = str(p.get("material") or p.get("materialId") or "").strip()
                slot = (stored.get("materials") or {}).get(mid) if mid else None
                if isinstance(slot, dict) and slot.get("shading") is not None:
                    p["toonProfile"] = copy.deepcopy(
                        {k: slot[k] for k in _TOON_ALLOWED_KEYS if k in slot and slot[k] is not None}
                    )
                elif isinstance(stored.get("toonProfile"), dict):
                    p["toonProfile"] = copy.deepcopy(stored["toonProfile"])
                else:
                    p.pop("toonProfile", None)
            ver_num = len(stored["versions"]) + 1
            new_vid = f"v{ver_num}_{uuid.uuid4().hex[:6]}"
            stored["previousVersionId"] = expected_cur_vid
            stored["versionId"] = new_vid
            stored["revision"] = max(1, int(stored.get("revision") or 1)) + 1
            stored["versions"].append(
                {
                    "versionId": new_vid,
                    "versionNumber": ver_num,
                    "revision": stored["revision"],
                    "label": f"undo_to_{target_vid}",
                    "note": f"撤回材质修改并恢复至 {target_vid}",
                    "author": "undo",
                    "savedAt": _now_iso(),
                    "state": store._snapshot_draft_state(stored),
                }
            )
            stored["previewRendered"] = False
            stored["studioApplied"] = False
            stored["updatedAt"] = _now_iso()
            store._save()
    return _ok(
        f"已撤回草稿 {draft_id} 的材质修改并恢复至 {target_vid} 快照（新版本 {new_vid}）。",
        {"draftId": draft_id, "restoredFromVersionId": target_vid, "versionId": new_vid, "undoneKind": "material_patch"},
        mutated=True,
        verified=True,
        status="verified",
    )


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    raw_args = dict(args or {})
    if name == "mesh.capabilities":
        return await asyncio.to_thread(_handle_capabilities)
    if name == "mesh.inspect_glb":
        return await asyncio.to_thread(_handle_inspect_glb, raw_args, ctx)
    if name == "mesh.generate":
        return await _handle_generate(raw_args, ctx)
    if name == "material.inspect":
        return await asyncio.to_thread(_handle_material_inspect, raw_args, ctx)
    if name == "material.patch":
        return await asyncio.to_thread(_handle_material_patch, raw_args, ctx)
    if name == "mesh.undo":
        return await asyncio.to_thread(_handle_undo, raw_args, ctx)
    return _err("UNKNOWN_TOOL", f"未知的网格/材质工具：{name}", stage=name)
