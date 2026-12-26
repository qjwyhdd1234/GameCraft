"""U2/U3 Map & Spatial Workbench runtime tools (`map.*`).

Exports the uniform runtime tool contract (`TOOLS`, `SCHEMAS`, `DETAILED_SCHEMAS`,
`READS`, `LABELS`, `EFFECTS`, `ROBLOX_EDIT_ONLY`, `invoke`):
- `map.layers`: read-only project-scoped map layers, exclusions, roads, and lock summaries (all 4 platforms).
- `map.scatter_preview`: deterministic seeded local scatter preview with keepout/road/spacing/slope filtering (all 4 platforms, zero Studio writes).
- `map.inspect_region`: read-only live Roblox Studio terrain height/slope/buildable probe (Roblox Edit online only).
- `map.extract_to_workbench`: read one live Studio target object and save it as a project-bound local workbench draft without mutating Studio (Roblox Edit online only).
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import math
import uuid
from pathlib import Path
from typing import Any

from ...engines.asset_vfx_workbench import AssetWorkbenchManager
from ...engines.map_editor import MapEditorEngine
from ...engines.spatial_studio import is_studio_edit_state
from ...engines.studio_bridge import _luau_long_quote
from ..creator_workbench_tools import workbench_service
from .contracts import digest as _digest, encode as _encode

SCHEMA_VERSION = "1.0"

TOOLS: list[tuple[str, str]] = [
    (
        "map.layers",
        "{} read project-scoped map layers, exclusions, road constraints, and locked objects",
    ),
    (
        "map.scatter_preview",
        "{seed:int,region?:[x1,z1,x2,z2],center?:[x,z],radius?:num,assetId?:str,assetIds?:str[],"
        "spacing?:num,density?:num,maxItems?:int,maxSlopeDeg?:num,layer?:str} "
        "deterministic local scatter preview (read-only, zero Studio writes)",
    ),
    (
        "map.inspect_region",
        "{region?:[x1,z1,x2,z2],center?:[x,z],radius?:num,samples?:int} "
        "read live Roblox Studio terrain height, slope, and buildable summary (Edit online only)",
    ),
    (
        "map.extract_to_workbench",
        "{objectId:str,maxParts?:int,allowTruncate?:bool,name?:str,category?:str,tags?:str[]} "
        "extract one Studio object (debugId/GameCraftObjectId/gc_id/GAS_ObjectId/path) and its pivot/parts/constraints into a local editable workbench draft (no Studio mutation)",
    ),
]

SCHEMAS: dict[str, str] = dict(TOOLS)

READS: frozenset[str] = frozenset({"map.layers", "map.scatter_preview", "map.inspect_region"})

ROBLOX_EDIT_ONLY: frozenset[str] = frozenset({"map.inspect_region", "map.extract_to_workbench"})

LABELS: dict[str, str] = {
    "map.layers": "读取地图图层与锁定约束",
    "map.scatter_preview": "本地确定性资产散布预览",
    "map.inspect_region": "读取 Studio 区域地形高度与坡度",
    "map.extract_to_workbench": "取回 Studio 对象至本地工作台草稿",
}

EFFECTS: dict[str, str] = {
    "map.layers": "read",
    "map.scatter_preview": "read",
    "map.inspect_region": "read",
    "map.extract_to_workbench": "create",
}

DETAILED_SCHEMAS: dict[str, dict[str, Any]] = {
    "map.layers": {
        "description": "Read-only summary of current project map layers, layer settings, road exclusion corridors, groups, and locked objects.",
        "args": {},
        "returns": ["projectId", "layers", "layerSettings", "exclusions", "roadCorridors", "lockedObjects", "groups", "assetCount", "presetCount"],
    },
    "map.scatter_preview": {
        "description": "Deterministic seeded local scatter planning preview reusing MapEditorEngine constraints. Zero Studio writes and zero state mutation.",
        "args": {
            "seed": {"type": "integer", "required": True},
            "region": {"type": "array", "required": False, "description": "[x1, z1, x2, z2] world bounds."},
            "bounds": {"type": "array", "required": False, "description": "Alias for region [x1, z1, x2, z2]."},
            "center": {"type": "array", "required": False, "description": "[x, z] or [x, y, z] center used with radius."},
            "radius": {"type": "number", "required": False},
            "assetId": {"type": "string", "required": False},
            "assetIds": {"type": "array", "required": False},
            "spacing": {"type": "number", "required": False},
            "density": {"type": "number", "required": False},
            "maxItems": {"type": "integer", "required": False},
            "maxSlopeDeg": {"type": "number", "required": False},
            "layer": {"type": "string", "required": False},
        },
        "returns": ["planId", "seed", "candidates", "candidateCount", "rejectedCount", "skippedByLocked", "skippedByRoad", "skippedBySpacing", "skippedBySlope", "previewDigest", "studioApplied"],
    },
    "map.inspect_region": {
        "description": "Live Roblox Studio Edit-mode terrain height, slope, and buildable area probe. Distinguishes no_terrain_samples from unbuildable and refuses offline or non-Roblox scopes.",
        "args": {
            "region": {"type": "array", "required": False},
            "center": {"type": "array", "required": False},
            "radius": {"type": "number", "required": False},
            "samples": {"type": "integer", "required": False, "description": "Grid samples per axis (2..8)."},
        },
        "returns": ["region", "terrainStatus", "validTerrainHits", "minHeight", "maxHeight", "avgHeight", "maxSlopeDeg", "meanSlopeDeg", "buildableRatio", "totalCells", "buildableCells", "samples"],
    },
    "map.extract_to_workbench": {
        "description": "Read a single Studio Model/BasePart by exact handle/attribute/path (rejects ambiguous duplicates with candidates) and save it as a project-bound local AssetWorkbench draft without modifying Studio.",
        "args": {
            "objectId": {"type": "string", "required": True, "description": "Prefer debug:<id> handle, GameCraftObjectId, gc_id, or GAS_ObjectId."},
            "maxParts": {"type": "integer", "required": False, "description": "Part limit (1..2048, default 512). Exceeding without allowTruncate returns PART_LIMIT_EXCEEDED."},
            "allowTruncate": {"type": "boolean", "required": False, "description": "Explicitly permit truncation when totalParts > maxParts."},
            "name": {"type": "string", "required": False},
            "category": {"type": "string", "required": False},
            "tags": {"type": "array", "required": False},
        },
        "returns": ["draftId", "versionId", "projectId", "sourceIdentity", "sourceObjectId", "sourcePivot", "sourceFullName", "partCount", "totalParts", "extractedParts", "truncated", "omittedCount", "fidelity", "lossyParts", "constraints", "lockedParts", "localSaved", "studioApplied"],
    },
}


def _ok(summary: str, data: dict[str, Any], *, mutated: bool = False) -> dict[str, Any]:
    return {
        "ok": True,
        "verified": True,
        "mutated": bool(mutated),
        "status": "verified",
        "summary": summary,
        "data": data,
        **data,
    }


def _err(code: str, message: str, *, stage: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = dict(data or {})
    return {
        "ok": False,
        "verified": False,
        "mutated": False,
        "status": "rejected",
        "code": code,
        "errorCode": code,
        "stage": stage,
        "error": message,
        "summary": message,
        "data": payload,
    }


def _require_data_dir(ctx: dict[str, Any], stage: str) -> tuple[Path | None, dict[str, Any] | None]:
    raw = ctx.get("dataDir")
    if raw:
        return Path(raw), None
    root_raw = ctx.get("projectRoot") or ctx.get("root")
    if root_raw:
        return Path(root_raw).resolve() / ".gamecraft", None
    return None, _err("SCOPE_CHANGED", "缺少 dataDir 或 projectRoot，无法确定地图工作台作用域。", stage=stage)


def _scope_item_matches(item: Any, project_id: str) -> bool:
    if not project_id:
        return True
    if not isinstance(item, dict):
        return False
    owner = str(item.get("projectId") or (item.get("meta") or {}).get("projectId") or "").strip()
    return owner in ("", project_id)


def _resolve_region(args: dict[str, Any]) -> tuple[list[float] | None, str]:
    raw = args.get("region") if args.get("region") is not None else args.get("bounds")
    if raw is not None:
        if not isinstance(raw, (list, tuple)) or len(raw) != 4:
            return None, "region/bounds 必须为 [x1, z1, x2, z2] 四个有限数值。"
        try:
            vals = [float(v) for v in raw]
        except (TypeError, ValueError):
            return None, "region/bounds 包含非数值。"
        if not all(math.isfinite(v) for v in vals):
            return None, "region/bounds 必须为有限数值。"
        x1, z1, x2, z2 = min(vals[0], vals[2]), min(vals[1], vals[3]), max(vals[0], vals[2]), max(vals[1], vals[3])
        if (x2 - x1) <= 0.0 or (z2 - z1) <= 0.0:
            return None, "region/bounds 面积必须大于 0。"
        return [x1, z1, x2, z2], ""

    center = args.get("center")
    radius = args.get("radius")
    if center is not None and radius is not None:
        if not isinstance(center, (list, tuple)) or len(center) not in (2, 3):
            return None, "center 必须为 [x, z] 或 [x, y, z]。"
        try:
            cx = float(center[0])
            cz = float(center[-1])
            r = float(radius)
        except (TypeError, ValueError):
            return None, "center/radius 包含非数值。"
        if not all(math.isfinite(v) for v in (cx, cz, r)) or r <= 0.0:
            return None, "center 必须有限且 radius 必须大于 0。"
        return [cx - r, cz - r, cx + r, cz + r], ""

    return None, "请提供 region ([x1,z1,x2,z2]) 或 center + radius。"


def _check_commit_boundary(ctx: dict[str, Any], stage: str) -> dict[str, Any] | None:
    ctx_ok = ctx.get("context_ok")
    if callable(ctx_ok):
        try:
            if not ctx_ok():
                return _err("SCOPE_CHANGED", "工程或会话作用域已失效，已拒绝写入。", stage=stage)
        except Exception as exc:
            return _err("SCOPE_CHANGED", f"作用域校验失败：{exc}", stage=stage)
    boundary = ctx.get("_checkCommitBoundary")
    if callable(boundary):
        try:
            verdict = boundary()
            if verdict is False:
                return _err("SCOPE_CHANGED", "提交边界校验拒绝，已取消写入。", stage=stage)
            if isinstance(verdict, dict) and verdict.get("ok") is False:
                return _err(
                    str(verdict.get("code") or verdict.get("errorCode") or "SCOPE_CHANGED"),
                    str(verdict.get("error") or verdict.get("message") or "提交边界校验拒绝。"),
                    stage=stage,
                )
        except Exception as exc:
            return _err("SCOPE_CHANGED", f"提交边界校验异常：{exc}", stage=stage)
    return None


def _parse_luau_reply(raw: Any) -> dict[str, Any] | None:
    """Parse a Studio execute_luau reply from dict, JSON string, or @@GAS_JSON@@-wrapped string."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if "@@GAS_JSON@@" in text and "@@END_GAS_JSON@@" in text:
        start = text.rfind("@@GAS_JSON@@") + len("@@GAS_JSON@@")
        end = text.find("@@END_GAS_JSON@@", start)
        if end != -1:
            text = text[start:end].strip()
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _normalize_luau_array(val: Any) -> list[Any]:
    """Convert a Lua list or strict 1..N numeric-key dict into a Python list.

    Rejects gapped numeric keys (e.g. {"1": a, "3": c}), mixed keys, or non-sequence types.
    """
    if isinstance(val, (list, tuple)):
        return [_normalize_luau_value(item) for item in val]
    if isinstance(val, dict):
        if not val:
            return []
        keys = list(val.keys())
        n = len(keys)
        expected = {str(i) for i in range(1, n + 1)}
        actual: set[str] = set()
        for k in keys:
            if not isinstance(k, str) or not k.isdigit():
                raise ValueError(f"Non-numeric array key in Luau payload: {k!r}")
            actual.add(k)
        if actual != expected:
            raise ValueError(f"Non-contiguous Luau numeric-key array: {sorted(actual)} != {sorted(expected)}")
        return [_normalize_luau_value(val[str(i)]) for i in range(1, n + 1)]
    raise ValueError(f"Expected list or 1..N numeric-key dict, got {type(val).__name__}")


def _normalize_luau_value(val: Any) -> Any:
    """Recursively normalize only contiguous 1..N numeric-key dicts inside nested values."""
    if isinstance(val, (list, tuple)):
        return [_normalize_luau_value(item) for item in val]
    if isinstance(val, dict):
        if val and all(isinstance(k, str) and k.isdigit() for k in val.keys()):
            n = len(val)
            if set(val.keys()) == {str(i) for i in range(1, n + 1)}:
                return [_normalize_luau_value(val[str(i)]) for i in range(1, n + 1)]
        return {k: _normalize_luau_value(v) for k, v in val.items()}
    return val


def _normalize_vector(val: Any, length: int, *, field_name: str) -> list[float]:
    arr = _normalize_luau_array(val)
    if len(arr) != length:
        raise ValueError(f"{field_name} expected {length} numbers, got {len(arr)}")
    out: list[float] = []
    for item in arr:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError(f"{field_name} contains non-numeric element: {item!r}")
        fval = float(item)
        if not math.isfinite(fval):
            raise ValueError(f"{field_name} contains non-finite number: {item!r}")
        out.append(fval)
    return out


def _require_roblox_edit_online(agent: Any, ctx: dict[str, Any], stage: str) -> tuple[Any, str, dict[str, Any] | None]:
    engine_kind = str(ctx.get("engineKind") or "").strip().lower()
    if engine_kind != "roblox":
        return None, "", _err("ENGINE_MISMATCH", f"{stage} 仅在 Roblox Edit 工程中可用（当前引擎：{engine_kind or 'unknown'}）。", stage=stage)
    if not ctx.get("allowStudio"):
        return None, "", _err("STUDIO_DISABLED", "未开启 Roblox Studio 实时访问权限。", stage=stage)
    studio_mode = str(ctx.get("studioMode") or "Edit").strip()
    if studio_mode != "Edit":
        return None, "", _err("STUDIO_NOT_IN_EDIT_MODE", f"{stage} 仅支持 Edit 模式（当前：{studio_mode}）。", stage=stage)
    studio_id = str(ctx.get("studioId") or "").strip()
    bridge = ctx.get("bridge") or getattr(agent, "studio_bridge", None) or getattr(agent, "bridge", None)
    if bridge is None or not studio_id:
        return None, "", _err("STUDIO_OFFLINE", "Roblox Studio 未连接或缺少有效的 studioId。", stage=stage)
    return bridge, studio_id, None


def _handle_layers(ctx: dict[str, Any]) -> dict[str, Any]:
    pid = str(ctx.get("projectId") or "").strip()
    data_dir, derr = _require_data_dir(ctx, "map.layers")
    if derr is not None or data_dir is None:
        return derr or _err("SCOPE_CHANGED", "缺少有效 dataDir。", stage="map.layers")

    eng = MapEditorEngine(data_dir)
    snap = eng.snapshot_state(project_id=pid)
    locked_raw = snap.get("lockedObjects") or {}
    locked_filtered = {
        str(k): dict(v)
        for k, v in locked_raw.items()
        if _scope_item_matches(v, pid)
    }
    roads_raw = snap.get("roadCorridors") or []
    roads_filtered = [dict(r) for r in roads_raw if _scope_item_matches(r, pid)]
    groups_raw = snap.get("groups") or {}
    groups_filtered = {
        str(k): dict(v)
        for k, v in groups_raw.items()
        if _scope_item_matches(v, pid)
    }

    exclusions: list[dict[str, Any]] = []
    for oid, info in sorted(locked_filtered.items()):
        exclusions.append(
            {
                "kind": "locked_object",
                "id": oid,
                "name": str(info.get("name") or oid),
                "pos": list(info.get("pos") or [0.0, 0.0, 0.0]),
                "radius": float(info.get("radius") or 8.0),
            }
        )
    for cor in roads_filtered:
        exclusions.append(
            {
                "kind": "road_corridor",
                "id": str(cor.get("id") or ""),
                "width": float(cor.get("width") or 8.0),
                "pointCount": len(cor.get("points") or []),
            }
        )

    data = {
        "projectId": pid,
        "layers": list(snap.get("layers") or []),
        "layerSettings": dict(snap.get("layerSettings") or {}),
        "lockedObjects": locked_filtered,
        "lockedCount": len(locked_filtered),
        "roadCorridors": roads_filtered,
        "roadCorridorCount": len(roads_filtered),
        "groups": groups_filtered,
        "exclusions": exclusions,
        "assetCount": int(snap.get("assetCount") or 0),
        "presetCount": int(snap.get("presetCount") or 0),
        "batchCount": len(snap.get("batches") or []),
        "terrainHistoryCount": len(snap.get("terrainHistory") or []),
    }
    return _ok(
        f"已读取地图图层（{len(data['layers'])} 层，{data['lockedCount']} 锁定项，{data['roadCorridorCount']} 道路约束）。",
        data,
        mutated=False,
    )


def _handle_scatter_preview(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    pid = str(ctx.get("projectId") or "").strip()
    data_dir, derr = _require_data_dir(ctx, "map.scatter_preview")
    if derr is not None or data_dir is None:
        return derr or _err("SCOPE_CHANGED", "缺少有效 dataDir。", stage="map.scatter_preview")

    raw_seed = args.get("seed", 42)
    if isinstance(raw_seed, bool) or not isinstance(raw_seed, int):
        return _err("INVALID_ARGUMENT", "seed 必须为显式整数。", stage="map.scatter_preview")

    region, reg_err = _resolve_region(args)
    if region is None:
        return _err("INVALID_ARGUMENT", reg_err, stage="map.scatter_preview")

    raw_ids = args.get("assetIds")
    if raw_ids is None and args.get("assetId"):
        raw_ids = [str(args["assetId"]).strip()]
    if not isinstance(raw_ids, list) or not raw_ids or not all(isinstance(x, str) and x.strip() for x in raw_ids):
        return _err("INVALID_ARGUMENT", "请提供有效的 assetId 或 assetIds 列表。", stage="map.scatter_preview")
    asset_ids = [x.strip() for x in raw_ids]

    raw_spacing = args.get("spacing", args.get("minSpacing", 6.0))
    try:
        min_spacing = float(raw_spacing)
        density = float(args.get("density", 0.012))
    except (TypeError, ValueError):
        return _err("INVALID_ARGUMENT", "spacing/density 必须为有限数值。", stage="map.scatter_preview")
    if not (math.isfinite(min_spacing) and min_spacing >= 0.0 and math.isfinite(density) and density > 0.0):
        return _err("INVALID_ARGUMENT", "spacing 必须 >= 0 且 density 必须 > 0。", stage="map.scatter_preview")

    raw_max_items = args.get("maxItems", 60)
    if isinstance(raw_max_items, bool) or not isinstance(raw_max_items, int) or not (1 <= raw_max_items <= 500):
        return _err("INVALID_ARGUMENT", "maxItems 必须为 1..500 的整数。", stage="map.scatter_preview")

    max_slope_deg: float | None = None
    if args.get("maxSlopeDeg") is not None:
        try:
            max_slope_deg = float(args["maxSlopeDeg"])
        except (TypeError, ValueError):
            return _err("INVALID_ARGUMENT", "maxSlopeDeg 必须为数值。", stage="map.scatter_preview")
        if not (math.isfinite(max_slope_deg) and 0.0 <= max_slope_deg <= 90.0):
            return _err("INVALID_ARGUMENT", "maxSlopeDeg 必须在 0..90 度之间。", stage="map.scatter_preview")

    layer = str(args.get("layer") or "foliage").strip() or "foliage"
    eng = MapEditorEngine(data_dir)
    # Filter locked objects strictly to current project scope without mutating disk state.
    raw_state = eng._load()
    foreign_keepout_ids = {
        str(k)
        for k, v in (raw_state.get("lockedObjects") or {}).items()
        if not _scope_item_matches(v, pid)
    }
    est = eng.estimate_scatter(
        region=region,
        asset_ids=asset_ids,
        density=density,
        min_spacing=min_spacing,
        seed=raw_seed,
        max_items=raw_max_items,
        layer=layer,
    )
    if not est.get("ok"):
        return _err("INVALID_ARGUMENT", str(est.get("error") or "散布预览计算失败。"), stage="map.scatter_preview")

    # Optional explicit slope map filtering (never fabricates terrain slope data).
    slope_checked = False
    skipped_by_slope = 0
    slope_samples = args.get("slopeSamples")
    candidates = list(est.get("placements") or [])
    skipped_items = list(est.get("skippedItems") or [])
    if max_slope_deg is not None and isinstance(slope_samples, list) and slope_samples:
        slope_checked = True
        kept: list[dict[str, Any]] = []
        for cand in candidates:
            px, pz = float(cand["pos"][0]), float(cand["pos"][2])
            nearest = min(
                (s for s in slope_samples if isinstance(s, dict) and "x" in s and "z" in s and "slopeDeg" in s),
                key=lambda s: math.hypot(px - float(s["x"]), pz - float(s["z"])),
                default=None,
            )
            if nearest is not None and float(nearest["slopeDeg"]) > max_slope_deg:
                skipped_by_slope += 1
                if len(skipped_items) < 64:
                    skipped_items.append(
                        {
                            "reason": "max_slope",
                            "pos": list(cand["pos"]),
                            "slopeDeg": round(float(nearest["slopeDeg"]), 2),
                            "maxSlopeDeg": max_slope_deg,
                        }
                    )
                continue
            kept.append(cand)
        candidates = kept

    plan_digest = hashlib.sha256(
        json.dumps(
            {
                "projectId": pid,
                "seed": raw_seed,
                "region": region,
                "assetIds": asset_ids,
                "previewDigest": est.get("previewDigest"),
                "maxSlopeDeg": max_slope_deg,
                "candidateCount": len(candidates),
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:12]
    plan_id = f"plan_{raw_seed}_{plan_digest}"

    rejected_total = (
        int(est.get("skippedByLocked") or 0)
        + int(est.get("skippedByRoad") or 0)
        + int(est.get("skippedBySpacing") or 0)
        + skipped_by_slope
    )
    data = {
        "projectId": pid,
        "planId": plan_id,
        "seed": raw_seed,
        "region": region,
        "assetIds": asset_ids,
        "spacing": min_spacing,
        "density": density,
        "maxSlopeDeg": max_slope_deg,
        "slopeChecked": slope_checked,
        "candidates": candidates,
        "candidateCount": len(candidates),
        "rejectedCount": rejected_total,
        "skippedByLocked": int(est.get("skippedByLocked") or 0),
        "skippedByRoad": int(est.get("skippedByRoad") or 0),
        "skippedBySpacing": int(est.get("skippedBySpacing") or 0),
        "skippedBySlope": skipped_by_slope,
        "skippedItems": skipped_items,
        "ignoredForeignLocks": len(foreign_keepout_ids),
        "estimatedTriangles": sum(int(c.get("triangles") or 0) for c in candidates),
        "performanceTier": est.get("performanceTier"),
        "previewDigest": est.get("previewDigest"),
        "studioApplied": False,
    }
    return _ok(
        f"已生成确定性散布预览 {plan_id}（候选 {len(candidates)} 个，剔除 {rejected_total} 次，未写入 Studio）。",
        data,
        mutated=False,
    )


_INSPECT_REGION_LUAU = r"""
local HttpService = game:GetService("HttpService")
local region = q.region
local gridN = math.clamp(math.floor(tonumber(q.samples) or 4), 2, 8)
local x1, z1, x2, z2 = region[1], region[2], region[3], region[4]
local rp = RaycastParams.new()
rp.FilterType = Enum.RaycastFilterType.Include
rp.FilterDescendantsInstances = {workspace.Terrain}
rp.IgnoreWater = false

local samples = {}
local minH, maxH, sumH = math.huge, -math.huge, 0
local maxSlope, sumSlope, buildable = 0, 0, 0
local total = 0

for ix = 0, gridN - 1 do
    for iz = 0, gridN - 1 do
        local fx = gridN > 1 and (ix / (gridN - 1)) or 0.5
        local fz = gridN > 1 and (iz / (gridN - 1)) or 0.5
        local px = x1 + (x2 - x1) * fx
        local pz = z1 + (z2 - z1) * fz
        local hit = workspace:Raycast(Vector3.new(px, 500, pz), Vector3.new(0, -1000, 0), rp)
        total = total + 1
        if hit then
            local h = hit.Position.Y
            local ny = math.clamp(hit.Normal.Y, -1, 1)
            local slope = math.deg(math.acos(ny))
            if h < minH then minH = h end
            if h > maxH then maxH = h end
            sumH = sumH + h
            if slope > maxSlope then maxSlope = slope end
            sumSlope = sumSlope + slope
            local isBuild = slope <= 30.0
            if isBuild then buildable = buildable + 1 end
            table.insert(samples, {
                x = math.floor(px * 100 + 0.5) / 100,
                y = math.floor(h * 100 + 0.5) / 100,
                z = math.floor(pz * 100 + 0.5) / 100,
                slopeDeg = math.floor(slope * 100 + 0.5) / 100,
                buildable = isBuild,
            })
        end
    end
end

local validCount = #samples
return "@@GAS_JSON@@" .. HttpService:JSONEncode({
    ok = true,
    request = q.request,
    region = region,
    totalCells = total,
    validCells = validCount,
    buildableCells = buildable,
    buildableRatio = total > 0 and (math.floor((buildable / total) * 10000 + 0.5) / 10000) or 0,
    minHeight = validCount > 0 and (math.floor(minH * 100 + 0.5) / 100) or nil,
    maxHeight = validCount > 0 and (math.floor(maxH * 100 + 0.5) / 100) or nil,
    avgHeight = validCount > 0 and (math.floor((sumH / validCount) * 100 + 0.5) / 100) or nil,
    maxSlopeDeg = validCount > 0 and (math.floor(maxSlope * 100 + 0.5) / 100) or 0,
    meanSlopeDeg = validCount > 0 and (math.floor((sumSlope / validCount) * 100 + 0.5) / 100) or 0,
    samples = samples,
}) .. "@@END_GAS_JSON@@"
"""

_EXTRACT_OBJECT_LUAU = r"""
local HttpService = game:GetService("HttpService")
local targetId = tostring(q.objectId or "")
local maxParts = math.clamp(math.floor(tonumber(q.maxParts) or 512), 1, 2048)
local allowTruncate = (q.allowTruncate == true)

local function getDebugId(o)
    local ok, id = pcall(function() return o:GetDebugId(32) end)
    return ok and tostring(id or "") or ""
end
local function getHandle(o)
    local d = getDebugId(o)
    return d ~= "" and ("debug:" .. d) or ""
end
local function getAttrStr(o, key)
    local ok, v = pcall(function() return o:GetAttribute(key) end)
    if ok and type(v) == "string" and v ~= "" then return v end
    return ""
end
local function countBaseParts(o)
    local n = 0
    if o:IsA("BasePart") then n = 1 end
    for _, d in ipairs(o:GetDescendants()) do
        if d:IsA("BasePart") then n = n + 1 end
    end
    return n
end
local function candEntry(o)
    local d = getDebugId(o)
    local pv
    if o:IsA("Model") then
        local cf = o:GetPivot()
        pv = {cf.X, cf.Y, cf.Z}
    else
        pv = {o.CFrame.X, o.CFrame.Y, o.CFrame.Z}
    end
    return {
        debugId = d,
        handle = d ~= "" and ("debug:" .. d) or "",
        gcId = getAttrStr(o, "GameCraftObjectId") ~= "" and getAttrStr(o, "GameCraftObjectId") or getAttrStr(o, "gc_id"),
        gasObjectId = getAttrStr(o, "GAS_ObjectId"),
        name = o.Name,
        fullName = o:GetFullName(),
        className = o.ClassName,
        pivot = pv,
        partCount = countBaseParts(o),
    }
end

-- Priority-ordered disambiguation: never silently pick the first duplicate.
local mDebug, mAttr, mFull, mName = {}, {}, {}, {}
for _, d in ipairs(workspace:GetDescendants()) do
    if d:IsA("Model") or d:IsA("BasePart") then
        local dbg = getDebugId(d)
        local hdl = dbg ~= "" and ("debug:" .. dbg) or ""
        if targetId ~= "" and (hdl == targetId or (dbg ~= "" and dbg == targetId)) then
            table.insert(mDebug, d)
        elseif targetId ~= "" and (
            getAttrStr(d, "GameCraftObjectId") == targetId
            or getAttrStr(d, "gc_id") == targetId
            or getAttrStr(d, "GAS_ObjectId") == targetId
        ) then
            table.insert(mAttr, d)
        elseif targetId ~= "" and d:GetFullName() == targetId then
            table.insert(mFull, d)
        elseif targetId ~= "" and d.Name == targetId then
            table.insert(mName, d)
        end
    end
end

local matches = nil
if #mDebug > 0 then matches = mDebug
elseif #mAttr > 0 then matches = mAttr
elseif #mFull > 0 then matches = mFull
elseif #mName > 0 then matches = mName
else matches = {} end

local function reply(val)
    return "@@GAS_JSON@@" .. HttpService:JSONEncode(val) .. "@@END_GAS_JSON@@"
end

if #matches == 0 then
    return reply({ok = false, request = q.request, error = "OBJECT_NOT_FOUND", message = "未找到目标对象: " .. targetId})
end
if #matches > 1 then
    local cands = {}
    for i = 1, math.min(#matches, 32) do
        table.insert(cands, candEntry(matches[i]))
    end
    return reply({
        ok = false,
        request = q.request,
        error = "AMBIGUOUS_TARGET",
        message = "存在 " .. tostring(#matches) .. " 个同名/同路径对象，请使用 debugId 或 GameCraftObjectId 精确指定。",
        matchCount = #matches,
        candidates = cands,
    })
end

local target = matches[1]
local allParts = {}
if target:IsA("BasePart") then
    table.insert(allParts, target)
else
    for _, d in ipairs(target:GetDescendants()) do
        if d:IsA("BasePart") then table.insert(allParts, d) end
    end
end
local totalParts = #allParts
if totalParts == 0 then
    return reply({ok = false, request = q.request, error = "EMPTY_OBJECT", message = "目标对象不含可编辑 BasePart。"})
end
if totalParts > maxParts and not allowTruncate then
    return reply({
        ok = false,
        request = q.request,
        error = "PART_LIMIT_EXCEEDED",
        message = "目标包含 " .. tostring(totalParts) .. " 个部件，超过当前上限 " .. tostring(maxParts) .. "；请提高 maxParts 或显式传入 allowTruncate=true。",
        totalParts = totalParts,
        maxParts = maxParts,
        truncated = false,
    })
end

local pivotCF, dims
if target:IsA("Model") then
    local okB, bcf, bsize = pcall(function() return target:GetBoundingBox() end)
    pivotCF = target:GetPivot()
    dims = okB and {bsize.X, bsize.Y, bsize.Z} or {4, 4, 4}
else
    pivotCF = target.CFrame
    dims = {target.Size.X, target.Size.Y, target.Size.Z}
end

local targetLocked = false
if target:IsA("BasePart") and target.Locked then targetLocked = true end
if target:GetAttribute("GameCraftLocked") == true then targetLocked = true end

local parts = {}
local lossyParts = {}
local lockedParts = {}
local limitN = math.min(totalParts, maxParts)

for i = 1, limitN do
    local p = allParts[i]
    local rel = pivotCF:ToObjectSpace(p.CFrame)
    local rx, ry, rz = rel:ToEulerAnglesXYZ()
    local c = p.Color
    local hex = string.format("#%02x%02x%02x", math.floor(c.R * 255 + 0.5), math.floor(c.G * 255 + 0.5), math.floor(c.B * 255 + 0.5))
    local pDbg = getDebugId(p)
    local cls = p.ClassName
    local shape = "block"
    local lossyReason = nil
    local meshId = ""
    if cls == "Part" then
        local sh = p.Shape.Name
        if sh == "Ball" then shape = "ball"
        elseif sh == "Cylinder" then shape = "cylinder"
        elseif sh == "Wedge" then shape = "wedge"
        elseif sh == "CornerWedge" then shape = "cornerwedge" end
        local sm = p:FindFirstChildWhichIsA("SpecialMesh") or p:FindFirstChildWhichIsA("DataModelMesh")
        if sm then
            lossyReason = "special_mesh_substituted_with_" .. shape
            if sm:IsA("SpecialMesh") or sm:IsA("FileMesh") then
                meshId = tostring(sm.MeshId or "")
            end
        end
    elseif cls == "WedgePart" then
        shape = "wedge"
        lossyReason = "wedge_part_geometry_approximate"
    elseif cls == "CornerWedgePart" then
        shape = "cornerwedge"
        lossyReason = "corner_wedge_part_approximate"
    elseif cls == "MeshPart" then
        shape = "block"
        lossyReason = "mesh_part_substituted_with_box"
        meshId = tostring(p.MeshId or "")
    elseif cls == "UnionOperation" or cls == "IntersectOperation" or cls == "NegateOperation" then
        shape = "block"
        lossyReason = "csg_operation_substituted_with_box"
    elseif cls == "TrussPart" then
        shape = "block"
        lossyReason = "truss_part_substituted_with_box"
    else
        shape = "block"
        lossyReason = cls .. "_substituted_with_box"
    end
    local pLocked = p.Locked == true or p:GetAttribute("GameCraftLocked") == true
    if pLocked then
        table.insert(lockedParts, {name = p.Name, fullName = p:GetFullName(), debugId = pDbg})
    end
    if lossyReason then
        local lp = {
            name = p.Name,
            fullName = p:GetFullName(),
            debugId = pDbg,
            className = cls,
            substitutedShape = shape,
            reason = lossyReason,
        }
        if meshId ~= "" then lp.meshId = meshId end
        table.insert(lossyParts, lp)
    end
    table.insert(parts, {
        name = p.Name,
        debugId = pDbg,
        className = cls,
        shape = shape,
        pos = {rel.X, rel.Y, rel.Z},
        rot = {math.deg(rx), math.deg(ry), math.deg(rz)},
        size = {p.Size.X, p.Size.Y, p.Size.Z},
        color = hex,
        material = p.Material.Name,
        transparency = p.Transparency,
        canCollide = p.CanCollide,
        locked = pLocked,
    })
end

local constraints = {}
local function collectConstraint(c)
    if not (c:IsA("JointInstance") or c:IsA("Constraint") or c:IsA("WeldConstraint")) then return end
    local entry = {
        name = c.Name,
        className = c.ClassName,
        debugId = getDebugId(c),
        enabled = true,
    }
    pcall(function() entry.enabled = c.Enabled end)
    pcall(function()
        if c.Part0 then entry.part0 = c.Part0.Name; entry.part0DebugId = getDebugId(c.Part0) end
        if c.Part1 then entry.part1 = c.Part1.Name; entry.part1DebugId = getDebugId(c.Part1) end
    end)
    pcall(function()
        if c.Attachment0 then entry.attachment0 = c.Attachment0:GetFullName() end
        if c.Attachment1 then entry.attachment1 = c.Attachment1:GetFullName() end
    end)
    table.insert(constraints, entry)
end
if target:IsA("BasePart") then
    for _, ch in ipairs(target:GetChildren()) do collectConstraint(ch) end
else
    for _, d in ipairs(target:GetDescendants()) do collectConstraint(d) end
end

local prx, pry, prz = pivotCF:ToEulerAnglesXYZ()
local tDbg = getDebugId(target)
local gcId = getAttrStr(target, "GameCraftObjectId") ~= "" and getAttrStr(target, "GameCraftObjectId") or getAttrStr(target, "gc_id")
local gasId = getAttrStr(target, "GAS_ObjectId")
local truncated = totalParts > #parts

return reply({
    ok = true,
    request = q.request,
    objectId = targetId,
    debugId = tDbg,
    handle = tDbg ~= "" and ("debug:" .. tDbg) or "",
    gcId = gcId,
    gasObjectId = gasId,
    name = target.Name,
    fullName = target:GetFullName(),
    className = target.ClassName,
    pivot = {pivotCF.X, pivotCF.Y, pivotCF.Z},
    pivotRotation = {math.deg(prx), math.deg(pry), math.deg(prz)},
    dimensions = dims,
    targetLocked = targetLocked,
    lockedParts = lockedParts,
    constraints = constraints,
    lossyParts = lossyParts,
    fidelity = (#lossyParts > 0) and "approximate" or "exact",
    totalParts = totalParts,
    extractedParts = #parts,
    truncated = truncated,
    omittedCount = totalParts - #parts,
    parts = parts,
})
"""


async def _handle_inspect_region(agent: Any, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    bridge, sid, err = _require_roblox_edit_online(agent, ctx, "map.inspect_region")
    if err is not None:
        return err

    region, reg_err = _resolve_region(args)
    if region is None:
        return _err("INVALID_ARGUMENT", reg_err, stage="map.inspect_region")

    raw_samples = args.get("samples", 4)
    if isinstance(raw_samples, bool) or not isinstance(raw_samples, int) or not (2 <= raw_samples <= 8):
        return _err("INVALID_ARGUMENT", "samples 必须为 2..8 的整数。", stage="map.inspect_region")

    try:
        live_state = await bridge.get_studio_state(studio_id=sid)
        if not is_studio_edit_state(live_state):
            return _err("STUDIO_NOT_IN_EDIT_MODE", "Studio 当前不在 Edit 模式，无法读取地形区域。", stage="map.inspect_region")
    except Exception as exc:
        return _err("STUDIO_OFFLINE", f"无法读取 Studio 状态：{exc}", stage="map.inspect_region")

    req_payload = {"region": region, "samples": raw_samples}
    req_hash = _digest(req_payload)
    encoded = _luau_long_quote(_encode({**req_payload, "request": req_hash}))
    script = 'local q=game:GetService("HttpService"):JSONDecode(' + encoded + ")\n" + _INSPECT_REGION_LUAU

    try:
        raw_reply = await bridge.execute_luau(script, studio_id=sid, datamodel_type="Edit", timeout=20)
    except Exception as exc:
        return _err("STUDIO_ERROR", f"Studio 地形读取失败：{exc}", stage="map.inspect_region")

    raw = _parse_luau_reply(raw_reply)
    if not isinstance(raw, dict) or raw.get("ok") is not True or raw.get("request") != req_hash:
        return _err("UNVERIFIED", "未收到匹配的 Studio 地形回执。", stage="map.inspect_region")

    try:
        norm_region = _normalize_vector(raw.get("region"), 4, field_name="region") if raw.get("region") is not None else list(region)
        norm_samples = _normalize_luau_array(raw.get("samples")) if raw.get("samples") is not None else []
        if not all(isinstance(s, dict) for s in norm_samples):
            raise ValueError("samples must contain objects")
    except ValueError as exc:
        return _err("INVALID_LUAU_PAYLOAD", f"地形回执数组结构非法：{exc}", stage="map.inspect_region")

    valid_hits = int(raw.get("validCells") or 0)
    buildable_cells = int(raw.get("buildableCells") or 0)
    if valid_hits == 0:
        terrain_status = "no_terrain_samples"
        buildable_ratio: float | None = None
        summary = "区域内无有效 Terrain 地形采样（可能为纯 Baseplate），未判定为不可建造。"
    elif buildable_cells == 0:
        terrain_status = "unbuildable"
        buildable_ratio = 0.0
        summary = f"已读取 Studio 区域地形（{valid_hits} 个采样均不可建，最大坡度 {float(raw.get('maxSlopeDeg') or 0.0):.1f}°）。"
    elif buildable_cells < valid_hits:
        terrain_status = "partially_buildable"
        buildable_ratio = float(raw.get("buildableRatio") or round(buildable_cells / max(1, int(raw.get("totalCells") or valid_hits)), 4))
        summary = f"已读取 Studio 区域地形（部分可建，可建比例 {buildable_ratio*100:.1f}%，最大坡度 {float(raw.get('maxSlopeDeg') or 0.0):.1f}°）。"
    else:
        terrain_status = "buildable"
        buildable_ratio = float(raw.get("buildableRatio") or 1.0)
        summary = f"已读取 Studio 区域地形（可建比例 {buildable_ratio*100:.1f}%，最大坡度 {float(raw.get('maxSlopeDeg') or 0.0):.1f}°）。"

    data = {
        "studioId": sid,
        "region": norm_region,
        "terrainStatus": terrain_status,
        "validTerrainHits": valid_hits,
        "totalCells": int(raw.get("totalCells") or 0),
        "validCells": valid_hits,
        "buildableCells": buildable_cells,
        "buildableRatio": buildable_ratio,
        "minHeight": raw.get("minHeight"),
        "maxHeight": raw.get("maxHeight"),
        "avgHeight": raw.get("avgHeight"),
        "maxSlopeDeg": float(raw.get("maxSlopeDeg") or 0.0),
        "meanSlopeDeg": float(raw.get("meanSlopeDeg") or 0.0),
        "samples": norm_samples,
    }
    return _ok(summary, data, mutated=False)


async def _handle_extract_to_workbench(agent: Any, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    pid = str(ctx.get("projectId") or "").strip()
    if not pid:
        return _err("SCOPE_CHANGED", "缺少当前工程 projectId，拒绝保存未归属草稿。", stage="map.extract_to_workbench")

    bridge, sid, err = _require_roblox_edit_online(agent, ctx, "map.extract_to_workbench")
    if err is not None:
        return err

    data_dir, derr = _require_data_dir(ctx, "map.extract_to_workbench")
    if derr is not None or data_dir is None:
        return derr or _err("SCOPE_CHANGED", "缺少有效 dataDir。", stage="map.extract_to_workbench")

    object_id = str(args.get("objectId") or "").strip()
    if not object_id or len(object_id) > 256:
        return _err("INVALID_ARGUMENT", "objectId 必须为非空字符串（<=256 字符）。", stage="map.extract_to_workbench")

    raw_max_parts = args.get("maxParts", 512)
    if isinstance(raw_max_parts, bool) or not isinstance(raw_max_parts, int) or not (1 <= raw_max_parts <= 2048):
        return _err("INVALID_ARGUMENT", "maxParts 必须为 1..2048 的整数。", stage="map.extract_to_workbench")
    allow_truncate = args.get("allowTruncate", False)
    if not isinstance(allow_truncate, bool):
        return _err("INVALID_ARGUMENT", "allowTruncate 必须为严格布尔值。", stage="map.extract_to_workbench")

    boundary_err = _check_commit_boundary(ctx, "map.extract_to_workbench")
    if boundary_err is not None:
        return boundary_err

    try:
        live_state = await bridge.get_studio_state(studio_id=sid)
        if not is_studio_edit_state(live_state):
            return _err("STUDIO_NOT_IN_EDIT_MODE", "Studio 当前不在 Edit 模式，无法取回对象。", stage="map.extract_to_workbench")
    except Exception as exc:
        return _err("STUDIO_OFFLINE", f"无法读取 Studio 状态：{exc}", stage="map.extract_to_workbench")

    req_payload = {"objectId": object_id, "maxParts": raw_max_parts, "allowTruncate": allow_truncate}
    req_hash = _digest(req_payload)
    encoded = _luau_long_quote(_encode({**req_payload, "request": req_hash}))
    script = 'local q=game:GetService("HttpService"):JSONDecode(' + encoded + ")\n" + _EXTRACT_OBJECT_LUAU

    try:
        raw_reply = await bridge.execute_luau(script, studio_id=sid, datamodel_type="Edit", timeout=20)
    except Exception as exc:
        return _err("STUDIO_ERROR", f"读取 Studio 对象失败：{exc}", stage="map.extract_to_workbench")

    raw = _parse_luau_reply(raw_reply)
    if not isinstance(raw, dict) or raw.get("request") != req_hash:
        return _err("UNVERIFIED", "未收到匹配的 Studio 对象取回回执。", stage="map.extract_to_workbench")
    if raw.get("ok") is not True:
        err_code = str(raw.get("error") or "OBJECT_NOT_FOUND")
        err_extra: dict[str, Any] = {}
        if err_code == "AMBIGUOUS_TARGET":
            try:
                cands_raw = _normalize_luau_array(raw.get("candidates")) if raw.get("candidates") is not None else []
            except ValueError as exc:
                return _err("INVALID_LUAU_PAYLOAD", f"candidates 数组结构非法：{exc}", stage="map.extract_to_workbench")
            cands_norm: list[dict[str, Any]] = []
            for c in cands_raw:
                if not isinstance(c, dict):
                    continue
                ce = dict(c)
                if ce.get("pivot") is not None:
                    try:
                        ce["pivot"] = _normalize_vector(ce["pivot"], 3, field_name="candidate.pivot")
                    except ValueError as exc:
                        return _err("INVALID_LUAU_PAYLOAD", f"候选坐标非法：{exc}", stage="map.extract_to_workbench")
                cands_norm.append(ce)
            err_extra["candidates"] = cands_norm
            err_extra["matchCount"] = int(raw.get("matchCount") or len(cands_norm))
        elif err_code == "PART_LIMIT_EXCEEDED":
            err_extra["totalParts"] = int(raw.get("totalParts") or 0)
            err_extra["maxParts"] = int(raw.get("maxParts") or raw_max_parts)
            err_extra["truncated"] = False
        err_out = _err(
            err_code,
            str(raw.get("message") or f"无法取回 Studio 对象：{object_id}"),
            stage="map.extract_to_workbench",
            data=err_extra,
        )
        err_out.update(err_extra)
        return err_out

    try:
        raw_parts_seq = _normalize_luau_array(raw.get("parts")) if raw.get("parts") is not None else []
        raw_parts: list[dict[str, Any]] = []
        for idx, p in enumerate(raw_parts_seq):
            if not isinstance(p, dict):
                raise ValueError(f"parts[{idx}] must be an object")
            pd = dict(p)
            if pd.get("pos") is not None:
                pd["pos"] = _normalize_vector(pd["pos"], 3, field_name=f"parts[{idx}].pos")
            if pd.get("size") is not None:
                pd["size"] = _normalize_vector(pd["size"], 3, field_name=f"parts[{idx}].size")
            if pd.get("rot") is not None:
                pd["rot"] = _normalize_vector(pd["rot"], 3, field_name=f"parts[{idx}].rot")
            raw_parts.append(pd)
        pivot = _normalize_vector(raw.get("pivot"), 3, field_name="pivot") if raw.get("pivot") is not None else [0.0, 0.0, 0.0]
        pivot_rot = _normalize_vector(raw.get("pivotRotation"), 3, field_name="pivotRotation") if raw.get("pivotRotation") is not None else [0.0, 0.0, 0.0]
        dims = _normalize_vector(raw.get("dimensions"), 3, field_name="dimensions") if raw.get("dimensions") is not None else [4.0, 4.0, 4.0]
        norm_lossy_in = _normalize_luau_array(raw.get("lossyParts")) if raw.get("lossyParts") is not None else []
        norm_subs_in = _normalize_luau_array(raw.get("substitutions")) if raw.get("substitutions") is not None else []
        norm_constraints_in = _normalize_luau_array(raw.get("constraints")) if raw.get("constraints") is not None else []
        norm_locked_in = _normalize_luau_array(raw.get("lockedParts")) if raw.get("lockedParts") is not None else []
    except ValueError as exc:
        return _err("INVALID_LUAU_PAYLOAD", f"Studio 对象回执数组/向量结构非法：{exc}", stage="map.extract_to_workbench")

    if not raw_parts:
        return _err("EMPTY_OBJECT", f"对象 {object_id} 不含可编辑 BasePart。", stage="map.extract_to_workbench")

    reported_total = int(raw.get("totalParts") if raw.get("totalParts") is not None else len(raw_parts))
    total_parts = max(reported_total, len(raw_parts))
    if total_parts > raw_max_parts and not allow_truncate:
        lim_extra = {"totalParts": total_parts, "maxParts": raw_max_parts, "truncated": False}
        lim_err = _err(
            "PART_LIMIT_EXCEEDED",
            f"目标包含 {total_parts} 个部件，超过当前上限 {raw_max_parts}；请提高 maxParts 或显式传入 allowTruncate=true。",
            stage="map.extract_to_workbench",
            data=lim_extra,
        )
        lim_err.update(lim_extra)
        return lim_err

    parts = raw_parts[:raw_max_parts] if (allow_truncate and len(raw_parts) > raw_max_parts) else raw_parts
    extracted_parts = len(parts)
    truncated = bool(raw.get("truncated")) or (total_parts > extracted_parts)
    omitted_count = max(0, total_parts - extracted_parts)

    # Re-check commit boundary & context_ok right before local persistence.
    boundary_err = _check_commit_boundary(ctx, "map.extract_to_workbench")
    if boundary_err is not None:
        return boundary_err

    # Normalize lossy geometry substitution report (Luau + Python defense-in-depth).
    lossy_parts: list[dict[str, Any]] = [
        dict(lp) for lp in norm_lossy_in if isinstance(lp, dict)
    ]
    seen_lossy = {(str(lp.get("debugId") or ""), str(lp.get("name") or "")) for lp in lossy_parts}
    for lp in norm_subs_in:
        if isinstance(lp, dict):
            key = (str(lp.get("debugId") or ""), str(lp.get("name") or ""))
            if key not in seen_lossy:
                lossy_parts.append(dict(lp))
                seen_lossy.add(key)
    _LOSSY_CLASS_MAP = {
        "MeshPart": ("block", "mesh_part_substituted_with_box"),
        "UnionOperation": ("block", "csg_operation_substituted_with_box"),
        "IntersectOperation": ("block", "csg_operation_substituted_with_box"),
        "NegateOperation": ("block", "csg_operation_substituted_with_box"),
        "WedgePart": ("wedge", "wedge_part_geometry_approximate"),
        "CornerWedgePart": ("cornerwedge", "corner_wedge_part_approximate"),
        "TrussPart": ("block", "truss_part_substituted_with_box"),
    }
    for p in parts:
        cls = str(p.get("className") or "")
        key = (str(p.get("debugId") or ""), str(p.get("name") or ""))
        if cls in _LOSSY_CLASS_MAP and key not in seen_lossy:
            sub_shape, reason = _LOSSY_CLASS_MAP[cls]
            lossy_parts.append(
                {
                    "name": str(p.get("name") or ""),
                    "debugId": str(p.get("debugId") or ""),
                    "className": cls,
                    "substitutedShape": sub_shape,
                    "reason": reason,
                }
            )
            seen_lossy.add(key)

    fidelity = "approximate" if lossy_parts else str(raw.get("fidelity") or "exact")
    if fidelity not in ("exact", "approximate"):
        fidelity = "approximate" if lossy_parts else "exact"

    constraints = [dict(c) for c in norm_constraints_in if isinstance(c, dict)]
    locked_parts = [dict(lp) for lp in norm_locked_in if isinstance(lp, dict)]
    if not locked_parts:
        for p in parts:
            if p.get("locked") is True:
                locked_parts.append({"name": str(p.get("name") or ""), "debugId": str(p.get("debugId") or "")})
    target_locked = bool(raw.get("targetLocked") or locked_parts)

    full_name = str(raw.get("fullName") or object_id)
    debug_id = str(raw.get("debugId") or "")
    handle = str(raw.get("handle") or (f"debug:{debug_id}" if debug_id else ""))
    gc_id = str(raw.get("gcId") or "")
    gas_obj_id = str(raw.get("gasObjectId") or "")
    draft_name = str(args.get("name") or raw.get("name") or object_id).strip() or object_id
    category = str(args.get("category") or "props").strip() or "props"
    tags = [str(t) for t in (args.get("tags") or []) if isinstance(t, str) and t.strip()]
    if "studio_extracted" not in tags:
        tags.append("studio_extracted")

    source_identity = {
        "studioId": sid,
        "debugId": debug_id,
        "handle": handle,
        "gcId": gc_id,
        "gasObjectId": gas_obj_id,
        "fullName": full_name,
        "name": str(raw.get("name") or draft_name),
        "className": str(raw.get("className") or ""),
        "worldPivot": list(pivot),
        "pivotRotation": list(pivot_rot),
        "partCount": total_parts,
        "locked": target_locked,
    }

    def _save_draft() -> dict[str, Any]:
        store = workbench_service(AssetWorkbenchManager, data_dir)
        loaded_target = {
            "sourceObjectId": object_id,
            "sourceFullName": full_name,
            "sourcePivot": pivot,
            "sourcePivotRotation": pivot_rot,
            "sourceIdentity": copy.deepcopy(source_identity),
            "studioId": sid,
        }
        created = store.create_asset_draft(
            name=draft_name,
            category=category,
            dimensions=dims,
            color_hex=str(parts[0].get("color") or "#c8a97e"),
            tags=tags,
            parts=copy.deepcopy(parts),
            loaded_target=loaded_target,
            project_id=pid,
        )
        # Ensure explicit top-level traceability & fidelity fields exist on persisted draft.
        with store._lock:
            stored = store._state.get("drafts", {}).get(created["draftId"])
            if isinstance(stored, dict):
                stored["sourceObjectId"] = object_id
                stored["sourcePivot"] = list(pivot)
                stored["sourcePivotRotation"] = list(pivot_rot)
                stored["sourceFullName"] = full_name
                stored["sourceIdentity"] = copy.deepcopy(source_identity)
                stored["fidelity"] = fidelity
                stored["lossyParts"] = copy.deepcopy(lossy_parts)
                stored["substitutions"] = copy.deepcopy(lossy_parts)
                stored["constraints"] = copy.deepcopy(constraints)
                stored["lockedParts"] = copy.deepcopy(locked_parts)
                stored["targetLocked"] = target_locked
                stored["totalParts"] = total_parts
                stored["extractedParts"] = extracted_parts
                stored["truncated"] = truncated
                stored["omittedCount"] = omitted_count
                stored["projectId"] = pid
                store._save()
                return copy.deepcopy(stored)
        return created

    draft = await asyncio.to_thread(_save_draft)
    data = {
        "draftId": str(draft.get("draftId") or ""),
        "versionId": str(draft.get("versionId") or ""),
        "projectId": pid,
        "sourceIdentity": source_identity,
        "sourceObjectId": object_id,
        "sourceFullName": full_name,
        "sourcePivot": pivot,
        "sourcePivotRotation": pivot_rot,
        "dimensions": dims,
        "partCount": extracted_parts,
        "totalParts": total_parts,
        "extractedParts": extracted_parts,
        "truncated": truncated,
        "omittedCount": omitted_count,
        "fidelity": fidelity,
        "lossyParts": lossy_parts,
        "substitutions": lossy_parts,
        "constraints": constraints,
        "lockedParts": locked_parts,
        "targetLocked": target_locked,
        "localSaved": True,
        "studioApplied": False,
    }
    trunc_note = f"（显式截断：提取 {extracted_parts}/{total_parts} 件，省略 {omitted_count} 件）" if truncated else f"（完整 {extracted_parts} 件）"
    loss_note = f"，保真度={fidelity}，近似替代 {len(lossy_parts)} 件" if lossy_parts else "，保真度=exact"
    return _ok(
        f"已将 Studio 对象 {draft_name}{trunc_note}{loss_note}取回为本地草稿 {data['draftId']}，原场景未修改。",
        data,
        mutated=True,
    )


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    raw_args = dict(args or {})
    if name == "map.layers":
        return await asyncio.to_thread(_handle_layers, ctx)
    if name == "map.scatter_preview":
        return await asyncio.to_thread(_handle_scatter_preview, raw_args, ctx)
    if name == "map.inspect_region":
        return await _handle_inspect_region(agent, raw_args, ctx)
    if name == "map.extract_to_workbench":
        return await _handle_extract_to_workbench(agent, raw_args, ctx)
    return _err("UNKNOWN_TOOL", f"未知的地图工具：{name}", stage=name)
