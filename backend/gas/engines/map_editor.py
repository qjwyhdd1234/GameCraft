"""Batch 2 (M3 v1) — Map Editor, Unified Asset Library & Batch Scene Transactions.

Implements:
- Unified Asset Library (built-in camp primitives, local GLB/Open Cloud deduped assets, personal presets)
- Layer, Group & Lock protection (synced to Roblox Studio attributes)
- Deterministic seeded Box-Scatter with performance estimation, locked-object keepout & road clearance
- Batch placement & conflict-aware undo (never overwrites or deletes manually user-edited objects)
- Rainy Night Camp live test fixture builder (`Workspace.__GAS_RAINY_CAMP_TEST__`)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from pathlib import Path
import random
import time
from typing import Any
import uuid


BUILTIN_MAP_ASSETS: list[dict[str, Any]] = [
    {
        "assetId": "camp_tent",
        "name": "营地帐篷",
        "category": "structure",
        "source": "builtin_primitive",
        "license": "builtin",
        "footprint": [6.0, 4.5, 6.0],
        "triangles": 120,
        "hasLight": False,
        "color": "#c98a4b",
        "material": "Fabric",
        "tags": ["camp", "tent", "shelter", "营地", "帐篷"],
    },
    {
        "assetId": "camp_street_lamp",
        "name": "营地路灯",
        "category": "lighting",
        "source": "builtin_primitive",
        "license": "builtin",
        "footprint": [1.6, 9.0, 1.6],
        "triangles": 90,
        "hasLight": True,
        "lightColor": "#ffcf87",
        "lightBrightness": 2.2,
        "lightRange": 24.0,
        "color": "#3d444c",
        "material": "Metal",
        "tags": ["camp", "lamp", "light", "路灯", "灯光"],
    },
    {
        "assetId": "camp_cabin",
        "name": "营地木屋",
        "category": "structure",
        "source": "builtin_primitive",
        "license": "builtin",
        "footprint": [12.0, 8.0, 10.0],
        "triangles": 260,
        "hasLight": False,
        "color": "#6e4c32",
        "material": "WoodPlanks",
        "tags": ["camp", "cabin", "house", "木屋", "房屋"],
    },
    {
        "assetId": "camp_pine_tree",
        "name": "雨夜松树",
        "category": "foliage",
        "source": "builtin_primitive",
        "license": "builtin",
        "footprint": [4.0, 11.0, 4.0],
        "triangles": 180,
        "hasLight": False,
        "color": "#274c37",
        "material": "Grass",
        "tags": ["camp", "tree", "pine", "foliage", "树", "松树", "植被"],
    },
    {
        "assetId": "camp_campfire",
        "name": "营地火堆",
        "category": "vfx",
        "source": "builtin_primitive",
        "license": "builtin",
        "footprint": [3.0, 1.8, 3.0],
        "triangles": 110,
        "hasLight": True,
        "lightColor": "#ff8c3a",
        "lightBrightness": 2.8,
        "lightRange": 22.0,
        "color": "#4f3b2c",
        "material": "Rock",
        "tags": ["camp", "fire", "campfire", "火堆", "篝火"],
    },
    {
        "assetId": "camp_road_sign",
        "name": "木质路牌",
        "category": "prop",
        "source": "builtin_primitive",
        "license": "builtin",
        "footprint": [1.2, 4.5, 1.2],
        "triangles": 60,
        "hasLight": False,
        "color": "#8c6239",
        "material": "Wood",
        "tags": ["camp", "sign", "prop", "路牌"],
    },
]


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _point_to_segment_dist_2d(px: float, pz: float, ax: float, az: float, bx: float, bz: float) -> float:
    dx, dz = bx - ax, bz - az
    seg_len_sq = dx * dx + dz * dz
    if seg_len_sq <= 1e-9:
        return math.hypot(px - ax, pz - az)
    t = max(0.0, min(1.0, ((px - ax) * dx + (pz - az) * dz) / seg_len_sq))
    return math.hypot(px - (ax + t * dx), pz - (az + t * dz))


def _dist_to_corridor_2d(px: float, pz: float, corridor: dict[str, Any]) -> float:
    pts = corridor.get("points") or []
    if len(pts) < 2:
        return float("inf")
    return min(
        _point_to_segment_dist_2d(px, pz, float(pts[i][0]), float(pts[i][-1]), float(pts[i + 1][0]), float(pts[i + 1][-1]))
        for i in range(len(pts) - 1)
    )


class AssetLibraryStore:
    """Unified Asset Library combining built-in primitives, local/Open Cloud assets, and personal presets."""

    def __init__(self, data_dir: Path) -> None:
        self.path = Path(data_dir) / "asset_library.json"
        self._state = self._load()

    def _load(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    raw.setdefault("customAssets", [])
                    raw.setdefault("presets", [])
                    raw.setdefault("revisions", {})
                    raw.setdefault("assetVersions", {})
                    deduped: list[dict[str, Any]] = []
                    seen_ids: dict[str, int] = {}
                    for item in raw.get("customAssets") or []:
                        if not isinstance(item, dict):
                            continue
                        aid = str(item.get("assetId") or "").strip()
                        if aid and aid in seen_ids:
                            deduped[seen_ids[aid]] = item
                        else:
                            if aid:
                                seen_ids[aid] = len(deduped)
                            deduped.append(item)
                    raw["customAssets"] = deduped
                    return raw
            except Exception:
                pass
        return {"version": 1, "customAssets": [], "presets": [], "revisions": {}, "assetVersions": {}}

    @staticmethod
    def _compute_asset_version_id(entry: dict[str, Any]) -> str:
        """Compute an immutable content-addressed assetVersionId for an asset revision."""
        aid = str(entry.get("assetId") or "asset")
        sig_payload = {
            "assetId": aid,
            "name": entry.get("name"),
            "category": entry.get("category"),
            "source": entry.get("source"),
            "draftId": entry.get("draftId") or "",
            "draftVersionId": entry.get("draftVersionId") or "",
            "dimensions": entry.get("dimensions"),
            "footprint": entry.get("footprint"),
            "triangles": entry.get("triangles"),
            "color": entry.get("color"),
            "material": entry.get("material"),
            "hasLight": entry.get("hasLight"),
            "proceduralType": entry.get("proceduralType"),
            "treeRecipe": entry.get("treeRecipe"),
            "parts": entry.get("parts"),
            "vfxSockets": entry.get("vfxSockets"),
            "lodSummary": entry.get("lodSummary"),
            "seed": entry.get("seed"),
            "metadata": entry.get("metadata"),
        }
        digest = hashlib.sha256(
            json.dumps(sig_payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:12]
        return f"av_{digest}"

    @staticmethod
    def _ensure_asset_version_fields(item: dict[str, Any], *, builtin: bool = False) -> dict[str, Any]:
        out = dict(item)
        aid = str(out.get("assetId") or "asset")
        av_id = str(out.get("assetVersionId") or out.get("versionId") or "").strip()
        if not av_id:
            av_id = f"builtin_{aid}_v1" if builtin else AssetLibraryStore._compute_asset_version_id(out)
        out["assetVersionId"] = av_id
        out.setdefault("versionId", av_id)
        return out

    def _save(self) -> None:
        _atomic_write_json(self.path, self._state)

    def refresh(self) -> None:
        """Sync assets saved by a separate workbench before resolving an Agent request."""
        self._state = self._load()

    def all_assets(self) -> list[dict[str, Any]]:
        builtins = [self._ensure_asset_version_fields(a, builtin=True) for a in BUILTIN_MAP_ASSETS]
        customs = [self._ensure_asset_version_fields(a, builtin=False) for a in self._state["customAssets"]]
        return builtins + customs

    def get_asset(self, asset_id: str) -> dict[str, Any] | None:
        aid = (asset_id or "").strip()
        for a in self.all_assets():
            if a.get("assetId") == aid:
                return a
        return None

    def get_asset_version(self, asset_version_id: str) -> dict[str, Any] | None:
        """Retrieve an immutable historical asset revision by assetVersionId."""
        avid = (asset_version_id or "").strip()
        if not avid:
            return None
        revs = self._state.get("revisions") or {}
        if avid in revs:
            return json.loads(json.dumps(revs[avid]))
        for a in self.all_assets():
            if a.get("assetVersionId") == avid or a.get("versionId") == avid:
                return json.loads(json.dumps(a))
        return None

    def list_asset_versions(self, asset_id: str) -> list[dict[str, Any]]:
        aid = (asset_id or "").strip()
        revs = self._state.get("revisions") or {}
        ids = (self._state.get("assetVersions") or {}).get(aid) or []
        return [json.loads(json.dumps(revs[avid])) for avid in ids if avid in revs]

    def search_assets(self, query: str = "", category: str = "") -> list[dict[str, Any]]:
        q, cat = (query or "").strip().lower(), (category or "").strip().lower()
        out = []
        for a in self.all_assets():
            if cat and str(a.get("category") or "").lower() != cat:
                continue
            if q:
                hay = " ".join([str(a.get("assetId") or ""), str(a.get("name") or ""), str(a.get("category") or ""), " ".join(str(t) for t in (a.get("tags") or []))]).lower()
                if q not in hay:
                    continue
            out.append(a)
        return out

    def register_asset(self, asset: dict[str, Any]) -> dict[str, Any]:
        """Register an asset with an immutable content-addressed assetVersionId (deduped by sha256/cloudAssetId)."""
        sha = str(asset.get("sha256") or "").strip().lower()
        cloud_id = str(asset.get("cloudAssetId") or "").strip()
        requested_aid = str(asset.get("assetId") or "").strip()
        for existing in self._state["customAssets"]:
            if sha and str(existing.get("sha256") or "").lower() == sha:
                return {"ok": True, "deduplicated": True, "asset": self._ensure_asset_version_fields(existing)}
            if cloud_id and str(existing.get("cloudAssetId") or "") == cloud_id:
                return {"ok": True, "deduplicated": True, "asset": self._ensure_asset_version_fields(existing)}
        aid = requested_aid or f"asset_{uuid.uuid4().hex[:10]}"
        now = int(time.time())
        draft_ver = str(asset.get("draftVersionId") or asset.get("versionId") or "").strip()
        entry = {
            "assetId": aid,
            "name": str(asset.get("name") or aid),
            "category": str(asset.get("category") or "prop"),
            "source": str(asset.get("source") or "local_glb"),
            "license": str(asset.get("license") or "user_owned"),
            "sha256": sha,
            "cloudAssetId": cloud_id,
            "localPath": str(asset.get("localPath") or ""),
            "footprint": list(asset.get("footprint") or [4.0, 4.0, 4.0]),
            "triangles": int(asset.get("triangles") or 200),
            "hasLight": bool(asset.get("hasLight", False)),
            "color": str(asset.get("color") or "#a8b2bd"),
            "material": str(asset.get("material") or "SmoothPlastic"),
            "tags": list(asset.get("tags") or []),
            "createdAt": now,
        }
        for opt_key in ("proceduralType", "treeRecipe", "parts", "lodSummary", "seed", "metadata", "vfxSockets", "dimensions", "draftId"):
            if opt_key in asset and asset[opt_key] is not None:
                entry[opt_key] = json.loads(json.dumps(asset[opt_key]))
        if draft_ver:
            entry["draftVersionId"] = draft_ver
        av_id = str(asset.get("assetVersionId") or "").strip() or self._compute_asset_version_id(entry)
        entry["assetVersionId"] = av_id
        entry["versionId"] = av_id

        # Persist immutable revision snapshot (never mutate existing revision entry)
        revs = self._state.setdefault("revisions", {})
        if av_id not in revs:
            revs[av_id] = json.loads(json.dumps(entry))
        ver_list = self._state.setdefault("assetVersions", {}).setdefault(aid, [])
        if av_id not in ver_list:
            ver_list.append(av_id)

        if requested_aid:
            for idx, existing in enumerate(self._state["customAssets"]):
                if str(existing.get("assetId") or "").strip() == requested_aid:
                    same_rev = str(existing.get("assetVersionId") or "") == av_id
                    entry["createdAt"] = existing.get("createdAt", now)
                    entry["updatedAt"] = now
                    self._state["customAssets"][idx] = entry
                    self._save()
                    return {
                        "ok": True,
                        "deduplicated": same_rev,
                        "updated": not same_rev,
                        "assetVersionId": av_id,
                        "asset": dict(entry),
                    }
        self._state["customAssets"].append(entry)
        self._save()
        return {"ok": True, "deduplicated": False, "assetVersionId": av_id, "asset": dict(entry)}

    def save_preset(self, name: str, items: list[dict[str, Any]], tags: list[str] | None = None) -> dict[str, Any]:
        if not items:
            return {"ok": False, "error": "Preset requires at least 1 item"}
        xs = [float((it.get("pos") or [0, 0, 0])[0]) for it in items]
        ys = [float((it.get("pos") or [0, 0, 0])[1]) for it in items]
        zs = [float((it.get("pos") or [0, 0, 0])[2]) for it in items]
        cx, cy, cz = sum(xs) / len(xs), min(ys), sum(zs) / len(zs)
        rel_items = []
        for it in items:
            p = it.get("pos") or [0, 0, 0]
            rel_items.append({
                "assetId": str(it.get("assetId") or "camp_road_sign"),
                "name": str(it.get("name") or it.get("assetId") or "Item"),
                "offset": [round(float(p[0]) - cx, 3), round(float(p[1]) - cy, 3), round(float(p[2]) - cz, 3)],
                "rotY": round(float(it.get("rotY") or 0.0), 2),
                "scale": round(float(it.get("scale") or 1.0), 3),
                "layer": str(it.get("layer") or "default"),
            })
        preset = {
            "presetId": f"preset_{uuid.uuid4().hex[:8]}",
            "name": name.strip() or "个人组合",
            "items": rel_items,
            "tags": list(tags or []),
            "createdAt": int(time.time()),
        }
        self._state["presets"].append(preset)
        self._save()
        return {"ok": True, "preset": dict(preset)}

    def list_presets(self) -> list[dict[str, Any]]:
        return [dict(p) for p in self._state["presets"]]

    def get_preset(self, preset_id: str) -> dict[str, Any] | None:
        pid = (preset_id or "").strip()
        for p in self._state["presets"]:
            if p.get("presetId") == pid:
                return dict(p)
        return None


_SHARED_PLACEMENT_FIELDS = (
    "parts", "vfxSockets", "footprint", "color", "material",
    "hasLight", "lightColor", "lightBrightness", "lightRange",
    "proceduralType", "treeStyle", "assetVersionId", "draftId",
)
SCATTER_PLAN_TTL_SECONDS = 1800
SCATTER_PLAN_MAX_KEEP = 20


def _strip_shared_nones(placements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for it in placements:
        if not isinstance(it, dict):
            continue
        out.append({
            k: v for k, v in it.items()
            if not (k in _SHARED_PLACEMENT_FIELDS and v is None)
        })
    return out


def _compact_placements(placements: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Deduplicate shared geometry/visual fields across instances for both Luau and disk persistence."""
    asset_defs: dict[str, dict[str, Any]] = {}
    compact_instances: list[dict[str, Any]] = []
    for it in placements:
        shared = {k: it[k] for k in _SHARED_PLACEMENT_FIELDS if k in it and it[k] is not None}
        sig = hashlib.sha1(json.dumps(shared, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:10]
        aid = str(it.get("assetId") or "item")
        def_key = f"{aid}:{sig}"
        if def_key not in asset_defs:
            asset_defs[def_key] = shared
        inst = {k: v for k, v in it.items() if k not in _SHARED_PLACEMENT_FIELDS}
        inst["defKey"] = def_key
        compact_instances.append(inst)
    return asset_defs, compact_instances


def _expand_placements(asset_defs: dict[str, Any], instances: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for inst in instances:
        merged = dict(asset_defs.get(str(inst.get("defKey") or "")) or {})
        merged.update(inst)
        merged.pop("defKey", None)
        out.append(json.loads(json.dumps(merged)))
    return out


def _normalize_scatter_params(args: dict[str, Any]) -> dict[str, Any]:
    return {
        "region": [round(float(x), 3) for x in (args.get("region") or [])],
        "assetIds": [str(a) for a in (args.get("asset_ids") or [])],
        "density": round(float(args.get("density", 0.012)), 6),
        "minSpacing": round(float(args.get("min_spacing", 6.0)), 3),
        "seed": int(args.get("seed", 42)),
        "maxItems": int(args.get("max_items", 60)),
        "layer": str(args.get("layer") or "foliage"),
        "extraKeepouts": json.loads(json.dumps(args.get("extra_keepouts") or [])),
    }


def _road_corridors_digest(corridors: list[dict[str, Any]]) -> str:
    norm = sorted(
        [
            {
                "id": str(c.get("id") or ""),
                "width": round(float(c.get("width") or 8.0), 3),
                "points": [[round(float(p[0]), 3), round(float(p[-1]), 3)] for p in (c.get("points") or []) if isinstance(p, (list, tuple)) and len(p) >= 2],
            }
            for c in (corridors or [])
            if isinstance(c, dict)
        ],
        key=lambda x: (x["id"], x["width"], json.dumps(x["points"])),
    )
    return hashlib.sha256(json.dumps(norm, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


def _locked_objects_digest(locked_map: dict[str, Any]) -> str:
    norm = sorted(
        [
            {
                "objectId": str(oid),
                "name": str((entry or {}).get("name") or ""),
                "radius": round(float((entry or {}).get("radius") or 8.0), 3),
                "pos": [round(float(v), 3) for v in ((entry or {}).get("pos") or [0, 0, 0])[:3]],
            }
            for oid, entry in (locked_map or {}).items()
            if isinstance(entry, dict)
        ],
        key=lambda x: x["objectId"],
    )
    return hashlib.sha256(json.dumps(norm, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


def _compute_preview_digest(
    *,
    params: dict[str, Any],
    asset_versions: dict[str, str],
    road_digest: str,
    locked_digest: str,
    placements: list[dict[str, Any]],
) -> str:
    pl_sig = [
        {
            "objectId": str(it.get("objectId") or ""),
            "assetId": str(it.get("assetId") or ""),
            "assetVersionId": str(it.get("assetVersionId") or ""),
            "pos": [round(float(v), 3) for v in (it.get("pos") or [0, 0, 0])[:3]],
            "rotY": round(float(it.get("rotY") or 0.0), 2),
            "scale": round(float(it.get("scale") or 1.0), 3),
            "layer": str(it.get("layer") or "default"),
        }
        for it in (placements or [])
        if isinstance(it, dict)
    ]
    payload = {
        "params": params,
        "assetVersions": dict(sorted((str(k), str(v)) for k, v in (asset_versions or {}).items())),
        "roadCorridorsDigest": str(road_digest or ""),
        "lockedObjectsDigest": str(locked_digest or ""),
        "placements": pl_sig,
    }
    return "prv_" + hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:20]


def _placement_in_region(item: dict[str, Any], region: list[float], *, eps: float = 0.05) -> bool:
    if not isinstance(region, list) or len(region) != 4:
        return False
    pos = item.get("pos")
    if not isinstance(pos, list) or len(pos) < 3:
        return False
    x1, z1 = min(float(region[0]), float(region[2])), min(float(region[1]), float(region[3]))
    x2, z2 = max(float(region[0]), float(region[2])), max(float(region[1]), float(region[3]))
    px, pz = float(pos[0]), float(pos[2])
    return (x1 - eps) <= px <= (x2 + eps) and (z1 - eps) <= pz <= (z2 + eps)


def build_place_map_batch_luau(placements: list[dict[str, Any]], container_name: str = "__GAS_MAP_WORLD__") -> str:
    """Create a batch of map objects with stable GameCraftObjectId, Layer, AssetId, snap-to-ground, and optional Light."""
    asset_defs, compact_instances = _compact_placements(placements)
    return f"""
local HttpService = game:GetService("HttpService")
local ws = workspace
local rootName = {json.dumps(container_name)}
local root = ws:FindFirstChild(rootName)
if not root then
    root = Instance.new("Folder")
    root.Name = rootName
    root.Parent = ws
end
local assetDefs = HttpService:JSONDecode({json.dumps(json.dumps(asset_defs))})
local instances = HttpService:JSONDecode({json.dumps(json.dumps(compact_instances))})
local items = {{}}
for _, inst in ipairs(instances) do
    local def = assetDefs[tostring(inst.defKey or "")]
    if type(def) == "table" then
        for k, v in pairs(def) do
            if inst[k] == nil then inst[k] = v end
        end
    end
    table.insert(items, inst)
end
local placed = {{}}

local function hexToColor3(hex)
    local h = string.gsub(tostring(hex or "#cccccc"), "#", "")
    if #h ~= 6 then return Color3.fromRGB(204, 204, 204) end
    return Color3.fromRGB(tonumber(string.sub(h,1,2),16) or 204, tonumber(string.sub(h,3,4),16) or 204, tonumber(string.sub(h,5,6),16) or 204)
end

local reserved = {{}}
for _, it in ipairs(items) do
    local oid = tostring(it.objectId or "")
    if oid == "" or reserved[oid] then
        return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok=false, error="invalid_or_duplicate_id"}}) .. "@@END_GAS_JSON@@"
    end
    reserved[oid] = true
end
for _, d in ipairs(ws:GetDescendants()) do
    if reserved[d:GetAttribute("GameCraftObjectId")] then
        return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok=false, error="object_exists"}}) .. "@@END_GAS_JSON@@"
    end
end

local function growTree(mdl, body, style, px, py, pz, sx, sy, sz, leaf)
    body.Name = "Trunk"
    body.Size = Vector3.new(sx * 0.18, sy * 0.70, sz * 0.18)
    body.Position = Vector3.new(px, py + sy * 0.35, pz)
    body.Color = Color3.fromRGB(96, 63, 44)
    body.Material = Enum.Material.Wood
    local function sphere(name, x, y, z, w, h, color, material)
        local part = Instance.new("Part")
        part.Name = name
        part.Shape = Enum.PartType.Ball
        part.Anchored = true
        part.CanCollide = false
        part.Material = material
        part.Size = Vector3.new(sx*w, sy*h, sz*w)
        part.Position = Vector3.new(px+x*sx, py+y*sy, pz+z*sz)
        part.Color = color
        part.Parent = mdl
    end
    if style == "B" then
        sphere("Crown",0,0.75,0,1,0.5,leaf,Enum.Material.Grass)
        sphere("Branch",-0.26,0.62,0.04,0.6,0.28,leaf:Lerp(Color3.new(1,1,0),0.15),Enum.Material.Grass)
        sphere("Branch",0.26,0.63,-0.04,0.6,0.31,leaf,Enum.Material.Grass)
    else
        for j = 0, 2 do
            sphere(j == 0 and "Crown" or "Needles",0,0.49+j*0.16,0,1-j*0.22,0.38,
                leaf:Lerp(Color3.new(0.6,1,0.8),j*0.10),Enum.Material.Grass)
        end
        if style == "C" then
            for j = 1, 5 do
                local angle = j*math.pi*0.4
                sphere("Glow",0.46*math.cos(angle),0.41+j*0.026,0.46*math.sin(angle),
                    0.066,0.024,Color3.fromRGB(136,255,218),Enum.Material.Neon)
            end
        end
    end
end

local blocked = 0
for _, it in ipairs(items) do
    local oid = tostring(it.objectId or "")
    local layerName = tostring(it.layer or "default")
    local layerFolder = root:FindFirstChild(layerName)
    if not layerFolder then
        layerFolder = Instance.new("Folder")
        layerFolder.Name = layerName
        layerFolder.Parent = root
    end

    local fp = it.footprint or {{4, 4, 4}}
    local sc = tonumber(it.scale) or 1.0
    local sx, sy, sz = (tonumber(fp[1]) or 4) * sc, (tonumber(fp[2]) or 4) * sc, (tonumber(fp[3]) or 4) * sc
    local p = it.pos or {{0, 0, 0}}
    local px, py, pz = tonumber(p[1]) or 0, tonumber(p[2]) or 0, tonumber(p[3]) or 0
    if it.snapToGround == true then
        local rp = RaycastParams.new()
        rp.FilterType = Enum.RaycastFilterType.Exclude
        rp.FilterDescendantsInstances = {{layerFolder}}
        local hit = ws:Raycast(Vector3.new(px, py + 80, pz), Vector3.new(0, -300, 0), rp)
        if it.treeStyle then
            local surface = hit and hit.Instance
            if not hit or hit.Normal.Y < 0.72 or hit.Material == Enum.Material.Water
                or (not surface:IsA("Terrain") and (not surface.Anchored or surface:IsA("SpawnLocation")
                or surface:GetAttribute("GameCraftLocked") or surface.Size.X < sx or surface.Size.Z < sz
                or not (hit.Material == Enum.Material.Grass or hit.Material == Enum.Material.Ground
                    or string.find(string.lower(surface.Name), "ground") or surface.Name == "Baseplate"))) then
                blocked += 1
                continue
            end
        end
        if hit then py = hit.Position.Y end
    end

    local mdl = Instance.new("Model")
    mdl.Name = tostring(it.name or it.assetId or "MapItem")
    mdl:SetAttribute("GameCraftObjectId", oid)
    mdl:SetAttribute("GameCraftAssetId", tostring(it.assetId or ""))
    if it.assetVersionId and tostring(it.assetVersionId) ~= "" then
        mdl:SetAttribute("GameCraftAssetVersionId", tostring(it.assetVersionId))
    end
    mdl:SetAttribute("GameCraftLayer", layerName)
    if it.treeStyle and it.parts then mdl:SetAttribute("GameCraftForest", true) end
    mdl:SetAttribute("GameCraftLocked", it.locked == true)
    mdl:SetAttribute("GameCraftBaseRotY", tonumber(it.rotY) or 0)
    if it.proceduralType and tostring(it.proceduralType) ~= "" then
        mdl:SetAttribute("GameCraftProceduralType", tostring(it.proceduralType))
    end
    mdl.Parent = layerFolder

    local body = nil
    if type(it.parts) == "table" and #it.parts > 0 then
        local baseCF = CFrame.new(px, py, pz) * CFrame.Angles(0, math.rad(tonumber(it.rotY) or 0), 0)
        for pidx, pt in ipairs(it.parts) do
            local shp = string.lower(tostring(pt.shape or "block"))
            local part = Instance.new(shp == "wedge" and "WedgePart" or "Part")
            part.Name = tostring(pt.name or ("Part_" .. tostring(pidx)))
            part.Anchored = true
            part:SetAttribute("GameCraftManaged", true)
            local pPos = pt.pos or {{0, 0, 0}}
            local pSz = pt.size or {{1, 1, 1}}
            local pRot = pt.rot or {{0, 0, 0}}
            local lx = (tonumber(pPos[1]) or 0) * sc
            local ly = (tonumber(pPos[2]) or 0) * sc
            local lz = (tonumber(pPos[3]) or 0) * sc
            local pw = math.max(0.05, (tonumber(pSz[1]) or 1) * sc)
            local ph = math.max(0.05, (tonumber(pSz[2]) or 1) * sc)
            local pd = math.max(0.05, (tonumber(pSz[3]) or 1) * sc)
            local rx = tonumber(pRot[1]) or 0
            local ry = tonumber(pRot[2]) or 0
            local rz = tonumber(pRot[3]) or 0
            local localCF = CFrame.new(lx, ly, lz) * CFrame.Angles(rx, ry, rz)
            if shp == "ball" or shp == "sphere" then
                part.Shape = Enum.PartType.Ball
                part.Size = Vector3.new(pw, ph, pd)
            elseif shp == "cylinder" then
                part.Shape = Enum.PartType.Cylinder
                part.Size = Vector3.new(ph, pw, pd)
                localCF = localCF * CFrame.Angles(0, 0, math.rad(90))
            elseif shp == "cone" then
                part.Shape = Enum.PartType.Block
                part.Size = Vector3.new(pw, ph, pd)
                part:SetAttribute("GameCraftShape", "cone")
                local mesh = Instance.new("SpecialMesh")
                mesh.MeshType = Enum.MeshType.FileMesh
                mesh.MeshId = "rbxassetid://1033714"
                mesh.Scale = Vector3.new(pw * 0.5, ph * 0.5, pd * 0.5)
                mesh.Parent = part
            else
                if part:IsA("Part") then part.Shape = Enum.PartType.Block end
                part.Size = Vector3.new(pw, ph, pd)
            end
            part.CFrame = baseCF * localCF
            part.Color = hexToColor3(pt.color or it.color)
            part.Transparency = math.clamp(tonumber(pt.transparency) or 0, 0, 1)
            pcall(function() part.Material = Enum.Material[tostring(pt.material or it.material or "SmoothPlastic")] end)
            part.Parent = mdl
            if not body then
                body = part
                mdl.PrimaryPart = part
            end
        end
        if body and type(it.vfxSockets) == "table" then
            for _, sk in ipairs(it.vfxSockets) do
                local att = Instance.new("Attachment")
                att.Name = tostring(sk.name or "Socket_VFX")
                local off = sk.offset or {{0, 0, 0}}
                att.Position = Vector3.new((tonumber(off[1]) or 0) * sc, (tonumber(off[2]) or 0) * sc, (tonumber(off[3]) or 0) * sc)
                att.Parent = body
            end
        end
    else
        body = Instance.new("Part")
        body.Name = "Body"
        body.Anchored = true
        body.Size = Vector3.new(sx, sy, sz)
        body.CFrame = CFrame.new(px, py + sy * 0.5, pz) * CFrame.Angles(0, math.rad(tonumber(it.rotY) or 0), 0)
        body.Color = hexToColor3(it.color)
        pcall(function() body.Material = Enum.Material[tostring(it.material or "SmoothPlastic")] end)
        body.Parent = mdl
        mdl.PrimaryPart = body
        if it.assetId == "camp_pine_tree" then
            growTree(mdl, body, it.treeStyle or "A", px, py, pz, sx, sy, sz, body.Color)
        end
    end

    if it.hasLight == true then
        local pl = Instance.new("PointLight")
        pl.Name = "AssetLight"
        pl.Color = hexToColor3(it.lightColor or "#ffcf87")
        pl.Brightness = tonumber(it.lightBrightness) or 2.0
        pl.Range = tonumber(it.lightRange) or 20.0
        pl.Enabled = true
        pl.Shadows = true
        pl.Parent = body
    end
    table.insert(placed, {{
        objectId = oid,
        assetId = tostring(it.assetId or ""),
        name = mdl.Name,
        path = mdl:GetFullName(),
        pos = {{math.floor(px*100+0.5)/100, math.floor(py*100+0.5)/100, math.floor(pz*100+0.5)/100}},
        rotY = math.floor((tonumber(it.rotY) or 0)*100+0.5)/100,
        scale = sc,
        layer = layerName,
        locked = it.locked == true,
    }})
end
return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, placed = placed, blocked = blocked}}) .. "@@END_GAS_JSON@@"
"""


def scatter_arguments(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize explicit asset references for HTTP and tool requests."""
    assets = payload.get("assetIds") or [payload.get("assetId")]
    return dict(region=list(payload.get("region") or payload.get("bounds") or []),
                asset_ids=["camp_pine_tree" if a == "camp_pine" else a for a in assets],
                max_items=int(payload.get("maxItems", payload.get("count", 60))),
                density=float(payload.get("density", 0.012)), min_spacing=float(payload.get("minSpacing", 6)),
                seed=int(payload.get("seed", 42)), layer=str(payload.get("layer") or "foliage"),
                extra_keepouts=payload.get("extraKeepouts"))


async def scatter_request(editor, payload, *, apply=False, bridge=None):
    """Reject malformed workbench and agent inputs before accessing Studio.

    When ``apply=True`` and ``planId`` is provided, execution uses the frozen
    geometry and immutable ``assetVersionId`` snapshot persisted at preview time
    (preventing silent draft/LOD swaps between preview and commit, and enabling
    lightweight ``{planId, projectId}`` commits without re-uploading placements).
    """
    req_project_id = str(payload.get("projectId") or "")
    now_ts = int(time.time())
    plan_id = str(payload.get("planId") or "").strip() if apply else ""
    saved_plan: dict[str, Any] | None = None
    expected_sid = ""

    if apply and plan_id:
        saved_plan = (editor._load().get("scatterPlans") or {}).get(plan_id)
        if not saved_plan:
            return {"ok": False, "error": "预览计划已失效，请重新预览撒点后再写入。"}
        if saved_plan.get("expiresAt") and now_ts > int(saved_plan["expiresAt"]):
            return {"ok": False, "error": "预览计划已过期，请重新预览撒点后再写入。"}
        if str(saved_plan.get("projectId") or "") != req_project_id:
            return {"ok": False, "error": "项目已切换，请重新预览撒点后再写入。"}

    # Allow lightweight {planId, projectId} submit by defaulting missing args from saved_plan.params
    effective_payload = payload
    if apply and saved_plan and isinstance(saved_plan.get("params"), dict):
        sp = saved_plan["params"]
        if not any(k in payload for k in ("region", "bounds", "assetIds", "assetId")):
            effective_payload = {
                **sp,
                **payload,
            }

    try:
        assets = effective_payload.get("assetIds")
        if assets is not None and (not isinstance(assets, list) or not assets):
            raise ValueError
        for field in ("maxItems", "count", "seed"):
            if field in effective_payload and (isinstance(effective_payload[field], bool)
                    or int(effective_payload[field]) != float(effective_payload[field])):
                raise ValueError
        args = scatter_arguments(effective_payload)
        if not all(isinstance(a, str) and a.strip() for a in args["asset_ids"]):
            raise ValueError
        for zone in args["extra_keepouts"] or []:
            if not isinstance(zone, dict) or not isinstance(zone.get("pos"), list) or len(zone["pos"]) != 3:
                raise ValueError
            if (not all(math.isfinite(x) for x in zone["pos"]) or not math.isfinite(zone.get("radius", 6))
                    or zone.get("radius", 6) < 0):
                raise ValueError
    except (TypeError, ValueError, OverflowError):
        return {"ok": False, "error": "请检查撒点区域、素材、数量、间距和避让范围。"}

    req_params = _normalize_scatter_params(args)
    if apply:
        if saved_plan is not None:
            if saved_plan.get("params") and saved_plan["params"] != req_params:
                return {"ok": False, "error": "撒点参数已改变，请重新预览后再写入。"}
            expected_sid = str(saved_plan.get("studioId") or "")
            if bridge is not None:
                studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.06)
                live_sid = editable_studio_id(studios)
                if not expected_sid:
                    return {"ok": False, "error": "离线预览计划尚未绑定目标工程，请重新预览确认目标后再写入。"}
                if not live_sid or live_sid != expected_sid:
                    return {"ok": False, "error": "工程已切换，请重新预览撒点后再写入。"}
            if saved_plan.get("assetDefs") and saved_plan.get("instances"):
                frozen_placements = _expand_placements(saved_plan["assetDefs"], saved_plan["instances"])
                if not frozen_placements:
                    return {"ok": False, "error": "预览计划落点为空，请重新预览后再写入。"}
                if "expectedPlacements" in payload:
                    exp_pl = payload["expectedPlacements"]
                    if not isinstance(exp_pl, list) or _strip_shared_nones(exp_pl) != _strip_shared_nones(frozen_placements):
                        return {"ok": False, "error": "落点已变化，请重新预览后再写入。"}
                # N13 stale preview protection: check protection zones, locks, and asset versions
                live_state = editor._load()
                editor.library.refresh()
                cur_road_digest = _road_corridors_digest(live_state.get("roadCorridors") or [])
                cur_locked_digest = _locked_objects_digest(live_state.get("lockedObjects") or {})
                stale_reasons: list[str] = []
                if saved_plan.get("roadCorridorsDigest") and cur_road_digest != saved_plan["roadCorridorsDigest"]:
                    stale_reasons.append("road_corridors_changed")
                if saved_plan.get("lockedObjectsDigest") and cur_locked_digest != saved_plan["lockedObjectsDigest"]:
                    stale_reasons.append("locked_objects_changed")
                if stale_reasons:
                    return {
                        "ok": False,
                        "errorCode": "PREVIEW_STALE",
                        "staleReasons": stale_reasons,
                        "error": "保护区或锁定对象已变化，旧预览摘要已失效，请重新预览后再写入。",
                    }
                saved_versions = dict(saved_plan.get("assetVersions") or {})
                req_versions = payload.get("assetVersions")
                if isinstance(req_versions, dict) and saved_versions:
                    if req_versions != saved_versions:
                        return {
                            "ok": False,
                            "errorCode": "PREVIEW_STALE",
                            "staleReasons": ["asset_version_mismatch"],
                            "error": "资产版本已变化，请重新预览后再写入。",
                        }
                live_versions: dict[str, str] = {}
                for aid in saved_versions:
                    lib_asset = editor.library.get_asset(aid)
                    if lib_asset is not None:
                        live_versions[aid] = str(lib_asset.get("assetVersionId") or lib_asset.get("versionId") or saved_versions[aid])
                    else:
                        live_versions[aid] = saved_versions[aid]
                live_asset_changed = bool(saved_versions) and (live_versions != saved_versions)
                supplied_digest = str(payload.get("previewDigest") or payload.get("expectedPreviewDigest") or "").strip()
                if supplied_digest:
                    saved_digest = str(saved_plan.get("previewDigest") or "")
                    live_digest = _compute_preview_digest(
                        params=saved_plan.get("params") or req_params,
                        asset_versions=live_versions,
                        road_digest=cur_road_digest,
                        locked_digest=cur_locked_digest,
                        placements=frozen_placements,
                    )
                    if supplied_digest != saved_digest or (live_asset_changed and supplied_digest != live_digest):
                        reasons = ["preview_digest_mismatch"]
                        if live_asset_changed:
                            reasons.append("asset_version_replaced")
                        return {
                            "ok": False,
                            "errorCode": "PREVIEW_DIGEST_STALE",
                            "staleReasons": reasons,
                            "error": "预览摘要已失效（保护区/锁定/种子或资产版本已变化），请重新预览后再写入。",
                        }
                elif payload.get("requireLatestAssetVersions") and live_asset_changed:
                    return {
                        "ok": False,
                        "errorCode": "PREVIEW_DIGEST_STALE",
                        "staleReasons": ["asset_version_replaced"],
                        "error": "资产版本已更新，请重新预览后再写入。",
                    }
                # Per-item target boundary & version validation (neighbor 0 writes)
                plan_region = req_params["region"]
                out_of_region = [str(it.get("objectId") or "") for it in frozen_placements if not _placement_in_region(it, plan_region)]
                if out_of_region:
                    return {
                        "ok": False,
                        "errorCode": "OUT_OF_REGION",
                        "outOfRegionIds": out_of_region,
                        "error": f"检测到 {len(out_of_region)} 个目标超出预览区域边界，已拒绝写入（邻区 0 写入）。",
                    }
                ver_mismatch = [
                    str(it.get("objectId") or "")
                    for it in frozen_placements
                    if saved_versions.get(str(it.get("assetId") or ""))
                    and str(it.get("assetVersionId") or "") != saved_versions[str(it.get("assetId") or "")]
                ]
                if ver_mismatch:
                    return {
                        "ok": False,
                        "errorCode": "ASSET_VERSION_MISMATCH",
                        "mismatchedObjectIds": ver_mismatch,
                        "error": "部分目标的资产版本与预览快照不一致，已拒绝写入。",
                    }
                plan_meta = {
                    "projectId": req_project_id,
                    "planId": plan_id,
                    "previewDigest": str(saved_plan.get("previewDigest") or ""),
                    "seed": req_params["seed"],
                    "region": req_params["region"],
                    "assetVersions": saved_versions,
                    "placedVersionMode": "frozen_snapshot" if live_asset_changed else "current",
                    "estimatedTriangles": sum(int(it.get("triangles") or 120) for it in frozen_placements),
                }
                total_tris = plan_meta["estimatedTriangles"]
                plan_meta["performanceTier"] = "low" if total_tris <= 8000 else ("medium" if total_tris <= 25000 else "high")
                out = await editor._execute_batch(
                    bridge,
                    studio_id=expected_sid,
                    placements=frozen_placements,
                    kind="scatter",
                    label=f"框选布景 seed={req_params['seed']} ({len(frozen_placements)}件)",
                    meta=plan_meta,
                )
                if out.get("ok"):
                    from .creation_flow import build_operation_envelope
                    out["planId"] = plan_id
                    out["previewDigest"] = str(saved_plan.get("previewDigest") or "")
                    out["assetVersions"] = saved_versions
                    out["liveAssetVersionChanged"] = live_asset_changed
                    out["placedVersionMode"] = plan_meta["placedVersionMode"]
                    out["neighborWrites"] = 0
                    out["estimate"] = {
                        "ok": True,
                        "seed": req_params["seed"],
                        "region": req_params["region"],
                        "estimatedCount": len(frozen_placements),
                        "estimatedTriangles": total_tris,
                        "performanceTier": plan_meta["performanceTier"],
                    }
                    out["envelope"] = build_operation_envelope(
                        project_id=req_project_id,
                        engine_session_id=str((out.get("batch") or {}).get("studioId") or expected_sid),
                        target_ids=[str(o.get("objectId") or "") for o in (out.get("objects") or []) if isinstance(o, dict)],
                        base_revision=",".join(f"{k}:{v}" for k, v in sorted(saved_versions.items())),
                        plan_id=plan_id,
                        operation_id=str(out.get("batchId") or ""),
                    )
                return out
        if "expectedPlacements" in payload:
            preview = editor.estimate_scatter(**args)
            if not preview.get("placements") or preview["placements"] != payload["expectedPlacements"]:
                return {"ok": False, "error": "落点已变化，请重新预览后再写入。"}
        return await editor.scatter_region(bridge, studio_id=expected_sid, project_id=req_project_id, **args)
    generated = None
    if "generatedParts" in payload:
        from ..agent.editor_tasks import _generated_asset
        try:
            generated = _generated_asset(payload["generatedParts"], "原创地图素材")
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if args["asset_ids"] != [generated["assetId"]]:
            return {"ok": False, "error": "原创部件已改变，请重新生成预览。"}
        args["generated_asset"] = generated
    plan = editor.estimate_scatter(**args)
    if plan.get("ok"):
        sid = ""
        if bridge is not None:
            studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.06)
            sid = editable_studio_id(studios) or ""
        plan_id = f"plan_{uuid.uuid4().hex[:10]}"
        asset_defs, compact_insts = _compact_placements(plan.get("placements") or [])
        asset_versions = {
            aid: str((editor.library.get_asset(aid) or {}).get("assetVersionId") or (editor.library.get_asset(aid) or {}).get("versionId") or f"av_{aid}_v1")
            for aid in args["asset_ids"]
        }
        if generated:
            asset_versions[generated["assetId"]] = generated["assetVersionId"]
        editor._state = editor._load()
        road_digest = str(plan.get("roadCorridorsDigest") or _road_corridors_digest(editor._state.get("roadCorridors") or []))
        locked_digest = str(plan.get("lockedObjectsDigest") or _locked_objects_digest(editor._state.get("lockedObjects") or {}))
        preview_digest = _compute_preview_digest(
            params=req_params,
            asset_versions=asset_versions,
            road_digest=road_digest,
            locked_digest=locked_digest,
            placements=plan.get("placements") or [],
        )
        plans = editor._state.setdefault("scatterPlans", {})
        # Prune expired entries first
        for pk in [k for k, v in plans.items() if v.get("expiresAt") and now_ts > int(v["expiresAt"])]:
            plans.pop(pk, None)
        plans[plan_id] = {
            "planId": plan_id,
            "previewDigest": preview_digest,
            "roadCorridorsDigest": road_digest,
            "lockedObjectsDigest": locked_digest,
            "projectId": req_project_id,
            "studioId": sid,
            "params": req_params,
            "assetVersions": asset_versions,
            "assetDefs": asset_defs,
            "instances": compact_insts,
            "createdAt": now_ts,
            "expiresAt": now_ts + SCATTER_PLAN_TTL_SECONDS,
        }
        if len(plans) > SCATTER_PLAN_MAX_KEEP:
            oldest = sorted(plans.items(), key=lambda kv: kv[1].get("createdAt", 0))[: len(plans) - SCATTER_PLAN_MAX_KEEP]
            for k, _ in oldest:
                plans.pop(k, None)
        editor._save()
        plan["planId"] = plan_id
        plan["previewDigest"] = preview_digest
        plan["roadCorridorsDigest"] = road_digest
        plan["lockedObjectsDigest"] = locked_digest
        plan["studioId"] = sid
        plan["assetVersions"] = asset_versions
    return plan


def _map_snapshot_luau(object_ids: list[str]) -> str:
    return f"""
local HttpService = game:GetService("HttpService")
local ws = workspace
local wanted = {{}}
for _, id in ipairs(HttpService:JSONDecode({json.dumps(json.dumps(object_ids))})) do wanted[id] = true end
local found = {{}}
local instances = {{}}
local function fingerprint(root)
    local rows = {{}}
    for _, item in ipairs(root:GetDescendants()) do
        local row = {{item:GetFullName(), item.ClassName}}
        if item:IsA("BasePart") then
            table.insert(row, item.Color:ToHex())
            table.insert(row, item.Material.Name)
            table.insert(row, tostring(item.Size))
            table.insert(row, tostring(item.CFrame))
            table.insert(row, item.Transparency)
            table.insert(row, item.CanCollide)
            table.insert(row, item.Anchored)
            if item:IsA("Part") then table.insert(row, item.Shape.Name) end
        elseif item:IsA("Light") then
            table.insert(row, item.Color:ToHex())
            table.insert(row, item.Brightness)
            table.insert(row, item.Range)
            table.insert(row, item.Enabled)
        end
        for key,value in pairs(item:GetAttributes()) do
            table.insert(rows, item:GetFullName() .. ":" .. key .. "=" .. tostring(value))
        end
        table.insert(rows, HttpService:JSONEncode(row))
    end
    for key,value in pairs(root:GetAttributes()) do
        if key ~= "GameCraftLocked" then table.insert(rows, key .. "=" .. tostring(value)) end
    end
    table.sort(rows)
    return HttpService:JSONEncode(rows)
end
for _, d in ipairs(ws:GetDescendants()) do
    if d:IsA("Model") or d:IsA("BasePart") then
        local oid = d:GetAttribute("GameCraftObjectId")
        if type(oid) == "string" and wanted[oid] then
            if instances[oid] then
                return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok=false,error="duplicate_id"}}) .. "@@END_GAS_JSON@@"
            end
            instances[oid] = d
            local cf, sz
            if d:IsA("Model") then
                local ok, bcf, bsz = pcall(function() return d:GetBoundingBox() end)
                if ok then cf, sz = bcf, bsz end
            else
                cf, sz = d.CFrame, d.Size
            end
            if cf and sz then
                local _, ry, _ = cf:ToOrientation()
                local baseY = cf.Position.Y - sz.Y * 0.5
                -- Asymmetric generated crowns can offset the bounding box from the planting point.
                local trunk = d:FindFirstChild("Trunk")
                if d:GetAttribute("GameCraftForest") and trunk and trunk:IsA("BasePart") and d:FindFirstChild("Crown") then
                    cf = trunk.CFrame
                    baseY = cf.Position.Y - (trunk:IsA("Part") and trunk.Shape == Enum.PartType.Cylinder and trunk.Size.X or trunk.Size.Y) * 0.5
                    ry = math.rad(tonumber(d:GetAttribute("GameCraftBaseRotY")) or 0)
                end
                found[oid] = {{
                    objectId = oid,
                    fingerprint = fingerprint(d),
                    tree = d:FindFirstChild("Trunk") ~= nil and d:FindFirstChild("Crown") ~= nil,
                    glowing = d:FindFirstChild("Glow") ~= nil,
                    assetId = tostring(d:GetAttribute("GameCraftAssetId") or ""),
                    assetVersionId = (d:GetAttribute("GameCraftAssetVersionId") and tostring(d:GetAttribute("GameCraftAssetVersionId")) or nil),
                    name = d.Name,
                    path = d:GetFullName(),
                    pos = {{math.floor(cf.Position.X*100+0.5)/100, math.floor(baseY*100+0.5)/100, math.floor(cf.Position.Z*100+0.5)/100}},
                    rotY = math.floor(math.deg(ry)*100+0.5)/100,
                    layer = tostring(d:GetAttribute("GameCraftLayer") or "default"),
                    locked = d:GetAttribute("GameCraftLocked") == true,
                }}
            end
        end
    end
end
"""


def build_read_map_objects_luau(object_ids: list[str]) -> str:
    return _map_snapshot_luau(object_ids) + 'return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok=true,objects=found}) .. "@@END_GAS_JSON@@"'


def build_inspect_instance_spatial_luau(object_ids: list[str] | None = None) -> str:
    """Read live spatial geometry, doorways, parts, sockets, and lights for target objects (EN-C04 / MP-C08)."""
    ids_list = [str(x).strip() for x in (object_ids or []) if str(x).strip()]
    return f"""
local HttpService = game:GetService("HttpService")
local ws = workspace
local reqIds = HttpService:JSONDecode({json.dumps(json.dumps(ids_list))})
local wanted = {{}}
local filterAll = (#reqIds == 0)
for _, id in ipairs(reqIds) do wanted[id] = true end
local function r3(v)
    return {{math.floor(v.X*1000+0.5)/1000, math.floor(v.Y*1000+0.5)/1000, math.floor(v.Z*1000+0.5)/1000}}
end
local function hexOf(c)
    return string.format("#%02x%02x%02x", math.floor(c.R*255+0.5), math.floor(c.G*255+0.5), math.floor(c.B*255+0.5))
end
local function isDoorName(name)
    local low = string.lower(tostring(name or ""))
    return string.find(low, "door", 1, true) ~= nil
        or string.find(low, "entrance", 1, true) ~= nil
        or string.find(low, "gate", 1, true) ~= nil
        or string.find(tostring(name or ""), "门", 1, true) ~= nil
        or string.find(tostring(name or ""), "入口", 1, true) ~= nil
end
local objects = {{}}
for _, d in ipairs(ws:GetDescendants()) do
    if d:IsA("Model") or d:IsA("BasePart") then
        local oid = d:GetAttribute("GameCraftObjectId")
        if type(oid) == "string" and oid ~= "" and (filterAll or wanted[oid]) then
            local pivotCF, bcf, bsz
            if d:IsA("Model") then
                local okP, pcf = pcall(function() return d:GetPivot() end)
                local okB, cf0, sz0 = pcall(function() return d:GetBoundingBox() end)
                pivotCF = (okP and pcf) or (okB and cf0) or CFrame.new()
                bcf = (okB and cf0) or pivotCF
                bsz = (okB and sz0) or Vector3.new(1, 1, 1)
            else
                pivotCF, bcf, bsz = d.CFrame, d.CFrame, d.Size
            end
            local _, ry, _ = pivotCF:ToOrientation()
            local parts, doorways, sockets, lights = {{}}, {{}}, {{}}, {{}}
            local function scanPart(p)
                local wPos = p.Position
                local lPos = pivotCF:PointToObjectSpace(wPos)
                local fwd = p.CFrame.LookVector
                local isDoor = isDoorName(p.Name)
                table.insert(parts, {{
                    name = p.Name,
                    className = p.ClassName,
                    color = hexOf(p.Color),
                    material = p.Material.Name,
                    transparency = math.floor(p.Transparency*1000+0.5)/1000,
                    size = r3(p.Size),
                    worldPos = r3(wPos),
                    localPos = r3(lPos),
                    forward = r3(fwd),
                    isDoorway = isDoor,
                }})
                if isDoor then
                    local rel = Vector3.new(wPos.X - bcf.Position.X, 0, wPos.Z - bcf.Position.Z)
                    local outN
                    if rel.Magnitude > 0.05 then
                        outN = rel.Unit
                    else
                        local fFlat = Vector3.new(fwd.X, 0, fwd.Z)
                        outN = (fFlat.Magnitude > 0.05) and fFlat.Unit or Vector3.new(0, 0, -1)
                    end
                    local outLocal = pivotCF:VectorToObjectSpace(outN)
                    local halfDepth = math.min(p.Size.X, p.Size.Z) * 0.5
                    local recWorld = wPos + outN * (halfDepth + 0.8) + Vector3.new(0, p.Size.Y * 0.35, 0)
                    local recLocal = pivotCF:PointToObjectSpace(recWorld)
                    table.insert(doorways, {{
                        name = p.Name,
                        worldPos = r3(wPos),
                        localPos = r3(lPos),
                        size = r3(p.Size),
                        outwardNormal = r3(outN),
                        outwardLocalNormal = r3(outLocal),
                        clearanceWidth = math.floor(math.max(p.Size.X, p.Size.Z)*1000+0.5)/1000,
                        clearanceHeight = math.floor(p.Size.Y*1000+0.5)/1000,
                        recommendedLanternWorldPos = r3(recWorld),
                        recommendedLanternLocalPos = r3(recLocal),
                    }})
                end
            end
            if d:IsA("BasePart") then scanPart(d) end
            for _, desc in ipairs(d:GetDescendants()) do
                if desc:IsA("BasePart") then
                    scanPart(desc)
                elseif desc:IsA("Attachment") then
                    local wPos = desc.WorldPosition
                    local lPos = pivotCF:PointToObjectSpace(wPos)
                    table.insert(sockets, {{
                        name = desc.Name,
                        parentPart = desc.Parent and desc.Parent.Name or "",
                        partLocalPos = r3(desc.Position),
                        localPos = r3(lPos),
                        worldPos = r3(wPos),
                    }})
                elseif desc:IsA("Light") then
                    local par = desc.Parent
                    local wPos = nil
                    if par and par:IsA("Attachment") then
                        wPos = par.WorldPosition
                    elseif par and par:IsA("BasePart") then
                        wPos = par.Position
                    end
                    local lPos = wPos and pivotCF:PointToObjectSpace(wPos) or nil
                    local lRange = nil
                    local okR, rv = pcall(function() return desc.Range end)
                    if okR then lRange = rv end
                    table.insert(lights, {{
                        name = desc.Name,
                        className = desc.ClassName,
                        parentName = par and par.Name or "",
                        parentClass = par and par.ClassName or "",
                        parentPath = par and par:GetFullName() or "",
                        color = hexOf(desc.Color),
                        brightness = desc.Brightness,
                        range = lRange,
                        enabled = desc.Enabled == true,
                        worldPos = wPos and r3(wPos) or nil,
                        localPos = lPos and r3(lPos) or nil,
                        attachedInsideTarget = true,
                    }})
                end
            end
            objects[oid] = {{
                objectId = oid,
                name = d.Name,
                path = d:GetFullName(),
                locked = d:GetAttribute("GameCraftLocked") == true,
                assetId = tostring(d:GetAttribute("GameCraftAssetId") or ""),
                assetVersionId = tostring(d:GetAttribute("GameCraftAssetVersionId") or ""),
                pivot = r3(pivotCF.Position),
                rotY = math.floor(math.deg(ry)*100+0.5)/100,
                bboxCenter = r3(bcf.Position),
                bboxSize = r3(bsz),
                forward = r3(pivotCF.LookVector),
                right = r3(pivotCF.RightVector),
                up = r3(pivotCF.UpVector),
                parts = parts,
                doorways = doorways,
                sockets = sockets,
                lights = lights,
            }}
        end
    end
end
return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, objects = objects}}) .. "@@END_GAS_JSON@@"
"""


def build_delete_map_objects_luau(object_ids: list[str], expected: dict[str, Any]) -> str:
    return _map_snapshot_luau(object_ids) + f"""
local expected = HttpService:JSONDecode({json.dumps(json.dumps(expected))})
local removed = {{}}
-- Recheck the live tree in the same engine call, before destroying any object.
for oid, prior in pairs(expected) do
    local live = found[oid]
    if not live or live.locked or live.path ~= prior.path or live.fingerprint ~= prior.fingerprint then
        return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok=false,error="conflict"}}) .. "@@END_GAS_JSON@@"
    end
end
for oid, d in pairs(instances) do
    if expected[oid] then
        d:Destroy()
        table.insert(removed, oid)
    end
end
return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, removed = removed}}) .. "@@END_GAS_JSON@@"
"""


def build_set_map_locks_luau(object_ids: list[str], locked: bool) -> str:
    return f"""
local HttpService = game:GetService("HttpService")
local ws = workspace
local wanted = {{}}
for _, id in ipairs(HttpService:JSONDecode({json.dumps(json.dumps(object_ids))})) do wanted[id] = true end
local updated, targets = {{}}, {{}}
for _, d in ipairs(ws:GetDescendants()) do
    if d:IsA("Model") or d:IsA("BasePart") then
        local oid = d:GetAttribute("GameCraftObjectId")
        if type(oid) == "string" and wanted[oid] then
            if targets[oid] then
                return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok=false, error="duplicate_id"}}) .. "@@END_GAS_JSON@@"
            end
            targets[oid] = d
        end
    end
end
for oid in pairs(wanted) do
    if not targets[oid] then
        return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok=false, error="missing_target"}}) .. "@@END_GAS_JSON@@"
    end
end
for oid, d in pairs(targets) do
    d:SetAttribute("GameCraftLocked", {"true" if locked else "false"})
    if d:GetAttribute("GameCraftLocked") == {"true" if locked else "false"} then
        table.insert(updated, oid)
    end
end
return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, updated = updated, locked = {"true" if locked else "false"}}}) .. "@@END_GAS_JSON@@"
"""


def build_camp_fixture_luau() -> str:
    """Build only when absent. Fixture Workspace.__GAS_RAINY_CAMP_TEST__ with ground, road, and locked Cabin."""
    return r"""
local HttpService = game:GetService("HttpService")
local ws = workspace
local rootName = "__GAS_RAINY_CAMP_TEST__"
local old = ws:FindFirstChild(rootName)
if old then return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = false, error = "fixture_exists"}) .. "@@END_GAS_JSON@@" end
local root = Instance.new("Folder")
root.Name = rootName
root.Parent = ws

local ground = Instance.new("Part")
ground.Name = "CampGround"
ground.Anchored = true
ground.Size = Vector3.new(120, 2, 120)
ground.Position = Vector3.new(0, -1, 0)
ground.Color = Color3.fromRGB(48, 62, 46)
ground.Material = Enum.Material.Grass
ground.Parent = root

local road = Instance.new("Part")
road.Name = "CampRoad"
road.Anchored = true
road.Size = Vector3.new(8, 0.25, 110)
road.Position = Vector3.new(0, 0.125, 0)
road.Color = Color3.fromRGB(96, 86, 74)
road.Material = Enum.Material.Mud
road:SetAttribute("GameCraftObjectId", "gc_camp_road_main")
road:SetAttribute("GameCraftLocked", true)
road.Parent = root

local cabin = Instance.new("Model")
cabin.Name = "Cabin"
cabin:SetAttribute("GameCraftObjectId", "gc_camp_cabin_1")
cabin:SetAttribute("GameCraftAssetId", "camp_cabin")
cabin:SetAttribute("GameCraftLayer", "structures")
cabin:SetAttribute("GameCraftLocked", true)
cabin.Parent = root
local cb = Instance.new("Part")
cb.Name = "Body"
cb.Anchored = true
cb.Size = Vector3.new(12, 8, 10)
cb.Position = Vector3.new(-16, 4, -8)
cb.Color = Color3.fromRGB(110, 76, 50)
cb.Material = Enum.Material.WoodPlanks
cb.Parent = cabin
cabin.PrimaryPart = cb

return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = true, fixtureRoot = root:GetFullName(), cabinId = "gc_camp_cabin_1", roadId = "gc_camp_road_main"}) .. "@@END_GAS_JSON@@"
"""


def editable_studio_id(studios) -> str:
    usable = [s for s in studios if s.get("id") and s.get("mode") != "Unavailable"]
    if len(usable) == 1 and usable[0].get("mode", "Edit") == "Edit":
        return str(usable[0]["id"])
    return ""


class MapEditorEngine:
    """Layer/Lock/Group manager + Deterministic Box-Scatter + Conflict-Aware Batch Undo."""

    def __init__(self, data_dir: Path, max_batches: int = 40) -> None:
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "map_editor_state.json"
        self.max_batches = max_batches
        self._undo_lock = asyncio.Lock()
        self.on_undo = None
        self.on_redo = None
        self.library = AssetLibraryStore(self.data_dir)
        self._state = self._load()

    def _sync_creation_flow_lifecycle(
        self,
        *,
        removed_ids: list[str] | None = None,
        restored_ids: list[str] | None = None,
        batch_id: str = "",
    ) -> None:
        """Keep creation_flows.json instanceRefs lifecycle status synced with undo/redo."""
        rem = [str(x).strip() for x in (removed_ids or []) if str(x).strip()]
        res = [str(x).strip() for x in (restored_ids or []) if str(x).strip()]
        if not rem and not res:
            return
        flow_path = self.data_dir / "creation_flows.json"
        if not flow_path.is_file():
            return
        try:
            raw = json.loads(flow_path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(raw, dict):
            return
        irefs = raw.setdefault("instanceRefs", {})
        m2d = raw.get("mapObjectToDraft") or {}
        now_s = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        changed = False
        for oid in rem:
            ref = irefs.get(oid)
            if not isinstance(ref, dict):
                draft_id = str(m2d.get(oid) or "")
                if not draft_id:
                    continue
                ref = {"objectId": oid, "draftId": draft_id}
                irefs[oid] = ref
            ref["status"] = "removed"
            ref["statusUpdatedAt"] = now_s
            if batch_id:
                ref["lastBatchId"] = str(batch_id)
            changed = True
        for oid in res:
            ref = irefs.get(oid)
            if not isinstance(ref, dict):
                draft_id = str(m2d.get(oid) or "")
                if not draft_id:
                    continue
                ref = {"objectId": oid, "draftId": draft_id}
                irefs[oid] = ref
            ref["status"] = "restored"
            ref["statusUpdatedAt"] = now_s
            if batch_id:
                ref["lastBatchId"] = str(batch_id)
            changed = True
        if changed:
            _atomic_write_json(flow_path, raw)

    @staticmethod
    def _backfill_legacy_op_seq(raw: dict[str, Any]) -> None:
        batches = [b for b in (raw.get("batches") or []) if isinstance(b, dict)]
        terrains = [t for t in (raw.get("terrainHistory") or []) if isinstance(t, dict)]

        def _has_seq(item: dict[str, Any]) -> bool:
            v = item.get("opSeq")
            return isinstance(v, int) and not isinstance(v, bool) and v > 0

        legacy: list[tuple[int, int, int, dict[str, Any]]] = []
        for idx, b in enumerate(batches):
            if not _has_seq(b):
                legacy.append((int(b.get("createdAt") or 0), 0, idx, b))
        for idx, t in enumerate(terrains):
            if not _has_seq(t):
                legacy.append((int(t.get("createdAt") or 0), 1, idx, t))

        if legacy:
            legacy.sort(key=lambda row: (row[0], row[1], row[2]))
            shift = len(legacy)
            for item in batches + terrains:
                if _has_seq(item):
                    item["opSeq"] = int(item["opSeq"]) + shift
            for seq_num, (_ts, _kind, _idx, item) in enumerate(legacy, start=1):
                item["opSeq"] = seq_num

        max_seq = int(raw.get("opSeqCounter") or 0)
        for item in batches + terrains:
            if _has_seq(item):
                max_seq = max(max_seq, int(item["opSeq"]))
        raw["opSeqCounter"] = max_seq

    def _load(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k, v in (("lockedObjects", {}), ("layers", ["default", "structures", "lighting", "foliage", "props"]), ("layerSettings", {}), ("groups", {}), ("roadCorridors", []), ("batches", []), ("terrainHistory", []), ("activeAtmosphere", None), ("redoStack", []), ("opSeqCounter", 0)):
                        raw.setdefault(k, v)
                    self._backfill_legacy_op_seq(raw)
                    return raw
            except Exception:
                pass
        return {"version": 1, "lockedObjects": {}, "layers": ["default", "structures", "lighting", "foliage", "props"], "layerSettings": {}, "groups": {}, "roadCorridors": [], "batches": [], "terrainHistory": [], "activeAtmosphere": None, "redoStack": [], "opSeqCounter": 0}

    def _next_op_seq(self) -> int:
        cur = int(self._state.get("opSeqCounter") or 0)
        for b in self._state.get("batches") or []:
            if isinstance(b, dict):
                cur = max(cur, int(b.get("opSeq") or 0))
        for t in self._state.get("terrainHistory") or []:
            if isinstance(t, dict):
                cur = max(cur, int(t.get("opSeq") or 0))
        cur += 1
        self._state["opSeqCounter"] = cur
        return cur

    def _save(self) -> None:
        self._state["batches"] = self._state["batches"][-self.max_batches:]
        _atomic_write_json(self.path, self._state)

    def snapshot_state(self, project_id: str = "") -> dict[str, Any]:
        self._state = self._load()
        pid = str(project_id or "").strip()
        batches_src = self._state["batches"]
        terrain_src = self._state.get("terrainHistory") or []
        if pid:
            batches_src = [
                b for b in batches_src
                if str(b.get("projectId") or (b.get("meta") or {}).get("projectId") or "") in ("", pid)
            ]
            terrain_src = [
                t for t in terrain_src
                if str(t.get("projectId") or "") in ("", pid)
            ]
        return {
            "layers": list(self._state["layers"]),
            "layerSettings": dict(self._state.get("layerSettings") or {}),
            "lockedObjects": dict(self._state["lockedObjects"]),
            "groups": dict(self._state["groups"]),
            "roadCorridors": list(self._state["roadCorridors"]),
            "batches": [
                {k: v for k, v in b.items() if k not in ("frozenItems", "frozenAssetDefs", "frozenInstances")}
                for b in reversed(batches_src[-20:])
            ],
            "terrainHistory": [
                {k: v for k, v in t.items() if k not in ("voxelSnapshot", "afterVoxelSnapshot")}
                for t in reversed(terrain_src[-20:])
            ],
            "activeAtmosphere": self._state.get("activeAtmosphere"),
            "redoCount": len(self._state.get("redoStack") or []),
            "presetCount": len(self.library.list_presets()),
            "assetCount": len(self.library.all_assets()),
            "subcategoryCount": len(MAP_SUBCATEGORY_CATALOG),
        }

    def register_locked_object(self, object_id: str, *, pos: list[float], radius: float = 8.0, name: str = "") -> dict[str, Any]:
        self._state = self._load()
        oid = str(object_id or "").strip()
        if not oid:
            return {"ok": False, "error": "objectId required"}
        self._state["lockedObjects"][oid] = {"objectId": oid, "name": name or oid, "pos": [float(pos[0]), float(pos[1]), float(pos[2])], "radius": float(max(1.0, radius)), "lockedAt": int(time.time())}
        self._save()
        return {"ok": True, "locked": self._state["lockedObjects"][oid]}

    def unlock_object(self, object_id: str) -> dict[str, Any]:
        self._state = self._load()
        removed = self._state["lockedObjects"].pop(str(object_id or "").strip(), None)
        self._save()
        return {"ok": True, "unlocked": bool(removed)}

    async def set_locks(self, bridge: Any, studio_id: str, object_specs: list[dict[str, Any]], locked: bool = True) -> dict[str, Any]:
        specs = {str(sp.get("objectId") or "").strip(): sp for sp in object_specs}
        if not specs or "" in specs or len(specs) != len(object_specs):
            return {"ok": False, "error": "请选择唯一且有效的对象。"}
        sid, err = await self._require_studio(bridge, studio_id) if bridge else (None, "Studio 未连接")
        if not sid:
            return {"ok": False, "error": err}
        oids = list(specs)
        result = await bridge.execute_luau(build_set_map_locks_luau(oids, locked), studio_id=sid, timeout=10.0)
        if (not isinstance(result, dict) or result.get("ok") is not True or result.get("locked") is not locked
                or sorted(result.get("updated") or []) != sorted(oids)):
            return {"ok": False, "status": "unverified", "error": "未确认全部对象的锁定状态。", "studioResult": result}
        for oid, sp in specs.items():
            if locked:
                self.register_locked_object(oid, pos=sp.get("pos") or [0, 0, 0], radius=float(sp.get("radius") or 8.0), name=str(sp.get("name") or oid))
            else:
                self.unlock_object(oid)
        return {"ok": True, "objectIds": oids, "locked": locked, "studioResult": result}

    def register_road_corridor(self, corridor_id: str, points: list[list[float]], width: float = 8.0) -> dict[str, Any]:
        self._state = self._load()
        cid = str(corridor_id or f"road_{uuid.uuid4().hex[:6]}")
        entry = {"id": cid, "points": [[float(p[0]), float(p[-1])] for p in points], "width": float(max(2.0, width))}
        self._state["roadCorridors"] = [c for c in self._state["roadCorridors"] if c.get("id") != cid]
        self._state["roadCorridors"].append(entry)
        self._save()
        return {"ok": True, "corridor": entry}

    def create_group(self, name: str, object_ids: list[str]) -> dict[str, Any]:
        self._state = self._load()
        gid = f"grp_{uuid.uuid4().hex[:8]}"
        grp = {"groupId": gid, "name": name.strip() or gid, "objectIds": list(dict.fromkeys(object_ids))}
        self._state["groups"][gid] = grp
        self._save()
        return {"ok": True, "group": grp}

    def estimate_scatter(self, *, region: list[float], asset_ids: list[str], density: float = 0.012, min_spacing: float = 6.0, seed: int = 42, max_items: int = 60, layer: str = "foliage", extra_keepouts: list[dict[str, Any]] | None = None,
                         generated_asset: dict[str, Any] | None = None) -> dict[str, Any]:
        self._state = self._load()
        if not 1 <= max_items <= 500 or not math.isfinite(density) or density <= 0 or not math.isfinite(min_spacing) or min_spacing < 0:
            return {"ok": False, "error": "请使用有效的密度、间距及 1 到 500 的数量。"}
        if len(region) != 4 or not all(isinstance(n, (float, int)) and math.isfinite(n) for n in region):
            return {"ok": False, "error": "region must be [x1, z1, x2, z2]"}
        x1, z1, x2, z2 = min(region[0], region[2]), min(region[1], region[3]), max(region[0], region[2]), max(region[1], region[3])
        area = max(0.0, (x2 - x1) * (z2 - z1))
        if not math.isfinite(area * max(0.0005, density)) or area == 0:
            return {"ok": False, "error": "布置范围无效，请调整区域或密度。"}
        if generated_asset is not None:
            if asset_ids != [generated_asset.get("assetId")] or not generated_asset.get("parts"):
                return {"ok": False, "error": "生成的素材与本次布局不匹配。"}
            assets = [generated_asset]
        else:
            assets = [a for aid in asset_ids if (a := self.library.get_asset(aid)) is not None]
        if not assets or len(assets) != len(asset_ids):
            return {"ok": False, "error": "部分资产不存在，请重新选择。"}
        target_n = min(max_items, max(1, int(round(area * max(0.0005, float(density))))))
        rng = random.Random(int(seed))
        keepouts = list(self._state["lockedObjects"].values()) + list(extra_keepouts or [])
        corridors = list(self._state["roadCorridors"])
        reg_tag = hashlib.sha1(f"{x1:.2f},{z1:.2f},{x2:.2f},{z2:.2f}|{','.join(sorted(asset_ids))}|{layer}".encode("utf-8")).hexdigest()[:6]
        placed, skipped_locked, skipped_road, skipped_spacing = [], 0, 0, 0
        skipped_items: list[dict[str, Any]] = []
        for _ in range(target_n * 24):
            if len(placed) >= target_n:
                break
            px, pz = round(rng.uniform(x1, x2), 2), round(rng.uniform(z1, z2), 2)
            asset = assets[rng.randrange(len(assets))]
            fp = asset.get("footprint") or [4.0, 4.0, 4.0]
            arad = max(float(fp[0]), float(fp[2])) * 0.5
            lock_blocker = next(
                (ko for ko in keepouts if math.hypot(px - float((ko.get("pos") or [0, 0, 0])[0]), pz - float((ko.get("pos") or [0, 0, 0])[2])) < (float(ko.get("radius") or 6.0) + arad)),
                None,
            )
            if lock_blocker is not None:
                skipped_locked += 1
                if len(skipped_items) < 32:
                    skipped_items.append({"reason": "locked_keepout", "pos": [px, 0.0, pz], "blockerId": str(lock_blocker.get("objectId") or lock_blocker.get("name") or "keepout")})
                continue
            road_blocker = next(
                (cor for cor in corridors if _dist_to_corridor_2d(px, pz, cor) < (float(cor.get("width") or 8.0) * 0.5 + arad)),
                None,
            )
            if road_blocker is not None:
                skipped_road += 1
                if len(skipped_items) < 32:
                    skipped_items.append({"reason": "road_corridor", "pos": [px, 0.0, pz], "blockerId": str(road_blocker.get("id") or "road")})
                continue
            if any(math.hypot(px - it["pos"][0], pz - it["pos"][2]) < float(min_spacing) for it in placed):
                skipped_spacing += 1
                if len(skipped_items) < 32:
                    skipped_items.append({"reason": "min_spacing", "pos": [px, 0.0, pz], "blockerId": ""})
                continue
            idx = len(placed) + 1
            item_entry = {
                "objectId": f"gc_map_{seed}_{reg_tag}_{idx:03d}", "assetId": asset["assetId"],
                "assetVersionId": str(asset.get("assetVersionId") or asset.get("versionId") or f"av_{asset['assetId']}_v1"),
                "name": f"{asset['name']}_{idx:02d}",
                "pos": [px, 0.0, pz], "rotY": round(rng.uniform(0.0, 360.0), 1), "scale": round(rng.uniform(0.88, 1.16), 3),
                "layer": layer, "locked": False, "snapToGround": True, "footprint": list(fp),
                "triangles": int((asset.get("activeLod") or {}).get("actualPreviewTris") or asset.get("triangles") or 120), "color": asset.get("color", "#274c37"),
                "material": asset.get("material", "Grass"), "hasLight": bool(asset.get("hasLight", False)),
                "lightColor": asset.get("lightColor"), "lightBrightness": asset.get("lightBrightness"), "lightRange": asset.get("lightRange"),
            }
            if asset.get("draftId"):
                item_entry["draftId"] = asset["draftId"]
            if asset.get("parts"):
                item_entry["parts"] = asset["parts"]
            if asset.get("proceduralType"):
                item_entry["proceduralType"] = asset["proceduralType"]
            if asset.get("vfxSockets"):
                item_entry["vfxSockets"] = asset["vfxSockets"]
            placed.append(item_entry)
        total_tris = sum(int(it["triangles"]) for it in placed)
        tier = "low" if total_tris <= 8000 else ("medium" if total_tris <= 25000 else "high")
        road_digest = _road_corridors_digest(corridors)
        locked_digest = _locked_objects_digest(self._state["lockedObjects"])
        asset_versions = {
            str(a["assetId"]): str(a.get("assetVersionId") or a.get("versionId") or f"av_{a['assetId']}_v1")
            for a in assets
        }
        norm_params = _normalize_scatter_params({
            "region": [x1, z1, x2, z2],
            "asset_ids": asset_ids,
            "density": density,
            "min_spacing": min_spacing,
            "seed": seed,
            "max_items": max_items,
            "layer": layer,
            "extra_keepouts": extra_keepouts,
        })
        preview_digest = _compute_preview_digest(
            params=norm_params,
            asset_versions=asset_versions,
            road_digest=road_digest,
            locked_digest=locked_digest,
            placements=placed,
        )
        affected_bounds = None
        if placed:
            affected_bounds = [
                round(min(it["pos"][0] for it in placed), 2),
                round(min(it["pos"][2] for it in placed), 2),
                round(max(it["pos"][0] for it in placed), 2),
                round(max(it["pos"][2] for it in placed), 2),
            ]
        return {
            "ok": True,
            "seed": int(seed),
            "region": [x1, z1, x2, z2],
            "estimatedCount": len(placed),
            "estimatedTriangles": total_tris,
            "performanceTier": tier,
            "skippedByLocked": skipped_locked,
            "skippedByRoad": skipped_road,
            "skippedBySpacing": skipped_spacing,
            "skippedItems": skipped_items,
            "lockedKeepoutIds": sorted(str(k) for k in self._state["lockedObjects"]),
            "roadCorridorIds": sorted(str(c.get("id") or "") for c in corridors),
            "assetVersions": asset_versions,
            "roadCorridorsDigest": road_digest,
            "lockedObjectsDigest": locked_digest,
            "previewDigest": preview_digest,
            "previewSummary": {
                "added": len(placed),
                "adjusted": 0,
                "skipped": skipped_locked + skipped_road + skipped_spacing,
                "skippedByLocked": skipped_locked,
                "skippedByRoad": skipped_road,
                "skippedBySpacing": skipped_spacing,
                "lockedObjectCount": len(self._state["lockedObjects"]),
                "roadCorridorCount": len(corridors),
                "affectedBounds": affected_bounds,
                "regionBounds": [x1, z1, x2, z2],
                "neighborWrites": 0,
            },
            "placements": placed,
        }

    async def _require_studio(self, bridge: Any, expected_studio_id: str = "") -> tuple[str | None, str]:
        studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.06)
        sid = editable_studio_id(studios)
        if not sid:
            return None, "请仅打开一个可编辑的 Studio 工程，结束运行后再试。"
        if expected_studio_id and sid != expected_studio_id:
            return None, f"Connected studio {sid} differs from batch studio {expected_studio_id}"
        return sid, ""

    async def _execute_batch(self, bridge: Any, *, studio_id: str, placements: list[dict[str, Any]], kind: str, label: str, meta: dict[str, Any] | None = None, context_ok=None, before_write=None) -> dict[str, Any]:
        if not placements:
            return {"ok": False, "error": "No valid placements to apply"}
        sid, err = await self._require_studio(bridge, studio_id)
        if not sid:
            return {"ok": False, "error": err}
        if context_ok and not context_ok():
            return {"ok": False, "error": "项目或会话已切换。"}
        if before_write and not before_write():
            return {"ok": False, "status": "cancelled", "error": "已停止，未种植。"}
        res = await bridge.execute_luau(build_place_map_batch_luau(placements), studio_id=sid, timeout=16.0)
        if not isinstance(res, dict) or res.get("ok") is not True:
            if not isinstance(res, dict) or not res.get("error"):
                return {"ok": False, "status": "unverified", "error": "未收到实机写入回执，请核对现场，暂勿重复提交。"}
            return {"ok": False, "error": str(res["error"])}
        planned = {str(p["objectId"]): p for p in placements}
        oids = list(planned)
        if kind == "forest":
            placed = res.get("placed")
            if not isinstance(placed, list) or (not placed and res.get("blocked") != len(planned)):
                return {"ok": False, "status": "unverified", "error": "种植回执缺失，请核对实机，暂勿重复提交。"}
            if not placed:
                return {"ok": False, "status": "blocked", "error": "中心区域未找到合适地面，未种植。"}
            oids = [p.get("objectId") for p in placed if isinstance(p, dict)]
            if (len(set(oids)) != len(placed) or not set(oids) <= planned.keys()
                    or len(oids) + res.get("blocked", 0) != len(planned)):
                return {"ok": False, "status": "unverified", "error": "种植回执不一致，请检查实机。"}
        rb = await bridge.execute_luau(build_read_map_objects_luau(oids), studio_id=sid, timeout=12.0)
        objs_map = rb.get("objects") if isinstance(rb, dict) and rb.get("ok") else None
        if objs_map == []:  # HttpService encodes an empty Lua table as an array.
            objs_map = {}
        if not isinstance(objs_map, dict):
            return {"ok": False, "status": "unverified", "error": "实机回读未完成，可能已经写入，请先核对现场。"}
        missing = []
        for oid in oids:
            live, item = objs_map.get(oid), planned[oid]
            if not isinstance(live, dict) or live.get("objectId") != oid or live.get("assetId") != item["assetId"]:
                missing.append(oid)
            elif kind == "forest" and (not live.get("tree") or (bool(item["requiresGlow"]) != bool(live.get("glowing")))
                    or not live.get("fingerprint") or live.get("layer") != "foliage"
                    or len(live.get("pos") or []) != 3
                    or any(abs(live["pos"][i] - item["pos"][i]) > 0.1 for i in (0, 2))):
                missing.append(oid)
        if missing:
            missing_set = set(missing)
            item_results = [
                {
                    "objectId": oid,
                    "assetId": planned[oid].get("assetId"),
                    "assetVersionId": planned[oid].get("assetVersionId"),
                    "status": "missing" if oid in missing_set else "verified",
                }
                for oid in oids
            ]
            return {"ok": False, "status": "unverified", "error": f"有 {len(missing)} 个物件未通过回读，请检查实机，暂勿重复提交。", "missingObjectIds": missing, "itemResults": item_results}
        committed_map: dict[str, dict[str, Any]] = {}
        item_results: list[dict[str, Any]] = []
        for oid in oids:
            obj_copy = dict(objs_map[oid])
            pl_av = planned[oid].get("assetVersionId")
            if pl_av and not obj_copy.get("assetVersionId"):
                obj_copy["assetVersionId"] = str(pl_av)
            committed_map[oid] = obj_copy
            item_results.append({
                "objectId": oid,
                "assetId": planned[oid].get("assetId"),
                "assetVersionId": obj_copy.get("assetVersionId") or pl_av,
                "status": "verified",
            })
        for oid in planned:
            if oid not in committed_map:
                item_results.append({
                    "objectId": oid,
                    "assetId": planned[oid].get("assetId"),
                    "assetVersionId": planned[oid].get("assetVersionId"),
                    "status": "blocked",
                })
        batch = {
            "batchId": f"maptx_{uuid.uuid4().hex[:10]}",
            "studioId": sid,
            "projectId": str((meta or {}).get("projectId") or "").strip(),
            "kind": kind,
            "label": label,
            "status": "committed",
            "objectIds": oids,
            "committedObjects": committed_map,
            "frozenAssetDefs": _compact_placements(placements)[0],
            "frozenInstances": _compact_placements(placements)[1],
            "meta": dict(meta or {}),
            "createdAt": int(time.time()),
        }
        self._state = self._load()
        batch["opSeq"] = self._next_op_seq()
        self._state["batches"].append(batch)
        self._save()
        return {"ok": True, "batchId": batch["batchId"], "count": len(oids), "blocked": len(planned) - len(oids), "objects": [committed_map[oid] for oid in oids], "itemResults": item_results, "batch": batch}

    async def place_asset(self, bridge: Any, *, studio_id: str = "", project_id: str = "", asset_id: str, pos: list[float], rot_y: float = 0.0, scale: float = 1.0, layer: str = "default", locked: bool = False, snap_to_ground: bool = True, name: str = "") -> dict[str, Any]:
        asset = self.library.get_asset(asset_id)
        if not asset:
            return {"ok": False, "error": f"Asset not found in library: {asset_id}"}
        oid = f"gc_map_{uuid.uuid4().hex[:10]}"
        item = {
            "objectId": oid,
            "assetId": asset["assetId"],
            "assetVersionId": str(asset.get("assetVersionId") or asset.get("versionId") or f"av_{asset['assetId']}_v1"),
            "name": name or asset["name"],
            "pos": [float(pos[0]), float(pos[1]), float(pos[2])], "rotY": float(rot_y), "scale": float(scale),
            "layer": layer, "locked": bool(locked), "snapToGround": bool(snap_to_ground),
            "footprint": list(asset.get("footprint") or [4, 4, 4]), "color": asset.get("color", "#cccccc"),
            "material": asset.get("material", "SmoothPlastic"), "hasLight": bool(asset.get("hasLight", False)),
            "lightColor": asset.get("lightColor"), "lightBrightness": asset.get("lightBrightness"), "lightRange": asset.get("lightRange"),
        }
        if asset.get("draftId"):
            item["draftId"] = asset["draftId"]
        if asset.get("parts"):
            item["parts"] = asset["parts"]
        if asset.get("proceduralType"):
            item["proceduralType"] = asset["proceduralType"]
        if asset.get("vfxSockets"):
            item["vfxSockets"] = asset["vfxSockets"]
        out = await self._execute_batch(
            bridge,
            studio_id=studio_id,
            placements=[item],
            kind="place_asset",
            label=f"放置 {item['name']}",
            meta={"projectId": str(project_id or "").strip()},
        )
        if out.get("ok"):
            from .creation_flow import build_operation_envelope
            out["envelope"] = build_operation_envelope(
                project_id=str((out.get("batch") or {}).get("meta", {}).get("projectId") or ""),
                engine_session_id=str((out.get("batch") or {}).get("studioId") or studio_id),
                target_ids=[oid],
                base_revision=str(item.get("assetVersionId") or ""),
                operation_id=str(out.get("batchId") or ""),
            )
            if locked:
                fp = item["footprint"]
                self.register_locked_object(oid, pos=out["objects"][0]["pos"], radius=max(float(fp[0]), float(fp[2])) * 0.5 * float(scale), name=item["name"])
        return out

    async def _probe_forest_sites(self, bridge, studio_id, candidates, count, spacing):
        # Read all alternatives before writing. Never retry a batch after a lost acknowledgement.
        probe = build_spatial_probe_luau([p["pos"] for p in candidates], ray_top_y=80, ray_depth=300)
        raw = await bridge.execute_luau(probe, studio_id=studio_id, timeout=12)
        samples = raw.get("samples") if isinstance(raw, dict) and raw.get("ok") else None
        if not isinstance(samples, list) or len(samples) != len(candidates):
            raise ValueError("地面探测未完成，未种植。")
        sites = []
        for p, hit in zip(candidates, samples):
            surface = str(hit.get("hitName") or "").lower()
            # The spatial probe calls any managed instance "occluded", including
            # PlayableGround itself. Recheck real slope, material and locks on placement.
            ground = surface == "baseplate" or "ground" in surface
            if (hit.get("hit") and not hit.get("overheadBlocked")
                    and (not hit.get("occluded") or ground)
                    and all(math.dist(p["pos"], prior["pos"]) >= spacing for prior in sites)
                    and hit.get("slopeDeg", 90) <= 43 and hit.get("material") != "Water"
                    and (hit.get("isTerrain") or hit.get("material") in ("Ground", "Grass")
                         or ground)):
                sites.append(p)
        return sites[:count]

    async def plant_forest(self, bridge, *, studio_id, option, proposal_id, project_id, generated_asset, denser=False, context_ok, before_write=None,
                           region=None, extra_keepouts=None):
        from .forest import REGION
        region = list(REGION if region is None else region)
        async with self._undo_lock:
            state = self._load()
            prior = [b for b in state["batches"] if b["studioId"] == studio_id and b["status"] != "undone"]
            if any(b["meta"].get("proposalId") == proposal_id for b in prior):
                return {"ok": False, "error": "这批树木已经种植过。"}
            avoid = [dict(pos=obj["pos"], radius=3.5) for batch in prior
                     for obj in batch["committedObjects"].values() if obj.get("pos")]
            seed = int(uuid.uuid4().hex[:7], 16)
            count = 10 if denser else option["treeCount"]
            probe_sites = extra_keepouts is not None
            spacing = 6 if denser else option["spacing"]
            plan = self.estimate_scatter(
                region=region, asset_ids=[generated_asset["assetId"]], generated_asset=generated_asset, seed=seed, extra_keepouts=avoid + list(extra_keepouts or []),
                max_items=min(240, max(64, count * 8)) if probe_sites else count,
                density=0.04 if probe_sites else 0.012, min_spacing=min(3, spacing) if probe_sites else spacing)
            if probe_sites and plan.get("placements"):
                plan["placements"] = await self._probe_forest_sites(bridge, studio_id, plan["placements"], count, spacing)
            if not plan.get("placements"):
                return {"ok": False, "error": plan.get("error") or "没有可用种植空间，请检查锁定区和道路。"}
            for item in plan["placements"]:
                item.update(treeStyle=option["key"], requiresGlow=option["glowing"])
            if not context_ok():
                return {"ok": False, "error": "项目或会话已切换。"}
            return await self._execute_batch(bridge, studio_id=studio_id, placements=plan["placements"],
                kind="forest", label=option["title"], meta=dict(proposalId=proposal_id, projectId=project_id,
                seed=seed, region=region, choice=option["key"]), context_ok=context_ok, before_write=before_write)

    async def scatter_region(self, bridge: Any, *, studio_id: str = "", project_id: str = "", region: list[float], asset_ids: list[str], density: float = 0.012, min_spacing: float = 6.0, seed: int = 42, max_items: int = 60, layer: str = "foliage", extra_keepouts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        plan = self.estimate_scatter(region=region, asset_ids=asset_ids, density=density, min_spacing=min_spacing, seed=seed, max_items=max_items, layer=layer, extra_keepouts=extra_keepouts)
        if not plan.get("ok"):
            return plan
        if not plan["placements"]:
            return {"ok": False, "error": "No valid placement spots inside region (blocked by locks/roads/spacing)", "estimate": plan}
        out = await self._execute_batch(bridge, studio_id=studio_id, placements=plan["placements"], kind="scatter", label=f"框选布景 seed={seed} ({len(plan['placements'])}件)", meta={"projectId": project_id, "seed": seed, "region": plan["region"], "estimatedTriangles": plan["estimatedTriangles"], "performanceTier": plan["performanceTier"]})
        if out.get("ok"):
            out["estimate"] = {k: v for k, v in plan.items() if k != "placements"}
        return out

    async def place_preset(self, bridge: Any, *, studio_id: str = "", preset_id: str, anchor_pos: list[float], rot_y: float = 0.0, snap_to_ground: bool = True) -> dict[str, Any]:
        preset = self.library.get_preset(preset_id)
        if not preset:
            return {"ok": False, "error": f"Preset not found: {preset_id}"}
        rad = math.radians(float(rot_y))
        ca, sa = math.cos(rad), math.sin(rad)
        ax, ay, az = float(anchor_pos[0]), float(anchor_pos[1]), float(anchor_pos[2])
        placements = []
        for idx, it in enumerate(preset.get("items") or [], start=1):
            asset = self.library.get_asset(it["assetId"])
            if not asset:
                continue
            ox, oy, oz = [float(v) for v in it["offset"]]
            pre_item = {
                "objectId": f"gc_pre_{uuid.uuid4().hex[:8]}_{idx}",
                "assetId": asset["assetId"],
                "assetVersionId": str(asset.get("assetVersionId") or asset.get("versionId") or f"av_{asset['assetId']}_v1"),
                "name": it.get("name") or asset["name"],
                "pos": [round(ax + ox * ca - oz * sa, 2), round(ay + oy, 2), round(az + ox * sa + oz * ca, 2)],
                "rotY": round((float(it.get("rotY") or 0.0) + float(rot_y)) % 360.0, 2), "scale": float(it.get("scale") or 1.0),
                "layer": str(it.get("layer") or "default"), "locked": False, "snapToGround": bool(snap_to_ground),
                "footprint": list(asset.get("footprint") or [4, 4, 4]), "color": asset.get("color", "#cccccc"),
                "material": asset.get("material", "SmoothPlastic"), "hasLight": bool(asset.get("hasLight", False)),
                "lightColor": asset.get("lightColor"), "lightBrightness": asset.get("lightBrightness"), "lightRange": asset.get("lightRange"),
            }
            if asset.get("draftId"):
                pre_item["draftId"] = asset["draftId"]
            if asset.get("parts"):
                pre_item["parts"] = asset["parts"]
            if asset.get("proceduralType"):
                pre_item["proceduralType"] = asset["proceduralType"]
            if asset.get("vfxSockets"):
                pre_item["vfxSockets"] = asset["vfxSockets"]
            placements.append(pre_item)
        return await self._execute_batch(bridge, studio_id=studio_id, placements=placements, kind="preset", label=f"放置组合「{preset['name']}」", meta={"presetId": preset_id, "anchorPos": anchor_pos})

    def _find_batch(self, batch_id: str | None = None) -> dict[str, Any] | None:
        if batch_id:
            for b in reversed(self._state["batches"]):
                if b.get("batchId") == batch_id:
                    return b
            return None
        for b in reversed(self._state["batches"]):
            if b.get("status") == "committed":
                return b
        return None

    async def undo_last_batch(self, bridge: Any, batch_id: str | None = None, *, skip_conflicts: bool = False, force: bool = False) -> dict[str, Any]:
        async with self._undo_lock:
            self._state = self._load()
            result = await self._undo_batch(bridge, batch_id, skip_conflicts, force)
        if self.on_undo and result.get("ok") and result.get("status") in ("undone", "partially_undone"):
            await self.on_undo(result)
        return result

    async def _undo_batch(self, bridge, batch_id, skip_conflicts, force):
        batch = self._find_batch(batch_id)
        if not batch:
            return {"ok": False, "status": "none", "error": "没有可撤回的地图布置记录。"}
        if batch.get("status") == "undone":
            return {"ok": True, "status": "already_undone", "batchId": batch["batchId"]}
        sid, err = await self._require_studio(bridge, str(batch.get("studioId") or ""))
        if not sid:
            return {"ok": False, "status": "wrong_studio", "batchId": batch["batchId"], "error": err}
        oids = list(batch.get("objectIds") or [])
        rb = await bridge.execute_luau(build_read_map_objects_luau(oids), studio_id=sid, timeout=12.0)
        live_map = rb.get("objects") if isinstance(rb, dict) and rb.get("ok") is True else None
        if live_map == []:  # HttpService encodes an empty Lua table as an array.
            live_map = {}
        if not isinstance(live_map, dict):
            return {"ok": False, "status": "unverified", "error": "未能读取地图，未执行撤销。"}
        committed_map = batch.get("committedObjects") or {}
        conflicts, removable = [], []
        for oid in oids:
            live = live_map.get(oid)
            if not live:
                continue
            if live.get("locked") or oid in self._state["lockedObjects"]:
                conflicts.append({"objectId": oid, "reason": "locked", "name": live.get("name")})
                continue
            orig = committed_map.get(oid) or {}
            changed = [
                k for k in set(orig) | set(live)
                if k != "locked"
                and not (k == "assetVersionId" and k not in live)
                and orig.get(k) != live.get(k)
            ]
            if not orig or live.get("objectId") != oid or (changed and not force):
                conflicts.append({"objectId": oid, "reason": "manual_edit", "fields": sorted(changed)})
                continue
            removable.append(oid)
        if conflicts and not skip_conflicts and not force:
            return {"ok": False, "status": "conflict", "batchId": batch["batchId"], "conflicts": conflicts, "error": f"检测到 {len(conflicts)} 个物件已被手动调整或锁定，已停止自动撤回以免覆盖你的改动。"}
        if removable:
            del_res = await bridge.execute_luau(build_delete_map_objects_luau(removable, {oid: live_map[oid] for oid in removable}), studio_id=sid, timeout=12.0)
            if not isinstance(del_res, dict) or del_res.get("ok") is not True:
                return {"ok": False, "status": "delete_failed", "batchId": batch["batchId"], "error": "实机删除失败"}
            removed = del_res.get("removed")
            if not isinstance(removed, list) or sorted(removed) != sorted(removable):
                return {"ok": False, "status": "unverified", "error": "实际删除清单与请求不符，请核对现场。"}
            after = await bridge.execute_luau(build_read_map_objects_luau(removable), studio_id=sid, timeout=12.0)
            remaining = after.get("objects") if isinstance(after, dict) and after.get("ok") is True else None
            if remaining == []:
                remaining = {}
            if not isinstance(remaining, dict) or any(oid in remaining for oid in removable):
                return {"ok": False, "status": "unverified", "error": "无法确认对象已移除。"}
        self._state = self._load()
        batch = self._find_batch(batch["batchId"])
        if not batch:
            return {"ok": False, "status": "unverified", "error": "地图记录已变动。"}
        batch["status"] = "partially_undone" if conflicts else "undone"
        batch["removedIds"] = list(removable)
        batch["preservedConflicts"] = list(conflicts)
        batch["undoneAt"] = int(time.time())
        stack = self._state.setdefault("redoStack", [])
        if not stack or stack[-1] != batch["batchId"]:
            stack.append(batch["batchId"])
        self._save()
        self._sync_creation_flow_lifecycle(removed_ids=list(removable), batch_id=batch["batchId"])
        return {"ok": True, "undoDomain": "objects", "status": batch["status"], "batchId": batch["batchId"], "removedIds": removable, "preservedConflicts": conflicts, "neighborWrites": 0}


# ---------------------------------------------------------------------------
# v0.10.3 Final Workbench: Map Editor Full Subcategories, Terrain, Validation,
# Atmosphere Presets, Layer Control & Multi-Batch Undo/Redo
# ---------------------------------------------------------------------------

MAP_SUBCATEGORY_CATALOG: list[dict[str, Any]] = [
    {"id": "blockout_metrics_scale", "group": "level_design", "label": "白盒尺标与人类尺度", "defaultClearance": 4.5, "defaultLayer": "blockout", "recommendedTools": ["place", "validate_spatial"]},
    {"id": "spatial_flow_guiding_pacing", "group": "level_design", "label": "动线引导与地标节奏", "defaultClearance": 6.0, "defaultLayer": "landmarks", "recommendedTools": ["road", "place", "validate_spatial"]},
    {"id": "terrain_biomes_environment_storytelling", "group": "level_design", "label": "地形地貌与生态群落", "defaultClearance": 4.0, "defaultLayer": "biomes", "recommendedTools": ["terrain_sculpt", "scatter_apply"]},
    {"id": "open_world_hubs_towns", "group": "level_design", "label": "开放世界与主城枢纽", "defaultClearance": 8.0, "defaultLayer": "hub_town", "recommendedTools": ["terrain_sculpt", "road", "place_preset"]},
    {"id": "combat_arenas_stealth_encounters", "group": "level_design", "label": "战斗竞技场与潜行掩体", "defaultClearance": 5.0, "defaultLayer": "combat", "recommendedTools": ["place", "validate_spatial"]},
    {"id": "dungeons_interiors_verticality", "group": "level_design", "label": "地牢室内与垂直分层", "defaultClearance": 4.0, "defaultLayer": "dungeon", "recommendedTools": ["place", "atmosphere"]},
    {"id": "platforming_obby_puzzles", "group": "level_design", "label": "平台跳跃与机关解谜", "defaultClearance": 4.0, "defaultLayer": "platforming", "recommendedTools": ["place", "validate_spatial"]},
    {"id": "pvp_multiplayer_wave_arenas", "group": "level_design", "label": "多人 PvP 与波次防线", "defaultClearance": 6.0, "defaultLayer": "pvp_arena", "recommendedTools": ["road", "place_preset", "validate_spatial"]},
    {"id": "level_optimization_streaming_collision", "group": "level_design", "label": "关卡性能、流式加载与碰撞", "defaultClearance": 4.0, "defaultLayer": "default", "recommendedTools": ["validate_spatial", "manage_layer"]},
    {"id": "outdoor_daylight_sky_atmosphere", "group": "lighting_atmosphere", "label": "户外自然光与昼夜循环", "atmospherePreset": "outdoor_daylight", "recommendedTools": ["atmosphere"]},
    {"id": "interior_architectural_lighting", "group": "lighting_atmosphere", "label": "室内空间与建筑布光", "atmospherePreset": "dungeon_torch", "recommendedTools": ["atmosphere", "place"]},
    {"id": "color_grading_post_processing_tonemapping", "group": "lighting_atmosphere", "label": "色彩调色与后处理", "atmospherePreset": "golden_hour", "recommendedTools": ["atmosphere"]},
    {"id": "weather_fog_volumetrics_mood", "group": "lighting_atmosphere", "label": "天气雾效与体积光氛围", "atmospherePreset": "rainy_night", "recommendedTools": ["atmosphere"]},
    {"id": "stylized_anime_lighting_cel_rim", "group": "lighting_atmosphere", "label": "二次元/卡通风格化光照", "atmospherePreset": "anime_cel", "recommendedTools": ["atmosphere"]},
    {"id": "lighting_performance_shadows_optimization", "group": "lighting_atmosphere", "label": "光影性能预算与多端降级", "atmospherePreset": "mobile_balanced", "recommendedTools": ["atmosphere", "validate_spatial"]},
]

ATMOSPHERE_PRESETS: dict[str, dict[str, Any]] = {
    "outdoor_daylight": {
        "id": "outdoor_daylight", "label": "晴朗白昼自然光", "clockTime": 14.2, "brightness": 2.4,
        "ambient": [110, 125, 145], "outdoorAmbient": [135, 150, 170], "fogDensity": 0.22,
        "fogColor": [196, 218, 240], "exposureCompensation": 0.0, "globalShadows": True,
    },
    "golden_hour": {
        "id": "golden_hour", "label": "黄金黄昏电影调色", "clockTime": 17.6, "brightness": 2.1,
        "ambient": [125, 92, 74], "outdoorAmbient": [170, 118, 86], "fogDensity": 0.32,
        "fogColor": [242, 176, 126], "exposureCompensation": 0.1, "globalShadows": True,
    },
    "rainy_night": {
        "id": "rainy_night", "label": "雨夜冷调氛围", "clockTime": 22.5, "brightness": 0.9,
        "ambient": [34, 44, 62], "outdoorAmbient": [46, 58, 84], "fogDensity": 0.48,
        "fogColor": [52, 66, 88], "exposureCompensation": -0.15, "globalShadows": True,
    },
    "dungeon_torch": {
        "id": "dungeon_torch", "label": "地牢室内暖火把布光", "clockTime": 0.5, "brightness": 0.5,
        "ambient": [42, 32, 28], "outdoorAmbient": [28, 24, 30], "fogDensity": 0.55,
        "fogColor": [36, 28, 26], "exposureCompensation": 0.05, "globalShadows": True,
    },
    "anime_cel": {
        "id": "anime_cel", "label": "二次元清新明亮光照", "clockTime": 10.5, "brightness": 2.8,
        "ambient": [155, 168, 188], "outdoorAmbient": [175, 190, 210], "fogDensity": 0.16,
        "fogColor": [210, 232, 255], "exposureCompensation": 0.15, "globalShadows": True,
    },
    "horror_fog": {
        "id": "horror_fog", "label": "阴森恐怖厚雾氛围", "clockTime": 2.0, "brightness": 0.35,
        "ambient": [20, 26, 28], "outdoorAmbient": [24, 32, 36], "fogDensity": 0.72,
        "fogColor": [28, 36, 38], "exposureCompensation": -0.25, "globalShadows": True,
    },
    "mobile_balanced": {
        "id": "mobile_balanced", "label": "移动端性能优先光照", "clockTime": 13.0, "brightness": 2.0,
        "ambient": [130, 138, 148], "outdoorAmbient": [140, 148, 158], "fogDensity": 0.25,
        "fogColor": [190, 205, 220], "exposureCompensation": 0.0, "globalShadows": False,
    },
}

VALID_TERRAIN_OPS = frozenset({"raise", "lower", "flatten", "smooth", "paint_biome", "carve_path"})
NON_REVERSIBLE_TERRAIN_OPS = frozenset({"flatten", "carve_path", "smooth"})
VALID_TERRAIN_MATERIALS = frozenset(
    {"Grass", "Rock", "Sand", "Snow", "Mud", "Ground", "Water", "Basalt", "Cobblestone", "Slate", "Asphalt", "Ice", "Air"}
)


TERRAIN_SNAPSHOT_MAX_VOXELS = 16384


def _terrain_op_region(op_spec: dict[str, Any]) -> tuple[list[int], list[int], int]:
    """Compute 4-stud grid-aligned Region3 min/max bounds and voxel count for a terrain op."""
    op = str(op_spec.get("op") or "raise")
    c = op_spec.get("center") or [0.0, 0.0, 0.0]
    cx, cy, cz = float(c[0]), float(c[1]), float(c[2])
    radius = max(2.0, min(200.0, float(op_spec.get("radius") or 16.0)))
    height = abs(float(op_spec.get("height") or 8.0))
    if op == "carve_path":
        pts = op_spec.get("points") or [[cx - radius, cz], [cx + radius, cz]]
        width = max(4.0, float(op_spec.get("width") or 10.0))
        xs = [float(pt[0]) for pt in pts]
        zs = [float(pt[-1]) for pt in pts]
        pad = width + 4.0
        min_v = [min(xs) - pad, cy - 8.0, min(zs) - pad]
        max_v = [max(xs) + pad, cy + 12.0, max(zs) + pad]
    elif op == "paint_biome":
        min_v = [cx - radius - 4.0, cy - 16.0, cz - radius - 4.0]
        max_v = [cx + radius + 4.0, cy + 16.0, cz + radius + 4.0]
    elif op == "flatten":
        min_v = [cx - radius - 4.0, cy - 8.0, cz - radius - 4.0]
        max_v = [cx + radius + 4.0, cy + max(4.0, height) + 8.0, cz + radius + 4.0]
    elif op == "smooth":
        h = max(4.0, height)
        min_v = [cx - radius - 4.0, cy - h - 4.0, cz - radius - 4.0]
        max_v = [cx + radius + 4.0, cy + h + 4.0, cz + radius + 4.0]
    else:
        top_y = cy + height * 0.3 + radius + 4.0
        min_v = [cx - radius - 4.0, cy - radius - 4.0, cz - radius - 4.0]
        max_v = [cx + radius + 4.0, top_y, cz + radius + 4.0]
    rmin = [int(math.floor(v / 4.0) * 4) for v in min_v]
    rmax = [int(math.ceil(v / 4.0) * 4) for v in max_v]
    for idx in range(3):
        if rmax[idx] <= rmin[idx]:
            rmax[idx] = rmin[idx] + 4
    voxels = ((rmax[0] - rmin[0]) // 4) * ((rmax[1] - rmin[1]) // 4) * ((rmax[2] - rmin[2]) // 4)
    return rmin, rmax, int(voxels)


def build_read_terrain_voxels_luau(region_min: list[int], region_max: list[int]) -> str:
    """Capture RLE-compressed Terrain:ReadVoxels snapshot for lossless undo."""
    x1, y1, z1 = [int(v) for v in region_min]
    x2, y2, z2 = [int(v) for v in region_max]
    return (
        'local HttpService = game:GetService("HttpService")\n'
        "local Terrain = workspace.Terrain\n"
        f"local r = Region3.new(Vector3.new({x1}, {y1}, {z1}), Vector3.new({x2}, {y2}, {z2})):ExpandToGrid(4)\n"
        "local ok, mats, occs = pcall(function() return Terrain:ReadVoxels(r, 4) end)\n"
        'if not ok then return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = false, error = "read_voxels_failed"}) .. "@@END_GAS_JSON@@" end\n'
        "local sz = mats.Size\n"
        "local palette, pmap, runs = {}, {}, {}\n"
        "local curM, curO, curC = nil, nil, 0\n"
        "for x = 1, sz.X do\n"
        "  for y = 1, sz.Y do\n"
        "    for z = 1, sz.Z do\n"
        "      local mname = mats[x][y][z].Name\n"
        "      local mid = pmap[mname]\n"
        "      if not mid then table.insert(palette, mname); mid = #palette; pmap[mname] = mid end\n"
        "      local oi = math.floor((tonumber(occs[x][y][z]) or 0) * 1000 + 0.5)\n"
        "      if mid == curM and oi == curO then\n"
        "        curC = curC + 1\n"
        "      else\n"
        "        if curC > 0 then table.insert(runs, {curM, curO, curC}) end\n"
        "        curM, curO, curC = mid, oi, 1\n"
        "      end\n"
        "    end\n"
        "  end\n"
        "end\n"
        "if curC > 0 then table.insert(runs, {curM, curO, curC}) end\n"
        f'return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, min = {{{x1}, {y1}, {z1}}}, max = {{{x2}, {y2}, {z2}}}, size = {{sz.X, sz.Y, sz.Z}}, resolution = 4, palette = palette, runs = runs}}) .. "@@END_GAS_JSON@@"\n'
    )


def _decode_rle_voxels(snapshot: dict[str, Any]) -> list[tuple[str, int]]:
    palette = list(snapshot.get("palette") or ["Air"])
    out: list[tuple[str, int]] = []
    for rn in snapshot.get("runs") or []:
        mat_idx, occ_i, cnt = int(rn[0]), int(rn[1]), int(rn[2])
        mat_name = str(palette[mat_idx - 1]) if 1 <= mat_idx <= len(palette) else "Air"
        out.extend([(mat_name, occ_i)] * cnt)
    return out


def compute_three_way_voxel_merge(
    before_snap: dict[str, Any],
    after_snap: dict[str, Any],
    current_snap: dict[str, Any],
    *,
    max_conflict_samples: int = 32,
) -> dict[str, Any]:
    """3-way terrain voxel undo merge preserving manual Studio edits.

    For each voxel coordinate ``(x, y, z)``:
    - If ``before == after`` (untouched by this brush, e.g. bbox edge outside sphere radius):
      always preserve ``current``.
    - Else if ``current == after`` (still matches post-brush state):
      safely restore ``before``.
    - Else if ``current == before`` (already matches pre-brush state):
      no-op.
    - Else (manual edit in Studio after this brush):
      preserve ``current`` and record conflict details.
    """
    sx, sy, sz = [int(v) for v in (before_snap.get("size") or [1, 1, 1])]
    rmin = [int(v) for v in (before_snap.get("min") or [0, 0, 0])]
    bef = _decode_rle_voxels(before_snap)
    aft = _decode_rle_voxels(after_snap)
    cur = _decode_rle_voxels(current_snap)
    total = sx * sy * sz
    if len(bef) != total or len(aft) != total or len(cur) != total:
        return {"ok": False, "error": "rle_length_mismatch"}
    merged: list[tuple[str, int]] = []
    restored = 0
    already = 0
    skipped_untouched = 0
    conflicts = 0
    samples: list[dict[str, Any]] = []
    cmin: list[int] | None = None
    cmax: list[int] | None = None
    idx = 0
    for x in range(1, sx + 1):
        for y in range(1, sy + 1):
            for z in range(1, sz + 1):
                bm, bo = bef[idx]
                am, ao = aft[idx]
                cm, co = cur[idx]
                idx += 1
                if bm == am and abs(bo - ao) <= 1:
                    merged.append((cm, co))
                    skipped_untouched += 1
                elif cm == am and abs(co - ao) <= 1:
                    merged.append((bm, bo))
                    restored += 1
                elif cm == bm and abs(co - bo) <= 1:
                    merged.append((cm, co))
                    already += 1
                else:
                    merged.append((cm, co))
                    conflicts += 1
                    wx, wy, wz = rmin[0] + (x - 1) * 4, rmin[1] + (y - 1) * 4, rmin[2] + (z - 1) * 4
                    if cmin is None or cmax is None:
                        cmin = [wx, wy, wz]
                        cmax = [wx + 4, wy + 4, wz + 4]
                    else:
                        cmin = [min(cmin[0], wx), min(cmin[1], wy), min(cmin[2], wz)]
                        cmax = [max(cmax[0], wx + 4), max(cmax[1], wy + 4), max(cmax[2], wz + 4)]
                    if len(samples) < max_conflict_samples:
                        samples.append({
                            "coord": [x, y, z],
                            "worldPos": [wx, wy, wz],
                            "before": [bm, bo],
                            "after": [am, ao],
                            "current": [cm, co],
                        })
    # Re-encode merged RLE
    palette: list[str] = []
    pmap: dict[str, int] = {}
    runs: list[list[int]] = []
    cur_m = cur_o = None
    cur_c = 0
    for mn, oi in merged:
        mid = pmap.get(mn)
        if mid is None:
            palette.append(mn)
            mid = len(palette)
            pmap[mn] = mid
        if mid == cur_m and oi == cur_o:
            cur_c += 1
        else:
            if cur_c > 0 and cur_m is not None and cur_o is not None:
                runs.append([cur_m, cur_o, cur_c])
            cur_m, cur_o, cur_c = mid, oi, 1
    if cur_c > 0 and cur_m is not None and cur_o is not None:
        runs.append([cur_m, cur_o, cur_c])
    status = "conflict" if (conflicts > 0 and restored == 0) else ("partially_undone" if conflicts > 0 else "undone")
    return {
        "ok": status != "conflict",
        "status": status,
        "restoredCount": restored,
        "alreadyRestoredCount": already,
        "skippedUntouchedCount": skipped_untouched,
        "conflictCount": conflicts,
        "conflicts": samples,
        "conflictBounds": {"min": cmin, "max": cmax} if cmin and cmax else None,
        "mergedSnapshot": {
            "min": list(before_snap["min"]),
            "max": list(before_snap["max"]),
            "size": [sx, sy, sz],
            "resolution": 4,
            "palette": palette,
            "runs": runs,
        },
    }


def build_write_terrain_voxels_luau(
    snapshot: dict[str, Any],
    after_snapshot: dict[str, Any] | None = None,
) -> str:
    """Restore an RLE-compressed Terrain snapshot via 3-way comparison protecting manual Studio edits.

    When ``after_snapshot`` is supplied (standard path since v0.10.8), every voxel is compared:
    - ``before == after`` (untouched bbox cell): preserve ``current``.
    - ``current == after``: restore ``before``.
    - ``current == before``: no-op.
    - Otherwise (manual user edit): preserve ``current`` and report conflict details.
    """
    rmin = snapshot.get("min") or [0, 0, 0]
    rmax = snapshot.get("max") or [4, 4, 4]
    before_json = json.dumps(
        {
            "min": [int(v) for v in rmin],
            "max": [int(v) for v in rmax],
            "size": [int(v) for v in (snapshot.get("size") or [1, 1, 1])],
            "palette": list(snapshot.get("palette") or ["Air"]),
            "runs": list(snapshot.get("runs") or []),
        },
        separators=(",", ":"),
    )
    if after_snapshot is not None:
        after_json = json.dumps(
            {
                "min": [int(v) for v in (after_snapshot.get("min") or rmin)],
                "max": [int(v) for v in (after_snapshot.get("max") or rmax)],
                "size": [int(v) for v in (after_snapshot.get("size") or snapshot.get("size") or [1, 1, 1])],
                "palette": list(after_snapshot.get("palette") or ["Air"]),
                "runs": list(after_snapshot.get("runs") or []),
            },
            separators=(",", ":"),
        )
        return (
            'local HttpService = game:GetService("HttpService")\n'
            "local Terrain = workspace.Terrain\n"
            f"local beforeSnap = HttpService:JSONDecode({json.dumps(before_json)})\n"
            f"local afterSnap = HttpService:JSONDecode({json.dumps(after_json)})\n"
            "local r = Region3.new(Vector3.new(beforeSnap.min[1], beforeSnap.min[2], beforeSnap.min[3]), Vector3.new(beforeSnap.max[1], beforeSnap.max[2], beforeSnap.max[3])):ExpandToGrid(4)\n"
            "local ok, mats, occs = pcall(function() return Terrain:ReadVoxels(r, 4) end)\n"
            'if not ok then return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = false, error = "read_voxels_failed"}) .. "@@END_GAS_JSON@@" end\n'
            "local sz = mats.Size\n"
            "local function makeReader(sn)\n"
            "  local enums = {}\n"
            "  for i, name in ipairs(sn.palette or {}) do\n"
            "    local okM, em = pcall(function() return Enum.Material[tostring(name)] end)\n"
            "    enums[i] = (okM and em) or Enum.Material.Air\n"
            "  end\n"
            "  local idx, left, mat, matName, occI = 1, 0, Enum.Material.Air, 'Air', 0\n"
            "  return function()\n"
            "    while left <= 0 and idx <= #(sn.runs or {}) do\n"
            "      local rn = sn.runs[idx]; idx = idx + 1\n"
            "      local mi = tonumber(rn[1]) or 1\n"
            "      mat = enums[mi] or Enum.Material.Air\n"
            "      matName = tostring((sn.palette or {})[mi] or 'Air')\n"
            "      occI = tonumber(rn[2]) or 0\n"
            "      left = tonumber(rn[3]) or 0\n"
            "    end\n"
            "    if left <= 0 then return nil end\n"
            "    left = left - 1\n"
            "    return mat, matName, occI\n"
            "  end\n"
            "end\n"
            "local nextBefore = makeReader(beforeSnap)\n"
            "local nextAfter = makeReader(afterSnap)\n"
            "local restoredCount, alreadyRestoredCount, skippedUntouchedCount, conflictCount = 0, 0, 0, 0\n"
            "local conflicts = {}\n"
            "local cmin, cmax = nil, nil\n"
            "for x = 1, sz.X do\n"
            "  for y = 1, sz.Y do\n"
            "    for z = 1, sz.Z do\n"
            "      local bMat, bName, bOccI = nextBefore()\n"
            "      local aMat, aName, aOccI = nextAfter()\n"
            '      if not bMat or not aMat then return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = false, error = "truncated_rle_runs"}) .. "@@END_GAS_JSON@@" end\n'
            "      local cName = mats[x][y][z].Name\n"
            "      local cOccI = math.floor((tonumber(occs[x][y][z]) or 0) * 1000 + 0.5)\n"
            "      if bName == aName and math.abs(bOccI - aOccI) <= 1 then\n"
            "        skippedUntouchedCount = skippedUntouchedCount + 1\n"
            "      elseif cName == aName and math.abs(cOccI - aOccI) <= 1 then\n"
            "        mats[x][y][z] = bMat\n"
            "        occs[x][y][z] = bOccI / 1000\n"
            "        restoredCount = restoredCount + 1\n"
            "      elseif cName == bName and math.abs(cOccI - bOccI) <= 1 then\n"
            "        alreadyRestoredCount = alreadyRestoredCount + 1\n"
            "      else\n"
            "        conflictCount = conflictCount + 1\n"
            "        local wx, wy, wz = beforeSnap.min[1] + (x - 1) * 4, beforeSnap.min[2] + (y - 1) * 4, beforeSnap.min[3] + (z - 1) * 4\n"
            "        if not cmin then cmin = {wx, wy, wz}; cmax = {wx + 4, wy + 4, wz + 4}\n"
            "        else cmin = {math.min(cmin[1], wx), math.min(cmin[2], wy), math.min(cmin[3], wz)}; cmax = {math.max(cmax[1], wx + 4), math.max(cmax[2], wy + 4), math.max(cmax[3], wz + 4)} end\n"
            "        if #conflicts < 32 then table.insert(conflicts, {coord = {x, y, z}, worldPos = {wx, wy, wz}, before = {bName, bOccI}, after = {aName, aOccI}, current = {cName, cOccI}}) end\n"
            "      end\n"
            "    end\n"
            "  end\n"
            "end\n"
            "if restoredCount > 0 then\n"
            "  local wok, werr = pcall(function() Terrain:WriteVoxels(r, 4, mats, occs) end)\n"
            '  if not wok then return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = false, error = tostring(werr)}) .. "@@END_GAS_JSON@@" end\n'
            "end\n"
            "local status = (conflictCount > 0 and restoredCount == 0) and 'conflict' or ((conflictCount > 0) and 'partially_undone' or 'undone')\n"
            "local bounds = cmin and {min = cmin, max = cmax} or nil\n"
            'return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = (status ~= "conflict"), restored = (conflictCount == 0), partial = (conflictCount > 0 and restoredCount > 0), status = status, restoredCount = restoredCount, alreadyRestoredCount = alreadyRestoredCount, skippedUntouchedCount = skippedUntouchedCount, conflictCount = conflictCount, conflicts = conflicts, conflictBounds = bounds, size = {sz.X, sz.Y, sz.Z}}) .. "@@END_GAS_JSON@@"\n'
        )
    return (
        'local HttpService = game:GetService("HttpService")\n'
        "local Terrain = workspace.Terrain\n"
        f"local snap = HttpService:JSONDecode({json.dumps(before_json)})\n"
        "local r = Region3.new(Vector3.new(snap.min[1], snap.min[2], snap.min[3]), Vector3.new(snap.max[1], snap.max[2], snap.max[3])):ExpandToGrid(4)\n"
        "local ok, mats, occs = pcall(function() return Terrain:ReadVoxels(r, 4) end)\n"
        'if not ok then return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = false, error = "read_voxels_failed"}) .. "@@END_GAS_JSON@@" end\n'
        "local sz = mats.Size\n"
        "local matEnums = {}\n"
        "for i, name in ipairs(snap.palette or {}) do\n"
        "  local okM, em = pcall(function() return Enum.Material[tostring(name)] end)\n"
        "  matEnums[i] = (okM and em) or Enum.Material.Air\n"
        "end\n"
        "local runIdx, runLeft = 1, 0\n"
        "local curMat, curOcc = Enum.Material.Air, 0\n"
        "for x = 1, sz.X do\n"
        "  for y = 1, sz.Y do\n"
        "    for z = 1, sz.Z do\n"
        "      while runLeft <= 0 and runIdx <= #(snap.runs or {}) do\n"
        "        local rn = snap.runs[runIdx]\n"
        "        runIdx = runIdx + 1\n"
        "        curMat = matEnums[tonumber(rn[1]) or 1] or Enum.Material.Air\n"
        "        curOcc = (tonumber(rn[2]) or 0) / 1000\n"
        "        runLeft = tonumber(rn[3]) or 0\n"
        "      end\n"
        "      if runLeft <= 0 then return \"@@GAS_JSON@@\" .. HttpService:JSONEncode({ok = false, error = \"truncated_rle_runs\"}) .. \"@@END_GAS_JSON@@\" end\n"
        "      mats[x][y][z] = curMat\n"
        "      occs[x][y][z] = curOcc\n"
        "      runLeft = runLeft - 1\n"
        "    end\n"
        "  end\n"
        "end\n"
        "local wok, werr = pcall(function() Terrain:WriteVoxels(r, 4, mats, occs) end)\n"
        'if not wok then return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = false, error = tostring(werr)}) .. "@@END_GAS_JSON@@" end\n'
        'return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = true, restored = true, size = {sz.X, sz.Y, sz.Z}}) .. "@@END_GAS_JSON@@"\n'
    )


def _escape_luau_literal(val: Any) -> str:
    """Safely quote a Python string as a valid Luau double-quoted string literal."""
    s = "" if val is None else str(val)
    out: list[str] = ['"']
    for ch in s:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 32 or code == 127:
            out.append(f"\\{code:03d}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def build_terrain_sculpt_luau(op_spec: dict[str, Any], *, revert: bool = False) -> str:
    """Generate Roblox Studio Terrain sculpt Luau for raise/lower/flatten/smooth/paint_biome/carve_path."""
    op = str(op_spec.get("op") or "raise").strip().lower()
    if op not in VALID_TERRAIN_OPS:
        raise ValueError(f"invalid terrain op: {op_spec.get('op')!r}")
    c = op_spec.get("center") or [0.0, 0.0, 0.0]
    cx, cy, cz = float(c[0]), float(c[1]), float(c[2])
    radius = max(2.0, min(200.0, float(op_spec.get("radius") or 16.0)))
    height = float(op_spec.get("height") or 8.0)
    raw_mat = op_spec.get("material")
    mat = "Grass" if raw_mat is None or raw_mat == "" else str(raw_mat)
    if mat not in VALID_TERRAIN_MATERIALS:
        raise ValueError(f"invalid terrain material: {raw_mat!r}")
    orig_op = op
    if revert:
        if op_spec.get("voxelSnapshot"):
            return build_write_terrain_voxels_luau(op_spec["voxelSnapshot"])
        if op in NON_REVERSIBLE_TERRAIN_OPS:
            raise ValueError(f"terrain op {op} is not safely reversible without a voxel snapshot")
        if op == "raise":
            op = "lower"
        elif op == "lower":
            op = "raise"
        elif op == "paint_biome":
            raw_prev = op_spec.get("previousMaterial")
            mat = "Grass" if raw_prev is None or raw_prev == "" else str(raw_prev)
            if mat not in VALID_TERRAIN_MATERIALS:
                raise ValueError(f"invalid previousMaterial: {raw_prev!r}")

    mat_lit = _escape_luau_literal(mat)
    op_lit = _escape_luau_literal(op)
    hdr = 'local HttpService = game:GetService("HttpService")\nlocal Terrain = workspace.Terrain\n'
    if op == "carve_path":
        pts = op_spec.get("points") or [[cx - radius, cz], [cx + radius, cz]]
        width = max(4.0, float(op_spec.get("width") or 10.0))
        pts_lua = ", ".join(f"Vector3.new({float(pt[0]):.2f}, {cy:.2f}, {float(pt[-1]):.2f})" for pt in pts)
        return (
            hdr
            + f"local pts = {{{pts_lua}}}\n"
            + f"local w = {width:.2f}\n"
            + "local segs = 0\n"
            + "for i = 1, #pts - 1 do\n"
            + "  local a, b = pts[i], pts[i+1]\n"
            + "  if (b - a).Magnitude >= 0.001 then\n"
            + "    local mid = (a + b) * 0.5\n"
            + "    local len = math.max(2, (b - a).Magnitude)\n"
            + "    local cf = CFrame.lookAt(mid, b)\n"
            + "    Terrain:FillBlock(cf * CFrame.new(0, 3, 0), Vector3.new(w, 6, len), Enum.Material.Air)\n"
            + f"    Terrain:FillBlock(cf * CFrame.new(0, -1.5, 0), Vector3.new(w, 3, len), Enum.Material.{mat})\n"
            + "    segs = segs + 1\n"
            + "  end\n"
            + "end\n"
            + 'return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = true, op = "carve_path", segments = segs}) .. "@@END_GAS_JSON@@"\n'
        )
    if op == "flatten":
        return (
            hdr
            + f"local cf = CFrame.new({cx:.2f}, {cy:.2f}, {cz:.2f})\n"
            + f"Terrain:FillBlock(cf * CFrame.new(0, {abs(height)*0.5:.2f}, 0), Vector3.new({radius*2:.2f}, {max(4.0, abs(height)):.2f}, {radius*2:.2f}), Enum.Material.Air)\n"
            + f"Terrain:FillBlock(cf * CFrame.new(0, -2, 0), Vector3.new({radius*2:.2f}, 4, {radius*2:.2f}), Enum.Material.{mat})\n"
            + 'return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = true, op = "flatten"}) .. "@@END_GAS_JSON@@"\n'
        )
    if op == "paint_biome":
        return (
            hdr
            + f"local r = Region3.new(Vector3.new({cx-radius:.2f}, {cy-12:.2f}, {cz-radius:.2f}), Vector3.new({cx+radius:.2f}, {cy+12:.2f}, {cz+radius:.2f})):ExpandToGrid(4)\n"
            + f"Terrain:ReplaceMaterial(r, 4, Enum.Material.Grass, Enum.Material.{mat})\n"
            + f"Terrain:ReplaceMaterial(r, 4, Enum.Material.Ground, Enum.Material.{mat})\n"
            + f'return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, op = "paint_biome", material = {mat_lit}}}) .. "@@END_GAS_JSON@@"\n'
        )
    if op == "smooth":
        return (
            hdr
            + f"local r = Region3.new(Vector3.new({cx-radius:.2f}, {cy-abs(height):.2f}, {cz-radius:.2f}), Vector3.new({cx+radius:.2f}, {cy+abs(height):.2f}, {cz+radius:.2f})):ExpandToGrid(4)\n"
            + "local ok, mats, occs = pcall(function() return Terrain:ReadVoxels(r, 4) end)\n"
            + 'if not ok then return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = false, op = "smooth", error = "read_voxels_failed"}) .. "@@END_GAS_JSON@@" end\n'
            + "local sz = occs.Size\n"
            + "local nextOccs = {}\n"
            + "for x = 2, sz.X - 1 do nextOccs[x] = {}\n"
            + "  for y = 2, sz.Y - 1 do nextOccs[x][y] = {}\n"
            + "    for z = 2, sz.Z - 1 do\n"
            + "      nextOccs[x][y][z] = (occs[x][y][z] * 2 + occs[x-1][y][z] + occs[x+1][y][z] + occs[x][y][z-1] + occs[x][y][z+1]) / 6\n"
            + "    end\n"
            + "  end\n"
            + "end\n"
            + "for x = 2, sz.X - 1 do for y = 2, sz.Y - 1 do for z = 2, sz.Z - 1 do occs[x][y][z] = nextOccs[x][y][z] end end end\n"
            + "Terrain:WriteVoxels(r, 4, mats, occs)\n"
            + 'return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = true, op = "smooth"}) .. "@@END_GAS_JSON@@"\n'
        )
    if op == "lower":
        target_y = (cy + abs(height) * 0.3) if (revert and orig_op == "raise") else cy
        return (
            hdr
            + f"Terrain:FillBall(Vector3.new({cx:.2f}, {target_y:.2f}, {cz:.2f}), {radius:.2f}, Enum.Material.Air)\n"
            + 'return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = true, op = "lower"}) .. "@@END_GAS_JSON@@"\n'
        )
    target_y = cy if (revert and orig_op == "lower") else (cy + abs(height) * 0.3)
    return (
        hdr
        + f"Terrain:FillBall(Vector3.new({cx:.2f}, {target_y:.2f}, {cz:.2f}), {radius:.2f}, Enum.Material.{mat})\n"
        + f'return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, op = {op_lit}, material = {mat_lit}}}) .. "@@END_GAS_JSON@@"\n'
    )


def build_apply_atmosphere_luau(preset: dict[str, Any]) -> str:
    """Generate Roblox Studio Lighting + Atmosphere preset application Luau."""
    amb = preset.get("ambient") or [110, 125, 145]
    oamb = preset.get("outdoorAmbient") or [135, 150, 170]
    fc = preset.get("fogColor") or [196, 218, 240]
    gs = "true" if preset.get("globalShadows", True) else "false"
    has_atmo = preset.get("hasAtmosphere")
    preset_id_lit = _escape_luau_literal(str(preset.get("id", "custom")))
    if has_atmo is False:
        atmo_block = (
            'local atmo = Lighting:FindFirstChildOfClass("Atmosphere")\n'
            'if atmo then atmo:Destroy() end\n'
        )
    else:
        atmo_block = (
            'local atmo = Lighting:FindFirstChildOfClass("Atmosphere") or Instance.new("Atmosphere", Lighting)\n'
            f"atmo.Density = {float(preset.get('fogDensity', 0.25)):.3f}\n"
            f"atmo.Color = Color3.fromRGB({int(fc[0])}, {int(fc[1])}, {int(fc[2])})\n"
        )
    return (
        'local HttpService = game:GetService("HttpService")\n'
        'local Lighting = game:GetService("Lighting")\n'
        f"Lighting.ClockTime = {float(preset.get('clockTime', 14.0)):.2f}\n"
        f"Lighting.Brightness = {float(preset.get('brightness', 2.0)):.2f}\n"
        f"Lighting.Ambient = Color3.fromRGB({int(amb[0])}, {int(amb[1])}, {int(amb[2])})\n"
        f"Lighting.OutdoorAmbient = Color3.fromRGB({int(oamb[0])}, {int(oamb[1])}, {int(oamb[2])})\n"
        f"Lighting.ExposureCompensation = {float(preset.get('exposureCompensation', 0.0)):.2f}\n"
        f"Lighting.GlobalShadows = {gs}\n"
        + atmo_block
        + f'return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, preset = {preset_id_lit}}}) .. "@@END_GAS_JSON@@"\n'
    )


def _map_engine_get_catalog(self: MapEditorEngine) -> dict[str, Any]:
    return {
        "ok": True,
        "subcategories": MAP_SUBCATEGORY_CATALOG,
        "atmospherePresets": list(ATMOSPHERE_PRESETS.values()),
        "terrainOps": sorted(VALID_TERRAIN_OPS),
        "terrainMaterials": sorted(VALID_TERRAIN_MATERIALS),
    }


def _validate_terrain_voxel_snapshot(
    snap_res: Any,
    expected_min: list[int],
    expected_max: list[int],
    expected_volume: int,
) -> tuple[bool, str]:
    """Validate completeness and structural integrity of a ReadVoxels RLE snapshot before sculpting."""
    if not isinstance(snap_res, dict) or snap_res.get("ok") is not True:
        return False, str((snap_res or {}).get("error") or "snapshot_not_ok")
    res_val = snap_res.get("resolution")
    if not isinstance(res_val, int) or isinstance(res_val, bool) or res_val != 4:
        return False, f"invalid_resolution:{res_val}"
    rmin = snap_res.get("min")
    rmax = snap_res.get("max")
    if (
        not isinstance(rmin, (list, tuple)) or len(rmin) != 3
        or not isinstance(rmax, (list, tuple)) or len(rmax) != 3
    ):
        return False, "missing_region_bounds"
    try:
        imin = [int(v) for v in rmin]
        imax = [int(v) for v in rmax]
    except (TypeError, ValueError):
        return False, "invalid_region_bounds"
    if imin != [int(v) for v in expected_min] or imax != [int(v) for v in expected_max]:
        return False, "region_bounds_mismatch"
    sz = snap_res.get("size")
    if not isinstance(sz, (list, tuple)) or len(sz) != 3:
        return False, "missing_voxel_size"
    try:
        sx, sy, sz_z = int(sz[0]), int(sz[1]), int(sz[2])
    except (TypeError, ValueError):
        return False, "invalid_voxel_size"
    if sx <= 0 or sy <= 0 or sz_z <= 0:
        return False, "non_positive_voxel_size"
    exp_size = [max(1, (imax[i] - imin[i]) // 4) for i in range(3)]
    if [sx, sy, sz_z] != exp_size:
        return False, f"voxel_size_mismatch:{[sx, sy, sz_z]}!={exp_size}"
    total_expected = sx * sy * sz_z
    if total_expected != expected_volume or total_expected > TERRAIN_SNAPSHOT_MAX_VOXELS:
        return False, f"voxel_volume_mismatch:{total_expected}!={expected_volume}"
    palette = snap_res.get("palette")
    if not isinstance(palette, list) or len(palette) == 0 or not all(isinstance(m, str) and m for m in palette):
        return False, "invalid_palette"
    runs = snap_res.get("runs")
    if not isinstance(runs, list) or len(runs) == 0:
        return False, "empty_rle_runs"
    total_run_voxels = 0
    pal_len = len(palette)
    for rn in runs:
        if not isinstance(rn, (list, tuple)) or len(rn) != 3:
            return False, "malformed_rle_run"
        mat_idx, occ, cnt = rn[0], rn[1], rn[2]
        if not isinstance(mat_idx, int) or isinstance(mat_idx, bool) or mat_idx < 1 or mat_idx > pal_len:
            return False, f"material_index_out_of_range:{mat_idx}"
        if not isinstance(occ, (int, float)) or isinstance(occ, bool) or occ < 0 or occ > 1000:
            return False, f"invalid_occupancy:{occ}"
        if not isinstance(cnt, int) or isinstance(cnt, bool) or cnt <= 0:
            return False, f"invalid_run_count:{cnt}"
        total_run_voxels += cnt
    if total_run_voxels != total_expected:
        return False, f"rle_voxel_count_mismatch:{total_run_voxels}!={total_expected}"
    return True, ""


async def _map_engine_sculpt_terrain(
    self: MapEditorEngine,
    bridge: Any,
    *,
    op: str = "raise",
    center: list[float] | None = None,
    radius: float = 16.0,
    height: float = 8.0,
    material: str = "Grass",
    points: list[list[float]] | None = None,
    width: float = 10.0,
    label: str = "",
    project_id: str = "",
) -> dict[str, Any]:
    op_l = (op or "raise").strip().lower()
    if op_l not in VALID_TERRAIN_OPS:
        return {"ok": False, "error": f"不支持的地形操作: {op}"}
    mat = material if material in VALID_TERRAIN_MATERIALS else "Grass"
    rec = {
        "opId": f"ter_{uuid.uuid4().hex[:8]}",
        "op": op_l,
        "center": [float(v) for v in (center or [0.0, 0.0, 0.0])[:3]],
        "radius": max(2.0, min(200.0, float(radius))),
        "height": float(height),
        "material": mat,
        "previousMaterial": "Grass",
        "points": points or [],
        "width": float(width),
        "label": label or f"地形{op_l}",
        "projectId": str(project_id or ""),
        "status": "planned_offline",
        "studioApplied": False,
        "studioId": "",
        "reversible": False,
        "createdAt": int(time.time()),
    }
    luau = build_terrain_sculpt_luau(rec)
    studio_applied = False
    if bridge is not None:
        sid, _err = await self._require_studio(bridge, "")
        if sid:
            # Capture lossless RLE Terrain:ReadVoxels snapshot before mutating terrain
            rmin, rmax, voxel_count = _terrain_op_region(rec)
            rec["regionMin"] = rmin
            rec["regionMax"] = rmax
            if voxel_count > TERRAIN_SNAPSHOT_MAX_VOXELS:
                rec["status"] = "rejected_too_large"
                rec["reversible"] = False
                rec["studioApplied"] = False
                self._state = self._load()
                rec["opSeq"] = self._next_op_seq()
                self._state.setdefault("terrainHistory", []).append(rec)
                self._save()
                return {
                    "ok": False,
                    "error": "terrain_region_too_large",
                    "terrainOp": rec,
                    "studioApplied": False,
                    "luau": luau,
                }
            snap_ok = False
            snap_err = ""
            try:
                snap_res = await bridge.execute_luau(
                    build_read_terrain_voxels_luau(rmin, rmax),
                    studio_id=sid,
                    timeout=12.0,
                )
                valid_snap, v_err = _validate_terrain_voxel_snapshot(snap_res, rmin, rmax, voxel_count)
                if valid_snap:
                    rec["voxelSnapshot"] = {
                        "min": [int(v) for v in snap_res["min"]],
                        "max": [int(v) for v in snap_res["max"]],
                        "size": [int(v) for v in snap_res["size"]],
                        "resolution": int(snap_res.get("resolution") or 4),
                        "palette": list(snap_res["palette"]),
                        "runs": list(snap_res["runs"]),
                    }
                    rec["reversible"] = True
                    snap_ok = True
                else:
                    snap_err = v_err or str((snap_res or {}).get("error") or "empty_or_invalid_voxel_snapshot")
            except Exception as exc:
                snap_err = str(exc) or "snapshot_exception"
            if not snap_ok:
                rec["status"] = "snapshot_failed"
                rec["reversible"] = False
                rec["studioApplied"] = False
                rec.pop("voxelSnapshot", None)
                self._state = self._load()
                rec["opSeq"] = self._next_op_seq()
                self._state.setdefault("terrainHistory", []).append(rec)
                self._save()
                return {
                    "ok": False,
                    "error": f"terrain_snapshot_required: {snap_err}",
                    "terrainOp": rec,
                    "studioApplied": False,
                    "luau": luau,
                }
            try:
                res = await bridge.execute_luau(luau, studio_id=sid, timeout=12.0)
            except Exception as exc:
                res = {"ok": False, "error": str(exc) or "terrain_apply_exception"}
            studio_applied = bool(isinstance(res, dict) and res.get("ok") is True)
            if studio_applied:
                rec["studioId"] = sid
                rec["studioApplied"] = True
                # Capture post-brush RLE voxel snapshot for 3-way undo conflict detection
                after_ok = False
                after_err = ""
                try:
                    after_res = await bridge.execute_luau(
                        build_read_terrain_voxels_luau(rmin, rmax),
                        studio_id=sid,
                        timeout=12.0,
                    )
                    valid_after, a_err = _validate_terrain_voxel_snapshot(after_res, rmin, rmax, voxel_count)
                    if valid_after:
                        rec["afterVoxelSnapshot"] = {
                            "min": [int(v) for v in after_res["min"]],
                            "max": [int(v) for v in after_res["max"]],
                            "size": [int(v) for v in after_res["size"]],
                            "resolution": int(after_res.get("resolution") or 4),
                            "palette": list(after_res["palette"]),
                            "runs": list(after_res["runs"]),
                        }
                        after_ok = True
                    else:
                        after_err = a_err or "invalid_after_voxel_snapshot"
                except Exception as exc:
                    after_err = str(exc) or "after_snapshot_exception"
                if after_ok:
                    rec["status"] = "committed"
                    rec["reversible"] = True
                else:
                    rec["status"] = "committed"
                    rec["reversible"] = False
                    rec["afterSnapshotError"] = after_err
            else:
                rec["status"] = "uncertain"
                rec.pop("voxelSnapshot", None)
                rec.pop("afterVoxelSnapshot", None)
                rec["reversible"] = False
                rec["studioApplied"] = False
                err_msg = str((res or {}).get("error") or "实机地形雕刻响应异常")
                self._state = self._load()
                rec["opSeq"] = self._next_op_seq()
                self._state.setdefault("terrainHistory", []).append(rec)
                self._save()
                return {"ok": False, "error": err_msg, "terrainOp": rec, "studioApplied": False, "luau": luau}
        else:
            rec["status"] = "planned_offline"
    self._state = self._load()
    rec["opSeq"] = self._next_op_seq()
    self._state.setdefault("terrainHistory", []).append(rec)
    self._save()
    public_rec = {k: v for k, v in rec.items() if k not in ("voxelSnapshot", "afterVoxelSnapshot")}
    return {"ok": True, "terrainOp": public_rec, "studioApplied": studio_applied, "luau": luau}


def _terrain_regions_overlap(a_min: list[float], a_max: list[float], b_min: list[float], b_max: list[float]) -> bool:
    if len(a_min) != 3 or len(a_max) != 3 or len(b_min) != 3 or len(b_max) != 3:
        return True
    return all(float(a_min[i]) < float(b_max[i]) and float(b_min[i]) < float(a_max[i]) for i in range(3))


def _terrain_rec_bounds(rec: dict[str, Any]) -> tuple[list[float], list[float]]:
    vs = rec.get("voxelSnapshot")
    if isinstance(vs, dict) and vs.get("min") and vs.get("max"):
        return list(vs["min"]), list(vs["max"])
    if rec.get("regionMin") and rec.get("regionMax"):
        return list(rec["regionMin"]), list(rec["regionMax"])
    rmin, rmax, _ = _terrain_op_region(rec)
    return rmin, rmax


async def _map_engine_undo_terrain(
    self: MapEditorEngine,
    bridge: Any,
    op_id: str | None = None,
    *,
    project_id: str = "",
) -> dict[str, Any]:
    self._state = self._load()
    hist = self._state.setdefault("terrainHistory", [])
    pid = str(project_id or "").strip()
    target = None
    target_idx = -1
    for idx in range(len(hist) - 1, -1, -1):
        item = hist[idx]
        if item.get("status") == "undone":
            continue
        if op_id:
            if item.get("opId") == op_id:
                item_pid = str(item.get("projectId") or "").strip()
                if pid and item_pid and item_pid != pid:
                    return {
                        "ok": False,
                        "opId": op_id,
                        "studioApplied": False,
                        "error": "project_mismatch",
                    }
                target = item
                target_idx = idx
                break
        else:
            if pid and str(item.get("projectId") or "").strip() != pid:
                continue
            target = item
            target_idx = idx
            break
    if not target:
        return {"ok": False, "error": "没有可撤回的地形编辑记录。"}
    t_status = str(target.get("status") or "")
    if t_status in ("uncertain", "failed", "snapshot_failed", "rejected_too_large"):
        return {
            "ok": False,
            "opId": target["opId"],
            "studioApplied": False,
            "error": f"terrain_op_not_reversible:{t_status}",
        }
    was_studio_applied = bool(target.get("studioApplied")) and t_status == "committed" and bool(target.get("studioId"))
    if not was_studio_applied:
        target["status"] = "undone"
        target["undoneAt"] = int(time.time())
        self._save()
        return {"ok": True, "opId": target["opId"], "status": "undone", "studioApplied": False, "offlineOnly": True}
    if bridge is None:
        return {
            "ok": False,
            "opId": target["opId"],
            "studioApplied": False,
            "error": "Studio 未连接，无法撤销已写入实机的地形操作。",
        }
    sid, err = await self._require_studio(bridge, str(target.get("studioId") or ""))
    if not sid:
        return {
            "ok": False,
            "opId": target["opId"],
            "studioApplied": False,
            "error": err or "目标 Studio 工程不匹配，已阻止跨工程地形撤销。",
        }
    if not target.get("voxelSnapshot"):
        return {
            "ok": False,
            "opId": target["opId"],
            "studioApplied": False,
            "error": f"地形操作 {target.get('op')} 缺少体素快照，已阻止不安全的实机撤销。",
        }
    if not target.get("afterVoxelSnapshot"):
        return {
            "ok": False,
            "opId": target["opId"],
            "studioApplied": False,
            "error": "missing_after_voxel_snapshot",
            "message": f"地形操作 {target.get('op')} 缺少写后体素快照，无法安全执行三方冲突检测，已阻止覆盖手动编辑。",
        }
    # Reject out-of-order undo if any later active committed op overlaps this region
    t_min, t_max = _terrain_rec_bounds(target)
    for later in hist[target_idx + 1:]:
        if later.get("status") == "committed" and later.get("studioApplied"):
            l_min, l_max = _terrain_rec_bounds(later)
            if _terrain_regions_overlap(t_min, t_max, l_min, l_max):
                return {
                    "ok": False,
                    "opId": target["opId"],
                    "studioApplied": False,
                    "error": "overlap_conflict",
                }
    luau = build_write_terrain_voxels_luau(target["voxelSnapshot"], target["afterVoxelSnapshot"])
    res = await bridge.execute_luau(luau, studio_id=sid, timeout=15.0)
    if not isinstance(res, dict):
        return {
            "ok": False,
            "opId": target["opId"],
            "studioApplied": False,
            "error": "实机地形体素快照恢复失败，未修改本地记录状态。",
        }
    conflict_count = int(res.get("conflictCount") or 0)
    restored_count = int(res.get("restoredCount") or 0)
    skipped_untouched = int(res.get("skippedUntouchedCount") or 0)
    conflicts = list(res.get("conflicts") or [])
    conflict_bounds = res.get("conflictBounds")
    res_status = str(res.get("status") or "")
    if res_status == "conflict" or (not res.get("ok") and conflict_count > 0):
        return {
            "ok": False,
            "opId": target["opId"],
            "status": "conflict",
            "error": "manual_terrain_conflict",
            "message": f"检测到 {conflict_count} 个体素在 Studio 中被手动修改，已全部保留且未覆盖。",
            "studioApplied": False,
            "restoredViaSnapshot": False,
            "restoredCount": restored_count,
            "conflictCount": conflict_count,
            "skippedUntouchedCount": skipped_untouched,
            "conflicts": conflicts,
            "conflictBounds": conflict_bounds,
        }
    if res.get("ok") is not True:
        return {
            "ok": False,
            "opId": target["opId"],
            "studioApplied": False,
            "error": str(res.get("error") or "实机地形体素快照恢复失败，未修改本地记录状态。"),
        }
    # Post-undo readback verification
    readback_verified = False
    try:
        rmin_i = [int(v) for v in t_min]
        rmax_i = [int(v) for v in t_max]
        vol = max(1, (rmax_i[0] - rmin_i[0]) // 4) * max(1, (rmax_i[1] - rmin_i[1]) // 4) * max(1, (rmax_i[2] - rmin_i[2]) // 4)
        rb_res = await bridge.execute_luau(build_read_terrain_voxels_luau(rmin_i, rmax_i), studio_id=sid, timeout=12.0)
        rb_ok, _ = _validate_terrain_voxel_snapshot(rb_res, rmin_i, rmax_i, vol)
        readback_verified = bool(rb_ok)
    except Exception:
        readback_verified = False
    final_status = "partially_undone" if conflict_count > 0 else "undone"
    target["status"] = final_status
    target["undoneAt"] = int(time.time())
    if conflict_count > 0:
        target["conflictCount"] = conflict_count
        target["conflicts"] = conflicts
        if conflict_bounds:
            target["conflictBounds"] = conflict_bounds
    self._save()
    return {
        "ok": True,
        "undoDomain": "terrain",
        "opId": target["opId"],
        "status": final_status,
        "studioApplied": True,
        "restoredViaSnapshot": True,
        "restoredCount": restored_count,
        "conflictCount": conflict_count,
        "skippedUntouchedCount": skipped_untouched,
        "conflicts": conflicts,
        "conflictBounds": conflict_bounds,
        "readbackVerified": readback_verified,
    }


def _map_engine_validate_spatial_layout(
    self: MapEditorEngine,
    *,
    min_clearance: float = 4.0,
    max_ground_gap: float = 1.5,
    floor_separation: float = 10.0,
    intentional_suspended_ids: list[str] | set[str] | None = None,
    hollow_object_ids: list[str] | set[str] | None = None,
    raycast_samples: dict[str, dict[str, Any]] | None = None,
    coverage_complete: bool = True,
    uncovered_reasons: list[str] | None = None,
) -> dict[str, Any]:
    """Read-only spatial audit distinguishing measured facts, suspect items, and uncovered checks (J03/N12)."""
    self._state = self._load()
    active_objs: list[dict[str, Any]] = []
    for b in self._state.get("batches", []):
        if b.get("status") == "undone":
            continue
        removed_set = set(b.get("removedIds") or [])
        for oid, obj in (b.get("committedObjects") or {}).items():
            if oid in removed_set:
                continue
            entry = dict(obj)
            entry.setdefault("objectId", oid)
            entry.setdefault("batchId", b.get("batchId"))
            active_objs.append(entry)

    suspended_set = {str(x) for x in (intentional_suspended_ids or []) if x}
    hollow_set = {str(x) for x in (hollow_object_ids or []) if x}
    rc_map = raycast_samples if isinstance(raycast_samples, dict) else {}

    issues: list[dict[str, Any]] = []
    measured_facts: list[dict[str, Any]] = []
    suspect_items: list[dict[str, Any]] = []
    uncovered_checks: list[str] = list(uncovered_reasons or [])
    if not rc_map:
        uncovered_checks.append("live_raycast_ground_probe")
    if not hollow_set:
        uncovered_checks.append("hollow_mesh_exact_collision")
    uncovered_checks.append("hidden_under_bridge_geometry")

    roads = self._state.get("roadCorridors", [])
    locked_map = self._state.get("lockedObjects", {})

    def _is_suspended(obj: dict[str, Any], oid: str) -> bool:
        return (
            oid in suspended_set
            or bool(obj.get("suspended"))
            or bool(obj.get("intentionalSuspension"))
            or bool(obj.get("preserveHanging"))
        )

    def _floor_key(obj: dict[str, Any]) -> Any:
        for fk in ("floor", "floorIndex", "elevationLayer"):
            if obj.get(fk) is not None:
                return obj.get(fk)
        return None

    for obj in active_objs:
        pos = obj.get("pos") or [0.0, 0.0, 0.0]
        px, py, pz = float(pos[0]), float(pos[1]), float(pos[2])
        oid = str(obj.get("objectId") or "")
        for rc in roads:
            pts = rc.get("points") or []
            half_w = float(rc.get("width") or 12.0) * 0.5
            if len(pts) >= 2:
                dist = _dist_to_corridor_2d(px, pz, rc)
                if dist < half_w:
                    item = {
                        "severity": "error",
                        "code": "road_intrusion",
                        "category": "measured",
                        "objectId": oid,
                        "detail": f"物件 {oid} 入侵道路走廊 {rc.get('id')}（距中心线 {dist:.1f} < 半宽 {half_w:.1f}）",
                    }
                    issues.append(item)
                    measured_facts.append(item)
        # Protected zone / locked object keepout intrusion check
        if oid not in locked_map and not obj.get("locked"):
            fp = obj.get("footprint") or [2.0, 2.0, 2.0]
            obj_rad = max(float(fp[0]), float(fp[2])) * 0.5
            for loid, lo in locked_map.items():
                lpos = lo.get("pos") or [0.0, 0.0, 0.0]
                lrad = float(lo.get("radius") or 6.0)
                ldist = math.hypot(px - float(lpos[0]), pz - float(lpos[2]))
                if ldist < lrad + obj_rad:
                    item = {
                        "severity": "warning",
                        "code": "locked_keepout_intrusion",
                        "category": "measured",
                        "objectId": oid,
                        "otherObjectId": str(loid),
                        "detail": f"物件 {oid} 进入保护/锁定对象 {loid} 留白范围（距 {ldist:.1f} < 保护半径 {lrad + obj_rad:.1f}）",
                    }
                    issues.append(item)
                    measured_facts.append(item)
        # Raycast glass occlusion check
        rc_sample = rc_map.get(oid)
        if isinstance(rc_sample, dict) and rc_sample.get("hit"):
            mat = str(rc_sample.get("material") or "")
            trans = rc_sample.get("transparency")
            if rc_sample.get("isGlassLike") or mat == "Glass" or (isinstance(trans, (int, float)) and trans >= 0.5):
                item = {
                    "severity": "warning",
                    "code": "glass_raycast_occlusion",
                    "category": "suspect",
                    "objectId": oid,
                    "detail": f"物件 {oid} 下方射线命中透明/玻璃表面（材质 {mat or 'Glass'}，透明度 {trans}），更深层几何未覆盖",
                }
                issues.append(item)
                suspect_items.append(item)
                if "geometry_behind_transparent_surface" not in uncovered_checks:
                    uncovered_checks.append("geometry_behind_transparent_surface")
        # Elevation / floating vs intentional suspension
        if _is_suspended(obj, oid):
            fact = {
                "severity": "info",
                "code": "intentional_suspension_preserved",
                "category": "measured",
                "objectId": oid,
                "detail": f"物件 {oid} 已标注为刻意悬吊/悬挂（Y={py:.2f}），保留不报悬空故障",
            }
            measured_facts.append(fact)
        elif py > max_ground_gap or py < -max_ground_gap:
            item = {
                "severity": "warning",
                "code": "floating_or_buried",
                "category": "measured" if oid in rc_map else "suspect",
                "objectId": oid,
                "detail": f"物件 {oid} 高度 Y={py:.2f} 超出地面容差 ±{max_ground_gap:.1f} studs",
            }
            issues.append(item)
            if oid in rc_map:
                measured_facts.append(item)
            else:
                suspect_items.append(item)

    n = len(active_objs)
    for i in range(n):
        obj1 = active_objs[i]
        p1 = obj1.get("pos") or [0.0, 0.0, 0.0]
        oid1 = str(obj1.get("objectId") or "")
        f1 = _floor_key(obj1)
        for j in range(i + 1, n):
            obj2 = active_objs[j]
            p2 = obj2.get("pos") or [0.0, 0.0, 0.0]
            oid2 = str(obj2.get("objectId") or "")
            f2 = _floor_key(obj2)
            d2d = math.hypot(float(p1[0]) - float(p2[0]), float(p1[2]) - float(p2[2]))
            if d2d >= min_clearance:
                continue
            dy = abs(float(p1[1]) - float(p2[1]))
            cross_floor = (f1 is not None and f2 is not None and f1 != f2) or dy >= float(floor_separation)
            if cross_floor:
                item = {
                    "severity": "info",
                    "code": "cross_floor_projection_overlap",
                    "category": "suspect",
                    "objectId": oid1,
                    "otherObjectId": oid2,
                    "detail": f"物件 {oid1} 与 {oid2} 水平投影接近（{d2d:.2f} studs）但处于不同楼层/高度层（ΔY={dy:.2f}），禁止跨层自动改写",
                }
                issues.append(item)
                suspect_items.append(item)
                continue
            is_hollow = (
                oid1 in hollow_set
                or oid2 in hollow_set
                or bool(obj1.get("isHollow"))
                or bool(obj1.get("hollow"))
                or bool(obj2.get("isHollow"))
                or bool(obj2.get("hollow"))
            )
            if d2d < 1.2:
                if is_hollow:
                    item = {
                        "severity": "warning",
                        "code": "suspect_bbox_overlap",
                        "category": "suspect",
                        "objectId": oid1,
                        "otherObjectId": oid2,
                        "detail": f"物件 {oid1} 与 {oid2} 存在空心模型包围盒相交疑点（水平距 {d2d:.2f} studs），需精确几何或实机复核",
                    }
                    issues.append(item)
                    suspect_items.append(item)
                else:
                    item = {
                        "severity": "error",
                        "code": "overlap_collision",
                        "category": "measured",
                        "objectId": oid1,
                        "otherObjectId": oid2,
                        "detail": f"物件 {oid1} 与 {oid2} 间距仅 {d2d:.2f} studs，存在穿模重叠风险",
                    }
                    issues.append(item)
                    measured_facts.append(item)
            else:
                item = {
                    "severity": "info",
                    "code": "nav_clearance",
                    "category": "measured",
                    "objectId": oid1,
                    "otherObjectId": oid2,
                    "detail": f"物件 {oid1} 与 {oid2} 净距 {d2d:.2f} < 通行最小间距 {min_clearance:.1f} studs",
                }
                issues.append(item)
                measured_facts.append(item)

    errors = sum(1 for x in issues if x["severity"] == "error")
    warnings = sum(1 for x in issues if x["severity"] == "warning")
    score = max(0, 100 - errors * 20 - warnings * 8)
    auto_fix = []
    if any(x["code"] == "road_intrusion" for x in issues):
        auto_fix.append("将入侵道路走廊的物件沿法线移出道路半宽 + 2 studs，或撤回对应散点批次")
    if any(x["code"] == "overlap_collision" for x in issues):
        auto_fix.append("对穿模重叠物件增大散点 minSpacing 或执行单对象平移")
    if any(x["code"] == "floating_or_buried" for x in issues):
        auto_fix.append("对悬空/埋地物件重新执行 snapToGround 五点贴地落位（先确认非刻意悬吊）")

    eff_coverage = bool(coverage_complete) and not bool(uncovered_checks)
    return {
        "ok": True,
        "readOnly": True,
        "mutated": False,
        "coverageComplete": eff_coverage,
        "objectCount": len(active_objs),
        "roadCount": len(roads),
        "lockedCount": len(locked_map),
        "score": score,
        "passed": errors == 0,
        "errorCount": errors,
        "warningCount": warnings,
        "issueCount": len(issues),
        "issues": issues,
        "measuredFacts": measured_facts,
        "suspectItems": suspect_items,
        "uncoveredChecks": list(dict.fromkeys(uncovered_checks)),
        "autoFixPlan": auto_fix,
    }


def build_read_atmosphere_luau() -> str:
    """Read current Roblox Studio Lighting + Atmosphere properties for snapshot & conflict checks."""
    return (
        'local HttpService = game:GetService("HttpService")\n'
        'local Lighting = game:GetService("Lighting")\n'
        'local function rgb(c) return {math.floor(c.R*255+0.5), math.floor(c.G*255+0.5), math.floor(c.B*255+0.5)} end\n'
        'local atmo = Lighting:FindFirstChildOfClass("Atmosphere")\n'
        'return "@@GAS_JSON@@" .. HttpService:JSONEncode({\n'
        '  ok = true,\n'
        '  atmosphere = {\n'
        '    hasAtmosphere = atmo ~= nil,\n'
        '    clockTime = Lighting.ClockTime,\n'
        '    brightness = Lighting.Brightness,\n'
        '    ambient = rgb(Lighting.Ambient),\n'
        '    outdoorAmbient = rgb(Lighting.OutdoorAmbient),\n'
        '    exposureCompensation = Lighting.ExposureCompensation,\n'
        '    globalShadows = Lighting.GlobalShadows == true,\n'
        '    fogDensity = atmo and atmo.Density or 0,\n'
        '    fogColor = atmo and rgb(atmo.Color) or {196, 218, 240},\n'
        '  }\n'
        '}) .. "@@END_GAS_JSON@@"\n'
    )


_ATMOSPHERE_NUM_KEYS = ("clockTime", "brightness", "exposureCompensation", "fogDensity")
_ATMOSPHERE_RGB_KEYS = ("ambient", "outdoorAmbient", "fogColor")
_ATMOSPHERE_REQUIRED_KEYS = (
    "clockTime",
    "brightness",
    "ambient",
    "outdoorAmbient",
    "exposureCompensation",
    "globalShadows",
    "fogDensity",
    "fogColor",
)


def _is_valid_atmo_num(v: Any) -> bool:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    return math.isfinite(float(v))


def _is_valid_atmo_rgb(v: Any) -> bool:
    return (
        isinstance(v, (list, tuple))
        and len(v) == 3
        and all(_is_valid_atmo_num(x) for x in v)
    )


def _validate_atmosphere_snapshot(
    snapshot: Any,
    *,
    required_keys: list[str] | tuple[str, ...] | None = None,
) -> tuple[bool, list[str]]:
    if not isinstance(snapshot, dict):
        return False, list(required_keys or _ATMOSPHERE_REQUIRED_KEYS)
    keys = list(required_keys or _ATMOSPHERE_REQUIRED_KEYS)
    invalid: list[str] = []
    for k in keys:
        if k not in snapshot:
            invalid.append(k)
            continue
        v = snapshot[k]
        if k in _ATMOSPHERE_NUM_KEYS:
            if not _is_valid_atmo_num(v):
                invalid.append(k)
        elif k == "globalShadows":
            if not isinstance(v, bool):
                invalid.append(k)
        elif k in _ATMOSPHERE_RGB_KEYS:
            if not _is_valid_atmo_rgb(v):
                invalid.append(k)
        elif k == "hasAtmosphere":
            if not isinstance(v, bool):
                invalid.append(k)
    return len(invalid) == 0, invalid


def _atmosphere_fields_match(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    """Compare Lighting/Atmosphere numeric, bool, and RGB fields; return list of drifted or missing field names."""
    drifted: list[str] = []
    for k in _ATMOSPHERE_NUM_KEYS:
        if k in expected:
            if k not in actual or not _is_valid_atmo_num(actual[k]) or not _is_valid_atmo_num(expected[k]):
                drifted.append(k)
            elif abs(float(expected[k]) - float(actual[k])) > 0.02:
                drifted.append(k)
    if "globalShadows" in expected:
        if "globalShadows" not in actual or not isinstance(actual["globalShadows"], bool):
            drifted.append("globalShadows")
        elif bool(expected["globalShadows"]) != bool(actual["globalShadows"]):
            drifted.append("globalShadows")
    if "hasAtmosphere" in expected and "hasAtmosphere" in actual:
        if bool(expected["hasAtmosphere"]) != bool(actual["hasAtmosphere"]):
            drifted.append("hasAtmosphere")
    for k in _ATMOSPHERE_RGB_KEYS:
        if k in expected:
            ev, av = expected.get(k), actual.get(k)
            if not _is_valid_atmo_rgb(ev) or not _is_valid_atmo_rgb(av):
                drifted.append(k)
            elif any(abs(int(round(float(ev[i]))) - int(round(float(av[i])))) > 2 for i in range(3)):
                drifted.append(k)
    return drifted


def _invoke_commit_boundary(check_commit_boundary: Any) -> dict[str, Any] | None:
    if not callable(check_commit_boundary):
        return None
    res = check_commit_boundary()
    if isinstance(res, dict):
        return res
    if res is False:
        return {"ok": False, "status": "context_changed", "error": "工程、会话或指令已改变，已阻止写入。"}
    return None


def _batch_project_id(batch: dict[str, Any]) -> str:
    return str(batch.get("projectId") or (batch.get("meta") or {}).get("projectId") or "").strip()


async def _map_engine_apply_atmosphere_preset(
    self: MapEditorEngine,
    bridge: Any,
    preset_id: str,
    *,
    overrides: dict[str, Any] | None = None,
    project_id: str = "",
) -> dict[str, Any]:
    base = dict(ATMOSPHERE_PRESETS.get(preset_id) or ATMOSPHERE_PRESETS["outdoor_daylight"])
    if overrides:
        for k, v in overrides.items():
            if v is not None:
                base[k] = v
    pid = str(project_id or "").strip()
    self._state = self._load()
    prior_active = json.loads(json.dumps(self._state["activeAtmosphere"])) if isinstance(self._state.get("activeAtmosphere"), dict) else None
    prev_atmo = prior_active
    after_snapshot: dict[str, Any] | None = json.loads(json.dumps(base))
    luau = build_apply_atmosphere_luau(base)
    studio_applied = False
    pre_snapshot_valid = prev_atmo is not None
    post_snapshot_valid = True
    missing_pre_fields: list[str] = []
    missing_post_fields: list[str] = []
    sid = ""
    if bridge is not None:
        sid, _err = await self._require_studio(bridge, "")
        if sid:
            # Fail-closed live snapshot capture: NEVER backfill missing Studio fields from old state or preset defaults.
            prev_atmo = None
            pre_snapshot_valid = False
            after_snapshot = None
            post_snapshot_valid = False
            try:
                live_pre = await bridge.execute_luau(build_read_atmosphere_luau(), studio_id=sid, timeout=8.0)
                if isinstance(live_pre, dict) and live_pre.get("ok") is True and isinstance(live_pre.get("atmosphere"), dict):
                    valid_pre, miss_pre = _validate_atmosphere_snapshot(
                        live_pre["atmosphere"],
                        required_keys=_ATMOSPHERE_REQUIRED_KEYS,
                    )
                    if valid_pre:
                        prev_atmo = dict(live_pre["atmosphere"])
                        if "id" not in prev_atmo and isinstance(prior_active, dict) and prior_active.get("id"):
                            prev_atmo["id"] = prior_active["id"]
                        pre_snapshot_valid = True
                    else:
                        missing_pre_fields = list(miss_pre)
                else:
                    missing_pre_fields = ["readback_not_ok"]
            except Exception as exc:
                missing_pre_fields = [f"readback_error:{type(exc).__name__}"]
            if not pre_snapshot_valid:
                # Fail-closed BEFORE first Studio write: zero writes, preserve prior activeAtmosphere & history.
                return {
                    "ok": False,
                    "code": "PRE_SNAPSHOT_INCOMPLETE",
                    "error": "应用前未能完整读取 Studio 光照原始状态，已拒绝写入以保护人工参数。",
                    "undoDomain": "atmosphere",
                    "opId": f"atmo_{uuid.uuid4().hex[:8]}",
                    "projectId": pid,
                    "studioId": sid,
                    "status": "unverified",
                    "snapshotVerified": False,
                    "preSnapshotValid": False,
                    "postSnapshotValid": False,
                    "missingPreFields": missing_pre_fields,
                    "missingPostFields": [],
                    "atmosphere": base,
                    "previousAtmosphere": None,
                    "reversible": False,
                    "studioApplied": False,
                    "luau": luau,
                }
            res = await bridge.execute_luau(luau, studio_id=sid, timeout=12.0)
            studio_applied = bool(isinstance(res, dict) and res.get("ok") is True)
            if studio_applied:
                try:
                    live_post = await bridge.execute_luau(build_read_atmosphere_luau(), studio_id=sid, timeout=8.0)
                    if isinstance(live_post, dict) and live_post.get("ok") is True and isinstance(live_post.get("atmosphere"), dict):
                        valid_post, miss_post = _validate_atmosphere_snapshot(
                            live_post["atmosphere"],
                            required_keys=_ATMOSPHERE_REQUIRED_KEYS,
                        )
                        if valid_post:
                            after_snapshot = dict(live_post["atmosphere"])
                            if "id" not in after_snapshot:
                                after_snapshot["id"] = str(base.get("id") or preset_id)
                            post_snapshot_valid = True
                        else:
                            missing_post_fields = list(miss_post)
                    else:
                        missing_post_fields = ["readback_not_ok"]
                except Exception as exc:
                    missing_post_fields = [f"readback_error:{type(exc).__name__}"]
    snapshot_verified = bool(pre_snapshot_valid and post_snapshot_valid)
    op_status = (
        ("committed" if snapshot_verified else "unverified")
        if studio_applied
        else "planned_offline"
    )
    reversible = bool(snapshot_verified and isinstance(prev_atmo, dict)) if studio_applied else (prev_atmo is not None)
    op_rec = {
        "opId": f"atmo_{uuid.uuid4().hex[:8]}",
        "projectId": pid,
        "presetId": str(base.get("id") or preset_id),
        "previousAtmosphere": prev_atmo,
        "atmosphere": base,
        "afterAtmosphere": after_snapshot,
        "studioApplied": studio_applied,
        "studioId": sid if studio_applied else "",
        "status": op_status,
        "reversible": reversible,
        "snapshotVerified": snapshot_verified,
        "preSnapshotValid": pre_snapshot_valid,
        "postSnapshotValid": post_snapshot_valid,
        "missingPreFields": missing_pre_fields,
        "missingPostFields": missing_post_fields,
        "undoDomain": "atmosphere",
        "createdAt": int(time.time()),
    }
    self._state["activeAtmosphere"] = after_snapshot if isinstance(after_snapshot, dict) else base
    self._state.setdefault("atmosphereHistory", []).append(op_rec)
    self._save()
    return {
        "ok": True,
        "undoDomain": "atmosphere",
        "opId": op_rec["opId"],
        "projectId": pid,
        "studioId": op_rec["studioId"],
        "status": op_status,
        "snapshotVerified": snapshot_verified,
        "missingPreFields": missing_pre_fields,
        "missingPostFields": missing_post_fields,
        "atmosphere": base,
        "previousAtmosphere": prev_atmo,
        "reversible": op_rec["reversible"],
        "studioApplied": studio_applied,
        "luau": luau,
    }


async def _map_engine_undo_atmosphere(
    self: MapEditorEngine,
    bridge: Any,
    op_id: str | None = None,
    *,
    project_id: str | None = None,
    check_commit_boundary: Any = None,
) -> dict[str, Any]:
    """Independently restore the latest Lighting/Atmosphere op with chain-tip, project, and conflict guards."""
    self._state = self._load()
    hist = self._state.setdefault("atmosphereHistory", [])
    req_pid = str(project_id or "").strip() if project_id is not None else None
    active_items = [item for item in hist if isinstance(item, dict) and item.get("status") != "undone"]
    if not active_items:
        return {"ok": False, "undoDomain": "atmosphere", "error": "没有可撤回的光照/氛围记录。"}

    target = None
    if op_id:
        for item in reversed(active_items):
            if item.get("opId") == op_id:
                target = item
                break
        if not target:
            return {"ok": False, "undoDomain": "atmosphere", "opId": op_id, "error": "没有可撤回的光照/氛围记录。"}
    else:
        if req_pid is not None:
            for item in reversed(active_items):
                if str(item.get("projectId") or "").strip() == req_pid:
                    target = item
                    break
            if not target:
                return {"ok": False, "undoDomain": "atmosphere", "status": "wrong_project", "error": "当前工程没有可撤回的光照/氛围记录。"}
        else:
            target = active_items[-1]

    target_pid = str(target.get("projectId") or "").strip()
    if req_pid is not None and (not req_pid or (target_pid and target_pid != req_pid)):
        return {
            "ok": False,
            "undoDomain": "atmosphere",
            "opId": target.get("opId"),
            "status": "wrong_project",
            "studioApplied": False,
            "error": "氛围记录不属于当前工程，拒绝跨工程撤销。",
        }
    if req_pid is not None and not target_pid and target.get("studioApplied"):
        # Legacy record created without projectId: allow ONLY when bound to a non-empty studioId
        # (re-verified strictly against live bridge below) and still at the active chain tip.
        if not str(target.get("studioId") or "").strip():
            return {
                "ok": False,
                "undoDomain": "atmosphere",
                "opId": target.get("opId"),
                "status": "wrong_project",
                "studioApplied": False,
                "error": "氛围记录缺少工程及 Studio 归属信息，拒绝自动撤销。",
            }

    # Chain-tip guard: scope to matching (studioId) or (projectId, studioId) active chain.
    target_sid = str(target.get("studioId") or "")
    same_chain = [
        item for item in active_items
        if str(item.get("studioId") or "") == target_sid
        and (not target_pid or not str(item.get("projectId") or "").strip() or str(item.get("projectId") or "").strip() == target_pid)
    ]
    if same_chain and same_chain[-1].get("opId") != target.get("opId"):
        return {
            "ok": False,
            "undoDomain": "atmosphere",
            "opId": target.get("opId"),
            "status": "stale_atmosphere_op",
            "studioApplied": False,
            "latestOpId": same_chain[-1].get("opId"),
            "error": "仅允许撤回最新一次氛围设置，禁止用旧记录覆盖后续调整。",
        }

    prev = target.get("previousAtmosphere")
    if target.get("studioApplied") and (
        target.get("status") == "unverified"
        or target.get("snapshotVerified") is False
        or target.get("preSnapshotValid") is False
        or target.get("postSnapshotValid") is False
    ):
        return {
            "ok": False,
            "undoDomain": "atmosphere",
            "opId": target["opId"],
            "status": "unverified",
            "studioApplied": False,
            "missingPreFields": list(target.get("missingPreFields") or []),
            "missingPostFields": list(target.get("missingPostFields") or []),
            "error": "光照应用前后快照不完整或未经实机核验，已禁止自动撤销以保护人工修改。",
        }
    if not isinstance(prev, dict):
        return {
            "ok": False,
            "undoDomain": "atmosphere",
            "opId": target["opId"],
            "status": "unverified",
            "studioApplied": False,
            "error": "缺少切换前的光照/氛围快照，无法独立恢复。",
        }
    if target.get("studioApplied"):
        valid_prev, missing_prev = _validate_atmosphere_snapshot(prev, required_keys=_ATMOSPHERE_REQUIRED_KEYS)
        if not valid_prev:
            return {
                "ok": False,
                "undoDomain": "atmosphere",
                "opId": target["opId"],
                "status": "unverified",
                "studioApplied": False,
                "missingFields": missing_prev,
                "error": f"切换前光照快照字段不完整（{', '.join(missing_prev)}），禁止用默认值补齐或覆盖实机。",
            }
    luau = build_apply_atmosphere_luau(prev)
    studio_applied = False
    if target.get("studioApplied"):
        if bridge is None:
            return {
                "ok": False,
                "undoDomain": "atmosphere",
                "opId": target["opId"],
                "studioApplied": False,
                "error": "Studio 未连接，无法恢复实机光照/氛围。",
            }
        sid, err = await self._require_studio(bridge, target_sid)
        if not sid:
            return {"ok": False, "undoDomain": "atmosphere", "opId": target["opId"], "studioApplied": False, "error": err}
        # Mandatory live conflict check: fail closed (unverified, 0 writes) if expected or live Lighting snapshot is incomplete.
        expected_after = target.get("afterAtmosphere")
        if not isinstance(expected_after, dict):
            return {
                "ok": False,
                "undoDomain": "atmosphere",
                "opId": target["opId"],
                "status": "unverified",
                "studioApplied": False,
                "error": "缺少生效后的实机光照快照，无法校验是否被人工修改，已停止撤销。",
            }
        valid_expected, missing_expected = _validate_atmosphere_snapshot(
            expected_after,
            required_keys=_ATMOSPHERE_REQUIRED_KEYS,
        )
        if not valid_expected:
            return {
                "ok": False,
                "undoDomain": "atmosphere",
                "opId": target["opId"],
                "status": "unverified",
                "studioApplied": False,
                "missingFields": missing_expected,
                "error": f"生效后光照快照字段不完整（{', '.join(missing_expected)}），已停止撤销以保护人工调整。",
            }
        required_keys = list(_ATMOSPHERE_REQUIRED_KEYS)
        try:
            live_res = await bridge.execute_luau(build_read_atmosphere_luau(), studio_id=sid, timeout=8.0)
        except Exception as exc:
            return {
                "ok": False,
                "undoDomain": "atmosphere",
                "opId": target["opId"],
                "status": "unverified",
                "studioApplied": False,
                "error": f"读取实机光照失败（{exc}），已停止撤销以保护人工调整，可稍后重试。",
            }
        if not isinstance(live_res, dict) or live_res.get("ok") is not True or not isinstance(live_res.get("atmosphere"), dict):
            return {
                "ok": False,
                "undoDomain": "atmosphere",
                "opId": target["opId"],
                "status": "unverified",
                "studioApplied": False,
                "error": str((live_res or {}).get("error") if isinstance(live_res, dict) else "实机光照回读失败") + "（已停止撤销以保护人工调整）",
            }
        valid_live, missing_live = _validate_atmosphere_snapshot(live_res["atmosphere"], required_keys=required_keys)
        if not valid_live:
            return {
                "ok": False,
                "undoDomain": "atmosphere",
                "opId": target["opId"],
                "status": "unverified",
                "studioApplied": False,
                "missingFields": missing_live,
                "error": f"实机光照回读字段不完整或无效（{', '.join(missing_live)}），已停止撤销以保护人工调整。",
            }
        drifted = _atmosphere_fields_match(expected_after, live_res["atmosphere"])
        if drifted:
            return {
                "ok": False,
                "undoDomain": "atmosphere",
                "opId": target["opId"],
                "status": "conflict",
                "studioApplied": False,
                "conflicts": [{"reason": "manual_edit", "fields": drifted}],
                "error": f"检测到实机光照已被手动修改（{', '.join(drifted)}），已阻止自动覆盖。",
            }
        abort = _invoke_commit_boundary(check_commit_boundary)
        if abort is not None:
            return {
                "ok": False,
                "undoDomain": "atmosphere",
                "opId": target["opId"],
                "status": str(abort.get("status") or "context_changed"),
                "studioApplied": False,
                "error": str(abort.get("error") or abort.get("summary") or "工程或上下文已变化，已阻止恢复氛围。"),
            }
        res = await bridge.execute_luau(luau, studio_id=sid, timeout=12.0)
        if not isinstance(res, dict) or res.get("ok") is not True:
            return {"ok": False, "undoDomain": "atmosphere", "opId": target["opId"], "studioApplied": False, "error": str((res or {}).get("error") or "实机光照恢复失败")}
        # Post-write readback confirmation
        try:
            post_res = await bridge.execute_luau(build_read_atmosphere_luau(), studio_id=sid, timeout=8.0)
        except Exception as exc:
            return {
                "ok": False,
                "undoDomain": "atmosphere",
                "opId": target["opId"],
                "status": "unverified",
                "studioApplied": True,
                "error": f"光照恢复已写入但回读确认失败（{exc}），请检查实机后重试。",
            }
        if not isinstance(post_res, dict) or post_res.get("ok") is not True or not isinstance(post_res.get("atmosphere"), dict):
            return {
                "ok": False,
                "undoDomain": "atmosphere",
                "opId": target["opId"],
                "status": "unverified",
                "studioApplied": True,
                "error": "光照恢复后未能完成实机回读确认，记录保持可重试。",
            }
        prev_required = [k for k in _ATMOSPHERE_REQUIRED_KEYS if k in prev]
        if prev_required:
            valid_post, missing_post = _validate_atmosphere_snapshot(post_res["atmosphere"], required_keys=prev_required)
            if not valid_post:
                return {
                    "ok": False,
                    "undoDomain": "atmosphere",
                    "opId": target["opId"],
                    "status": "unverified",
                    "studioApplied": True,
                    "missingFields": missing_post,
                    "error": f"光照恢复后回读字段不完整（{', '.join(missing_post)}）。",
                }
            post_drifted = _atmosphere_fields_match(prev, post_res["atmosphere"])
            if post_drifted:
                return {
                    "ok": False,
                    "undoDomain": "atmosphere",
                    "opId": target["opId"],
                    "status": "unverified",
                    "studioApplied": True,
                    "driftedFields": post_drifted,
                    "error": f"光照恢复后回读与目标快照不一致（{', '.join(post_drifted)}）。",
                }
        studio_applied = True
    target["status"] = "undone"
    target["undoneAt"] = int(time.time())
    self._state["activeAtmosphere"] = prev
    self._save()
    return {
        "ok": True,
        "undoDomain": "atmosphere",
        "opId": target["opId"],
        "status": "undone",
        "restoredAtmosphere": prev,
        "studioApplied": studio_applied,
    }


async def _map_engine_undo_batch_item(
    self: MapEditorEngine,
    bridge: Any,
    object_id: str,
    batch_id: str | None = None,
    *,
    force: bool = False,
    project_id: str | None = None,
    check_commit_boundary: Any = None,
) -> dict[str, Any]:
    """Undo a single object inside a batch while preserving all sibling and neighbor objects (C3/X04)."""
    if not isinstance(force, bool):
        return {
            "ok": False,
            "undoDomain": "objects",
            "status": "invalid_force_type",
            "error": "force 必须为严格布尔值。",
        }
    oid = str(object_id or "").strip()
    if not oid:
        return {"ok": False, "undoDomain": "objects", "status": "invalid_object_id", "error": "objectId required"}
    req_pid = str(project_id or "").strip() if project_id is not None else None
    async with self._undo_lock:
        self._state = self._load()
        target_batch = None
        for b in reversed(self._state.get("batches") or []):
            if batch_id and b.get("batchId") != batch_id:
                continue
            if oid in (b.get("objectIds") or []):
                target_batch = b
                break
        if not target_batch:
            return {"ok": False, "undoDomain": "objects", "status": "none", "objectId": oid, "error": f"未找到包含物件 {oid} 的批次记录。"}
        if req_pid is not None:
            batch_pid = _batch_project_id(target_batch)
            if not req_pid or not batch_pid or batch_pid != req_pid:
                return {
                    "ok": False,
                    "undoDomain": "objects",
                    "status": "wrong_project",
                    "batchId": target_batch["batchId"],
                    "objectId": oid,
                    "error": "批次不属于当前工程，拒绝跨工程撤销。",
                }
        already_removed = set(target_batch.get("removedIds") or [])
        if oid in already_removed or target_batch.get("status") == "undone":
            return {"ok": True, "undoDomain": "objects", "status": "already_undone", "batchId": target_batch["batchId"], "objectId": oid}
        sid, err = await self._require_studio(bridge, str(target_batch.get("studioId") or ""))
        if not sid:
            return {"ok": False, "undoDomain": "objects", "status": "wrong_studio", "batchId": target_batch["batchId"], "objectId": oid, "error": err}
        rb = await bridge.execute_luau(build_read_map_objects_luau([oid]), studio_id=sid, timeout=12.0)
        live_map = rb.get("objects") if isinstance(rb, dict) and rb.get("ok") is True else None
        if live_map == []:
            live_map = {}
        if not isinstance(live_map, dict):
            return {"ok": False, "undoDomain": "objects", "status": "unverified", "objectId": oid, "error": "未能读取目标物件，未执行单项撤销。"}
        live = live_map.get(oid)
        if not live:
            return {"ok": False, "undoDomain": "objects", "status": "already_missing", "batchId": target_batch["batchId"], "objectId": oid, "error": "目标物件在实机中已不存在。"}
        if live.get("locked") or oid in (self._state.get("lockedObjects") or {}):
            return {
                "ok": False,
                "undoDomain": "objects",
                "status": "conflict",
                "batchId": target_batch["batchId"],
                "objectId": oid,
                "conflicts": [{"objectId": oid, "reason": "locked", "name": live.get("name")}],
                "error": f"物件 {oid} 已锁定，已阻止单项撤销。",
            }
        orig = (target_batch.get("committedObjects") or {}).get(oid) or {}
        changed = [
            k for k in set(orig) | set(live)
            if k != "locked"
            and not (k == "assetVersionId" and k not in live)
            and orig.get(k) != live.get(k)
        ]
        if not orig or live.get("objectId") != oid or (changed and not force):
            return {
                "ok": False,
                "undoDomain": "objects",
                "status": "conflict",
                "batchId": target_batch["batchId"],
                "objectId": oid,
                "conflicts": [{"objectId": oid, "reason": "manual_edit", "fields": sorted(changed)}],
                "error": f"物件 {oid} 已被手动修改，已阻止单项撤销。",
            }
        abort = _invoke_commit_boundary(check_commit_boundary)
        if abort is not None:
            return {
                "ok": False,
                "undoDomain": "objects",
                "status": str(abort.get("status") or "context_changed"),
                "batchId": target_batch["batchId"],
                "objectId": oid,
                "error": str(abort.get("error") or abort.get("summary") or "工程或上下文已变化，已阻止单项撤销。"),
            }
        del_res = await bridge.execute_luau(build_delete_map_objects_luau([oid], {oid: live}), studio_id=sid, timeout=12.0)
        if not isinstance(del_res, dict) or del_res.get("ok") is not True:
            return {"ok": False, "undoDomain": "objects", "status": "delete_failed", "batchId": target_batch["batchId"], "objectId": oid, "error": "实机删除失败。"}
        removed = del_res.get("removed")
        if not isinstance(removed, list) or sorted(removed) != [oid]:
            return {"ok": False, "undoDomain": "objects", "status": "unverified", "batchId": target_batch["batchId"], "objectId": oid, "error": "实际删除清单与请求不符。"}
        after = await bridge.execute_luau(build_read_map_objects_luau([oid]), studio_id=sid, timeout=12.0)
        remaining_map = after.get("objects") if isinstance(after, dict) and after.get("ok") is True else None
        if remaining_map == []:
            remaining_map = {}
        if not isinstance(remaining_map, dict) or oid in remaining_map:
            return {"ok": False, "undoDomain": "objects", "status": "unverified", "batchId": target_batch["batchId"], "objectId": oid, "error": "无法确认目标物件已移除。"}
        self._state = self._load()
        target_batch = self._find_batch(target_batch["batchId"])
        if not target_batch:
            return {"ok": False, "undoDomain": "objects", "status": "unverified", "error": "地图记录已变动。"}
        rem_list = list(dict.fromkeys([*(target_batch.get("removedIds") or []), oid]))
        all_oids = list(target_batch.get("objectIds") or [])
        remaining_oids = [x for x in all_oids if x not in set(rem_list)]
        target_batch["removedIds"] = rem_list
        target_batch["status"] = "undone" if not remaining_oids else "partially_undone"
        if target_batch["status"] == "undone":
            target_batch["undoneAt"] = int(time.time())
        self._save()
        self._sync_creation_flow_lifecycle(removed_ids=[oid], batch_id=target_batch["batchId"])
        return {
            "ok": True,
            "undoDomain": "objects",
            "status": target_batch["status"],
            "batchId": target_batch["batchId"],
            "objectId": oid,
            "removedIds": [oid],
            "remainingObjectIds": remaining_oids,
            "neighborWrites": 0,
        }


def _map_engine_manage_layer(
    self: MapEditorEngine,
    layer_name: str,
    *,
    visible: bool | None = None,
    locked: bool | None = None,
) -> dict[str, Any]:
    lname = (layer_name or "default").strip() or "default"
    self._state = self._load()
    if lname not in self._state["layers"]:
        self._state["layers"].append(lname)
    settings = self._state.setdefault("layerSettings", {})
    entry = dict(settings.get(lname) or {"name": lname, "visible": True, "locked": False})
    if visible is not None:
        entry["visible"] = bool(visible)
    if locked is not None:
        entry["locked"] = bool(locked)
    settings[lname] = entry
    self._save()
    return {"ok": True, "layer": entry, "layers": list(self._state["layers"]), "layerSettings": settings}


async def _map_engine_undo_batches(
    self: MapEditorEngine,
    bridge: Any,
    *,
    batch_ids: list[str] | None = None,
    count: int = 1,
    skip_conflicts: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Undo multiple map batches in reverse chronological order and push them onto redoStack."""
    self._state = self._load()
    targets: list[str] = []
    if batch_ids:
        targets = [str(b) for b in batch_ids if str(b).strip()]
    else:
        n = max(1, min(20, int(count or 1)))
        for b in reversed(self._state.get("batches", [])):
            if b.get("status") != "undone":
                targets.append(str(b["batchId"]))
                if len(targets) >= n:
                    break
    if not targets:
        return {"ok": False, "status": "none", "error": "没有可批量撤回的记录。"}
    results = []
    undone_ids = []
    for bid in targets:
        if bridge is None:
            self._state = self._load()
            b = self._find_batch(bid)
            if b and b.get("status") != "undone":
                if b.get("studioId"):
                    res = {"ok": False, "status": "offline_disconnected", "batchId": bid, "error": "Studio 未连接，无法撤销已写入实机的批次。"}
                else:
                    b["status"] = "undone"
                    b["undoneAt"] = int(time.time())
                    self._state.setdefault("redoStack", []).append(bid)
                    self._save()
                    self._sync_creation_flow_lifecycle(removed_ids=list(b.get("objectIds") or []), batch_id=bid)
                    res = {"ok": True, "status": "undone", "batchId": bid, "offline": True}
            else:
                res = {"ok": False, "status": "none", "batchId": bid}
        else:
            res = await self.undo_last_batch(bridge, bid, skip_conflicts=skip_conflicts, force=force)
        results.append(res)
        if res.get("ok"):
            undone_ids.append(bid)
    return {
        "ok": len(undone_ids) > 0,
        "requestedCount": len(targets),
        "undoneIds": undone_ids,
        "results": results,
    }


async def _map_engine_redo_last_batch(self: MapEditorEngine, bridge: Any) -> dict[str, Any]:
    """Re-apply the most recently undone batch from redoStack."""
    self._state = self._load()
    stack = self._state.setdefault("redoStack", [])
    if not stack:
        return {"ok": False, "error": "没有可重做的已撤回批次。"}
    bid = stack[-1]
    b = self._find_batch(bid)
    if not b:
        stack.pop()
        self._save()
        return {"ok": False, "error": f"找不到批次 {bid}"}
    if b.get("frozenAssetDefs") and b.get("frozenInstances"):
        placements = _expand_placements(b["frozenAssetDefs"], b["frozenInstances"])
    elif b.get("frozenItems"):
        placements = json.loads(json.dumps(b["frozenItems"]))
    else:
        placements = []
        for oid, obj in (b.get("committedObjects") or {}).items():
            aid = obj.get("assetId") or "camp_tent"
            lib_asset = self.library.get_asset(aid) or {}
            pl = {
                "objectId": oid,
                "assetId": aid,
                "name": obj.get("name") or oid,
                "pos": obj.get("pos") or [0, 0, 0],
                "rotY": float(obj.get("rotY") or 0),
                "scale": float(obj.get("scale") or 1),
                "layer": obj.get("layer") or "default",
                "locked": bool(obj.get("locked", False)),
                "snapToGround": True,
                "footprint": list(lib_asset.get("footprint") or [4, 4, 4]),
                "color": lib_asset.get("color", "#cccccc"),
                "material": lib_asset.get("material", "SmoothPlastic"),
                "hasLight": bool(lib_asset.get("hasLight", False)),
                "lightColor": lib_asset.get("lightColor"),
                "lightBrightness": lib_asset.get("lightBrightness"),
                "lightRange": lib_asset.get("lightRange"),
            }
            if lib_asset.get("parts"):
                pl["parts"] = lib_asset["parts"]
            if lib_asset.get("proceduralType"):
                pl["proceduralType"] = lib_asset["proceduralType"]
            if lib_asset.get("vfxSockets"):
                pl["vfxSockets"] = lib_asset["vfxSockets"]
            placements.append(pl)
    # On partial undo, replay ONLY objects that were actually removed to prevent object_exists collisions
    if b.get("removedIds"):
        removed_set = {str(x) for x in b["removedIds"]}
        placements = [p for p in placements if str(p.get("objectId") or "") in removed_set]
    studio_applied = False
    if bridge is not None and placements:
        sid, err = await self._require_studio(bridge, str(b.get("studioId") or ""))
        if not sid:
            return {"ok": False, "batchId": bid, "error": err or "Studio 未连接或工程不匹配，未执行重做。", "studioApplied": False}
        res = await bridge.execute_luau(build_place_map_batch_luau(placements), studio_id=sid, timeout=15.0)
        studio_applied = bool(isinstance(res, dict) and res.get("ok") is True)
        if not studio_applied:
            return {"ok": False, "batchId": bid, "error": str((res or {}).get("error") or "实机重做失败"), "studioApplied": False}
        # Readback verification before popping redoStack
        oids = [str(p["objectId"]) for p in placements]
        rb = await bridge.execute_luau(build_read_map_objects_luau(oids), studio_id=sid, timeout=12.0)
        objs_map = rb.get("objects") if isinstance(rb, dict) and rb.get("ok") else None
        if objs_map == []:  # HttpService encodes an empty Lua table as an array.
            objs_map = {}
        if not isinstance(objs_map, dict) or any(oid not in objs_map for oid in oids):
            return {"ok": False, "batchId": bid, "status": "unverified", "error": "重做后实机回读未通过，已保留重做记录。", "studioApplied": False}
        committed = b.setdefault("committedObjects", {})
        for oid in oids:
            committed[oid] = objs_map[oid]
        restored_oids = list(oids)
    else:
        restored_oids = [str(p["objectId"]) for p in placements]
    stack.pop()
    b["status"] = "committed" if (bridge is None or studio_applied) else "undone"
    b.pop("undoneAt", None)
    b.pop("removedIds", None)
    b.pop("preservedConflicts", None)
    self._save()
    if restored_oids and (bridge is None or studio_applied):
        self._sync_creation_flow_lifecycle(restored_ids=restored_oids, batch_id=bid)
    if self.on_redo and (bridge is None or studio_applied):
        await self.on_redo({"ok": True, "batchId": bid, "status": "redone", "restoredIds": restored_oids})
    return {"ok": True, "batchId": bid, "status": "redone", "restoredCount": len(placements), "restoredIds": restored_oids, "studioApplied": studio_applied}


def _map_engine_handoff_context(self: MapEditorEngine, object_id: str) -> dict[str, Any]:
    """Export a map object's world transform & metadata for Modeling or VFX workbench handoff."""
    self._state = self._load()
    oid = (object_id or "").strip()
    for b in reversed(self._state.get("batches", [])):
        obj = (b.get("committedObjects") or {}).get(oid)
        if obj:
            return {
                "ok": True,
                "handoff": {
                    "objectId": oid,
                    "batchId": b.get("batchId"),
                    "studioId": b.get("studioId"),
                    "assetId": obj.get("assetId"),
                    "name": obj.get("name") or oid,
                    "pos": obj.get("pos") or [0, 0, 0],
                    "rotY": obj.get("rotY", 0),
                    "scale": obj.get("scale", 1),
                    "layer": obj.get("layer") or "default",
                    "locked": oid in self._state.get("lockedObjects", {}),
                },
            }
    return {"ok": False, "error": f"地图中未找到物件 {oid}"}


def _map_engine_inspect_terrain_region(
    self: MapEditorEngine,
    *,
    region: list[float] | None = None,
    project_id: str = "",
) -> dict[str, Any]:
    """Read-only terrain region summary from persisted brush history & bounds for Agent reasoning."""
    self._state = self._load()
    pid = str(project_id or "").strip()
    reg = [float(v) for v in region[:4]] if (isinstance(region, list) and len(region) == 4) else None
    if reg is not None:
        rx1, rz1, rx2, rz2 = min(reg[0], reg[2]), min(reg[1], reg[3]), max(reg[0], reg[2]), max(reg[1], reg[3])
    else:
        rx1 = rz1 = rx2 = rz2 = 0.0
    matching_ops: list[dict[str, Any]] = []
    materials: dict[str, int] = {}
    min_y: float | None = None
    max_y: float | None = None
    for t in self._state.get("terrainHistory") or []:
        if not isinstance(t, dict) or t.get("status") == "undone":
            continue
        if pid and str(t.get("projectId") or "") not in ("", pid):
            continue
        rmin, rmax = _terrain_rec_bounds(t)
        if reg is not None:
            if not (float(rmin[0]) < rx2 and rx1 < float(rmax[0]) and float(rmin[2]) < rz2 and rz1 < float(rmax[2])):
                continue
        mat = str(t.get("material") or "Grass")
        materials[mat] = materials.get(mat, 0) + 1
        min_y = float(rmin[1]) if min_y is None else min(min_y, float(rmin[1]))
        max_y = float(rmax[1]) if max_y is None else max(max_y, float(rmax[1]))
        matching_ops.append({
            "opId": t.get("opId"),
            "op": t.get("op"),
            "material": mat,
            "status": t.get("status"),
            "studioApplied": bool(t.get("studioApplied")),
            "reversible": bool(t.get("reversible")),
            "regionMin": rmin,
            "regionMax": rmax,
            "center": t.get("center"),
            "radius": t.get("radius"),
            "height": t.get("height"),
        })
    return {
        "ok": True,
        "region": [rx1, rz1, rx2, rz2] if reg is not None else None,
        "opCount": len(matching_ops),
        "ops": matching_ops,
        "materials": materials,
        "elevationRange": {"minY": min_y, "maxY": max_y} if min_y is not None and max_y is not None else None,
        "source": "persisted_terrain_history",
        "liveVoxelVerified": False,
    }


def _map_engine_find_buildable_areas(
    self: MapEditorEngine,
    *,
    center: list[float] | None = None,
    search_radius: float = 60.0,
    min_size: list[float] | None = None,
    avoid: list[dict[str, Any]] | None = None,
    limit: int = 5,
    step: float = 8.0,
) -> dict[str, Any]:
    """Deterministically rank clear buildable coordinates avoiding objects, locks, roads & keepouts."""
    self._state = self._load()
    cx = float(center[0]) if (isinstance(center, list) and len(center) >= 1) else 0.0
    cz = float(center[-1]) if (isinstance(center, list) and len(center) >= 2) else 0.0
    cy = float(center[1]) if (isinstance(center, list) and len(center) >= 3) else 0.0
    srad = max(8.0, min(300.0, float(search_radius or 60.0)))
    req_w = float(min_size[0]) if (isinstance(min_size, list) and len(min_size) >= 1) else 8.0
    req_d = float(min_size[-1]) if (isinstance(min_size, list) and len(min_size) >= 2) else req_w
    need_r = max(2.0, math.hypot(req_w, req_d) * 0.5)
    grid_step = max(4.0, min(32.0, float(step or 8.0)))
    max_n = max(1, min(20, int(limit or 5)))

    obstacles: list[tuple[float, float, float, str]] = []
    for oid, ko in (self._state.get("lockedObjects") or {}).items():
        pos = ko.get("pos") or [0.0, 0.0, 0.0]
        obstacles.append((float(pos[0]), float(pos[2]), float(ko.get("radius") or 6.0), f"locked:{oid}"))
    for b in self._state.get("batches") or []:
        if b.get("status") == "undone":
            continue
        for oid, obj in (b.get("committedObjects") or {}).items():
            pos = obj.get("pos") or [0.0, 0.0, 0.0]
            fp = obj.get("footprint") or [4.0, 4.0, 4.0]
            obstacles.append((float(pos[0]), float(pos[2]), max(float(fp[0]), float(fp[2])) * 0.5 + 2.0, f"obj:{oid}"))
    for idx, av in enumerate(avoid or []):
        if isinstance(av, dict) and isinstance(av.get("pos"), list) and len(av["pos"]) >= 2:
            obstacles.append((float(av["pos"][0]), float(av["pos"][-1]), float(av.get("radius") or 6.0), f"avoid:{idx}"))
    corridors = list(self._state.get("roadCorridors") or [])

    candidates: list[dict[str, Any]] = []
    steps_n = int(math.ceil(srad / grid_step))
    for ix in range(-steps_n, steps_n + 1):
        for iz in range(-steps_n, steps_n + 1):
            px = round(cx + ix * grid_step, 2)
            pz = round(cz + iz * grid_step, 2)
            dist_center = math.hypot(px - cx, pz - cz)
            if dist_center > srad:
                continue
            min_clear = float("inf")
            blocked = False
            for ox, oz, orad, _tag in obstacles:
                clr = math.hypot(px - ox, pz - oz) - (orad + need_r)
                if clr < 0.0:
                    blocked = True
                    break
                min_clear = min(min_clear, clr)
            if blocked:
                continue
            for cor in corridors:
                hw = float(cor.get("width") or 8.0) * 0.5
                clr = _dist_to_corridor_2d(px, pz, cor) - (hw + need_r)
                if clr < 0.0:
                    blocked = True
                    break
                min_clear = min(min_clear, clr)
            if blocked:
                continue
            eff_clear = 999.0 if not math.isfinite(min_clear) else round(min_clear, 2)
            score = round(max(0.0, 100.0 - dist_center * 0.6 + min(eff_clear, 30.0) * 0.8), 2)
            candidates.append({
                "pos": [px, cy, pz],
                "distanceFromCenter": round(dist_center, 2),
                "clearance": eff_clear,
                "score": score,
                "footprint": [req_w, req_d],
            })
    candidates.sort(key=lambda c: (-c["score"], c["distanceFromCenter"]))
    return {
        "ok": True,
        "center": [cx, cy, cz],
        "searchRadius": srad,
        "minSize": [req_w, req_d],
        "candidateCount": len(candidates),
        "areas": candidates[:max_n],
        "source": "persisted_map_state",
        "slopeVerified": False,
    }


def build_spatial_probe_luau(
    points: list[list[float]] | None = None,
    *,
    los_from: list[float] | None = None,
    los_to: list[float] | None = None,
    ray_top_y: float = 120.0,
    ray_depth: float = 260.0,
    clearance_height: float = 8.0,
    exclude_object_ids: list[str] | None = None,
) -> str:
    """Real Roblox workspace:Raycast probe for ground height, surface normal, slope, clearance & LOS occlusion."""
    spec_json = json.dumps(
        {
            "points": [[float(c) for c in pt[:3]] for pt in (points or []) if isinstance(pt, (list, tuple)) and len(pt) >= 2],
            "losFrom": [float(c) for c in los_from[:3]] if (isinstance(los_from, (list, tuple)) and len(los_from) == 3) else None,
            "losTo": [float(c) for c in los_to[:3]] if (isinstance(los_to, (list, tuple)) and len(los_to) == 3) else None,
            "rayTopY": float(ray_top_y),
            "rayDepth": float(ray_depth),
            "clearanceHeight": float(clearance_height),
            "excludeObjectIds": [str(x) for x in (exclude_object_ids or []) if str(x)],
        },
        separators=(",", ":"),
    )
    return (
        'local HttpService = game:GetService("HttpService")\n'
        'local ws = workspace\n'
        f'local spec = HttpService:JSONDecode({json.dumps(spec_json)})\n'
        'local rp = RaycastParams.new()\n'
        'rp.FilterType = Enum.RaycastFilterType.Exclude\n'
        'local excludes = {}\n'
        'local exclSet = {}\n'
        'for _, oid in ipairs(spec.excludeObjectIds or {}) do exclSet[tostring(oid)] = true end\n'
        'if next(exclSet) ~= nil then\n'
        '  for _, d in ipairs(ws:GetDescendants()) do\n'
        '    local attr = d:GetAttribute("GameCraftObjectId")\n'
        '    if attr and exclSet[tostring(attr)] then table.insert(excludes, d) end\n'
        '  end\n'
        'end\n'
        'rp.FilterDescendantsInstances = excludes\n'
        'local function round2(n) return math.floor((tonumber(n) or 0) * 100 + 0.5) / 100 end\n'
        'local samples = {}\n'
        'for _, pt in ipairs(spec.points or {}) do\n'
        '  local px = tonumber(pt[1]) or 0\n'
        '  local py = (#pt >= 3 and tonumber(pt[2])) or 0\n'
        '  local pz = (#pt >= 3 and tonumber(pt[3])) or (tonumber(pt[2]) or 0)\n'
        '  local origin = Vector3.new(px, py + (tonumber(spec.rayTopY) or 120), pz)\n'
        '  local dir = Vector3.new(0, -(tonumber(spec.rayDepth) or 260), 0)\n'
        '  local hit = ws:Raycast(origin, dir, rp)\n'
        '  if hit then\n'
        '    local ny = math.clamp(hit.Normal.Y, -1, 1)\n'
        '    local slopeDeg = round2(math.deg(math.acos(ny)))\n'
        '    local inst = hit.Instance\n'
        '    local instName = inst and inst.Name or ""\n'
        '    local isTerrain = inst and inst:IsA("Terrain") or false\n'
        '    local hitOid = ""\n'
        '    local cur = inst\n'
        '    while cur and cur ~= ws do\n'
        '      local g = cur:GetAttribute("GameCraftObjectId")\n'
        '      if g and tostring(g) ~= "" then hitOid = tostring(g); break end\n'
        '      cur = cur.Parent\n'
        '    end\n'
        '    local occluded = (hitOid ~= "")\n'
        '    local clrH = tonumber(spec.clearanceHeight) or 8\n'
        '    local upHit = ws:Raycast(hit.Position + Vector3.new(0, 0.25, 0), Vector3.new(0, clrH, 0), rp)\n'
        '    local overheadBlocked = (upHit ~= nil)\n'
        '    table.insert(samples, {\n'
        '      x = round2(px), y = round2(hit.Position.Y), z = round2(pz),\n'
        '      hit = true,\n'
        '      surfaceNormal = {round2(hit.Normal.X), round2(hit.Normal.Y), round2(hit.Normal.Z)},\n'
        '      slopeDeg = slopeDeg,\n'
        '      material = tostring(hit.Material.Name),\n'
        '      hitName = instName,\n'
        '      hitObjectId = hitOid,\n'
        '      isTerrain = isTerrain,\n'
        '      occluded = occluded,\n'
        '      overheadBlocked = overheadBlocked,\n'
        '    })\n'
        '  else\n'
        '    table.insert(samples, {x = round2(px), y = round2(py), z = round2(pz), hit = false, slopeDeg = 0, occluded = false, overheadBlocked = false})\n'
        '  end\n'
        'end\n'
        'local los = nil\n'
        'if type(spec.losFrom) == "table" and type(spec.losTo) == "table" then\n'
        '  local a = Vector3.new(spec.losFrom[1], spec.losFrom[2], spec.losFrom[3])\n'
        '  local b = Vector3.new(spec.losTo[1], spec.losTo[2], spec.losTo[3])\n'
        '  local delta = b - a\n'
        '  local hit = ws:Raycast(a, delta, rp)\n'
        '  if hit then\n'
        '    local hitOid = ""\n'
        '    local cur = hit.Instance\n'
        '    while cur and cur ~= ws do\n'
        '      local g = cur:GetAttribute("GameCraftObjectId")\n'
        '      if g and tostring(g) ~= "" then hitOid = tostring(g); break end\n'
        '      cur = cur.Parent\n'
        '    end\n'
        '    los = {occluded = true, hitName = hit.Instance and hit.Instance.Name or "", hitObjectId = hitOid, hitPos = {round2(hit.Position.X), round2(hit.Position.Y), round2(hit.Position.Z)}, distance = round2((hit.Position - a).Magnitude)}\n'
        '  else\n'
        '    los = {occluded = false, distance = round2(delta.Magnitude)}\n'
        '  end\n'
        'end\n'
        'return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = true, samples = samples, los = los}) .. "@@END_GAS_JSON@@"\n'
    )


async def _map_engine_probe_spatial_points(
    self: MapEditorEngine,
    bridge: Any,
    *,
    points: list[list[float]] | None = None,
    los_from: list[float] | None = None,
    los_to: list[float] | None = None,
    clearance_height: float = 8.0,
    exclude_object_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Execute real live-Studio Raycast spatial probe (ground Y, normal, slope, overhead, LOS occlusion)."""
    if bridge is None:
        return {
            "ok": False,
            "error": "studio_disconnected",
            "slopeVerified": False,
            "samples": [],
            "los": None,
        }
    sid, err = await self._require_studio(bridge, "")
    if not sid:
        return {
            "ok": False,
            "error": err or "studio_unavailable",
            "slopeVerified": False,
            "samples": [],
            "los": None,
        }
    luau = build_spatial_probe_luau(
        points,
        los_from=los_from,
        los_to=los_to,
        clearance_height=clearance_height,
        exclude_object_ids=exclude_object_ids,
    )
    res = await bridge.execute_luau(luau, studio_id=sid, timeout=10.0)
    if not isinstance(res, dict) or res.get("ok") is not True:
        return {
            "ok": False,
            "error": str((res or {}).get("error") or "spatial_probe_failed"),
            "slopeVerified": False,
            "samples": [],
            "los": None,
        }
    samples = list(res.get("samples") or [])
    return {
        "ok": True,
        "studioId": sid,
        "slopeVerified": True,
        "samples": samples,
        "los": res.get("los"),
        "source": "live_studio_raycast",
    }


async def _map_engine_find_buildable_areas_live(
    self: MapEditorEngine,
    bridge: Any = None,
    *,
    center: list[float] | None = None,
    search_radius: float = 60.0,
    min_size: list[float] | None = None,
    avoid: list[dict[str, Any]] | None = None,
    limit: int = 5,
    step: float = 8.0,
    max_slope: float = 15.0,
) -> dict[str, Any]:
    """Find buildable areas, upgrading to real Studio Raycast slope/occlusion verification when connected."""
    base = self.find_buildable_areas(
        center=center,
        search_radius=search_radius,
        min_size=min_size,
        avoid=avoid,
        limit=max(limit * 3, 12),
        step=step,
    )
    if not base.get("ok") or bridge is None:
        return {
            **base,
            "areas": list(base.get("areas") or [])[: max(1, min(20, int(limit or 5)))],
        }
    candidates = list(base.get("areas") or [])
    if not candidates:
        return {**base, "slopeVerified": False}
    probe = await self.probe_spatial_points(
        bridge,
        points=[c["pos"] for c in candidates],
        clearance_height=8.0,
    )
    if not probe.get("ok"):
        return {
            **base,
            "areas": candidates[: max(1, min(20, int(limit or 5)))],
            "probeError": probe.get("error"),
        }
    verified_areas: list[dict[str, Any]] = []
    rejected_slope = 0
    rejected_occluded = 0
    for cand, smp in zip(candidates, probe.get("samples") or []):
        slope_deg = float(smp.get("slopeDeg") or 0.0)
        if smp.get("occluded") or smp.get("overheadBlocked"):
            rejected_occluded += 1
            continue
        if smp.get("hit") and slope_deg > float(max_slope):
            rejected_slope += 1
            continue
        updated = dict(cand)
        if smp.get("hit"):
            updated["pos"] = [float(smp["x"]), float(smp["y"]), float(smp["z"])]
            updated["surfaceNormal"] = list(smp.get("surfaceNormal") or [0.0, 1.0, 0.0])
            updated["slopeDeg"] = slope_deg
            updated["material"] = str(smp.get("material") or "")
            updated["hitName"] = str(smp.get("hitName") or "")
        updated["occluded"] = bool(smp.get("occluded"))
        updated["overheadBlocked"] = bool(smp.get("overheadBlocked"))
        verified_areas.append(updated)
    max_n = max(1, min(20, int(limit or 5)))
    return {
        "ok": True,
        "studioId": probe.get("studioId", ""),
        "center": base["center"],
        "searchRadius": base["searchRadius"],
        "minSize": base["minSize"],
        "maxSlope": float(max_slope),
        "candidateCount": len(verified_areas),
        "rejectedBySlope": rejected_slope,
        "rejectedByOcclusion": rejected_occluded,
        "areas": verified_areas[:max_n],
        "source": "live_studio_raycast",
        "slopeVerified": True,
    }


MapEditorEngine.get_catalog = _map_engine_get_catalog
MapEditorEngine.inspect_terrain_region = _map_engine_inspect_terrain_region
MapEditorEngine.find_buildable_areas = _map_engine_find_buildable_areas
MapEditorEngine.probe_spatial_points = _map_engine_probe_spatial_points
MapEditorEngine.find_buildable_areas_live = _map_engine_find_buildable_areas_live
MapEditorEngine.sculpt_terrain = _map_engine_sculpt_terrain
MapEditorEngine.undo_terrain_op = _map_engine_undo_terrain
MapEditorEngine.validate_spatial_layout = _map_engine_validate_spatial_layout
MapEditorEngine.apply_atmosphere_preset = _map_engine_apply_atmosphere_preset
MapEditorEngine.undo_atmosphere_op = _map_engine_undo_atmosphere
MapEditorEngine.undo_batch_item = _map_engine_undo_batch_item
MapEditorEngine.manage_layer = _map_engine_manage_layer
MapEditorEngine.undo_batches = _map_engine_undo_batches
MapEditorEngine.redo_last_batch = _map_engine_redo_last_batch
MapEditorEngine.handoff_object_context = _map_engine_handoff_context
