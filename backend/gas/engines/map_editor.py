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
        return {"version": 1, "customAssets": [], "presets": []}

    def _save(self) -> None:
        _atomic_write_json(self.path, self._state)

    def all_assets(self) -> list[dict[str, Any]]:
        return [dict(a) for a in BUILTIN_MAP_ASSETS] + [dict(a) for a in self._state["customAssets"]]

    def get_asset(self, asset_id: str) -> dict[str, Any] | None:
        aid = (asset_id or "").strip()
        for a in self.all_assets():
            if a.get("assetId") == aid:
                return a
        return None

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
        """Register or deduplicate (by assetId, sha256, or cloudAssetId) a local/Open Cloud/workbench asset."""
        sha = str(asset.get("sha256") or "").strip().lower()
        cloud_id = str(asset.get("cloudAssetId") or "").strip()
        requested_aid = str(asset.get("assetId") or "").strip()
        for existing in self._state["customAssets"]:
            if sha and str(existing.get("sha256") or "").lower() == sha:
                return {"ok": True, "deduplicated": True, "asset": dict(existing)}
            if cloud_id and str(existing.get("cloudAssetId") or "") == cloud_id:
                return {"ok": True, "deduplicated": True, "asset": dict(existing)}
        aid = requested_aid or f"asset_{uuid.uuid4().hex[:10]}"
        now = int(time.time())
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
        if requested_aid:
            for idx, existing in enumerate(self._state["customAssets"]):
                if str(existing.get("assetId") or "").strip() == requested_aid:
                    entry["createdAt"] = existing.get("createdAt", now)
                    entry["updatedAt"] = now
                    self._state["customAssets"][idx] = entry
                    self._save()
                    return {"ok": True, "deduplicated": True, "updated": True, "asset": dict(entry)}
        self._state["customAssets"].append(entry)
        self._save()
        return {"ok": True, "deduplicated": False, "asset": dict(entry)}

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


def build_place_map_batch_luau(placements: list[dict[str, Any]], container_name: str = "__GAS_MAP_WORLD__") -> str:
    """Create a batch of map objects with stable GameCraftObjectId, Layer, AssetId, snap-to-ground, and optional Light."""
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
local items = HttpService:JSONDecode({json.dumps(json.dumps(placements))})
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
    mdl:SetAttribute("GameCraftLayer", layerName)
    mdl:SetAttribute("GameCraftLocked", it.locked == true)
    mdl.Parent = layerFolder

    local body = Instance.new("Part")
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
    """Use the same parameter names and defaults for HTTP and tool requests."""
    assets = payload.get("assetIds") or [payload.get("assetId") or "camp_pine_tree"]
    return dict(region=list(payload.get("region") or payload.get("bounds") or []),
                asset_ids=["camp_pine_tree" if a == "camp_pine" else a for a in assets],
                max_items=int(payload.get("maxItems", payload.get("count", 60))),
                density=float(payload.get("density", 0.012)), min_spacing=float(payload.get("minSpacing", 6)),
                seed=int(payload.get("seed", 42)), layer=str(payload.get("layer") or "foliage"),
                extra_keepouts=payload.get("extraKeepouts"))


async def scatter_request(editor, payload, *, apply=False, bridge=None):
    """Reject malformed workbench and agent inputs before accessing Studio."""
    try:
        assets = payload.get("assetIds")
        if assets is not None and (not isinstance(assets, list) or not assets):
            raise ValueError
        for field in ("maxItems", "count", "seed"):
            if field in payload and (isinstance(payload[field], bool)
                    or int(payload[field]) != float(payload[field])):
                raise ValueError
        args = scatter_arguments(payload)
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
    if apply:
        if "expectedPlacements" in payload:
            preview = editor.estimate_scatter(**args)
            if not preview.get("placements") or preview["placements"] != payload["expectedPlacements"]:
                return {"ok": False, "error": "落点已变化，请重新预览后再写入。"}
        return await editor.scatter_region(bridge, project_id=str(payload.get("projectId") or ""), **args)
    return editor.estimate_scatter(**args)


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
                found[oid] = {{
                    objectId = oid,
                    fingerprint = fingerprint(d),
                    tree = d:FindFirstChild("Trunk") ~= nil and d:FindFirstChild("Crown") ~= nil,
                    glowing = d:FindFirstChild("Glow") ~= nil,
                    assetId = tostring(d:GetAttribute("GameCraftAssetId") or ""),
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
        self.library = AssetLibraryStore(self.data_dir)
        self._state = self._load()

    def _load(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k, v in (("lockedObjects", {}), ("layers", ["default", "structures", "lighting", "foliage", "props"]), ("groups", {}), ("roadCorridors", []), ("batches", [])):
                        raw.setdefault(k, v)
                    return raw
            except Exception:
                pass
        return {"version": 1, "lockedObjects": {}, "layers": ["default", "structures", "lighting", "foliage", "props"], "groups": {}, "roadCorridors": [], "batches": []}

    def _save(self) -> None:
        self._state["batches"] = self._state["batches"][-self.max_batches:]
        _atomic_write_json(self.path, self._state)

    def snapshot_state(self) -> dict[str, Any]:
        self._state = self._load()
        return {"layers": list(self._state["layers"]), "lockedObjects": dict(self._state["lockedObjects"]), "groups": dict(self._state["groups"]), "roadCorridors": list(self._state["roadCorridors"]), "batches": list(reversed(self._state["batches"][-20:])), "presetCount": len(self.library.list_presets()), "assetCount": len(self.library.all_assets())}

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

    def estimate_scatter(self, *, region: list[float], asset_ids: list[str], density: float = 0.012, min_spacing: float = 6.0, seed: int = 42, max_items: int = 60, layer: str = "foliage", extra_keepouts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        self._state = self._load()
        if not 1 <= max_items <= 500 or not math.isfinite(density) or density <= 0 or not math.isfinite(min_spacing) or min_spacing < 0:
            return {"ok": False, "error": "请使用有效的密度、间距及 1 到 500 的数量。"}
        if len(region) != 4 or not all(isinstance(n, (float, int)) and math.isfinite(n) for n in region):
            return {"ok": False, "error": "region must be [x1, z1, x2, z2]"}
        x1, z1, x2, z2 = min(region[0], region[2]), min(region[1], region[3]), max(region[0], region[2]), max(region[1], region[3])
        area = max(0.0, (x2 - x1) * (z2 - z1))
        if not math.isfinite(area * max(0.0005, density)) or area == 0:
            return {"ok": False, "error": "布置范围无效，请调整区域或密度。"}
        assets = [a for aid in asset_ids if (a := self.library.get_asset(aid)) is not None]
        if not assets or len(assets) != len(asset_ids):
            return {"ok": False, "error": "部分资产不存在，请重新选择。"}
        target_n = min(max_items, max(1, int(round(area * max(0.0005, float(density))))))
        rng = random.Random(int(seed))
        keepouts = list(self._state["lockedObjects"].values()) + list(extra_keepouts or [])
        corridors = list(self._state["roadCorridors"])
        placed, skipped_locked, skipped_road = [], 0, 0
        for _ in range(target_n * 24):
            if len(placed) >= target_n:
                break
            px, pz = round(rng.uniform(x1, x2), 2), round(rng.uniform(z1, z2), 2)
            asset = assets[rng.randrange(len(assets))]
            fp = asset.get("footprint") or [4.0, 4.0, 4.0]
            arad = max(float(fp[0]), float(fp[2])) * 0.5
            if any(math.hypot(px - float((ko.get("pos") or [0, 0, 0])[0]), pz - float((ko.get("pos") or [0, 0, 0])[2])) < (float(ko.get("radius") or 6.0) + arad) for ko in keepouts):
                skipped_locked += 1
                continue
            if any(_dist_to_corridor_2d(px, pz, cor) < (float(cor.get("width") or 8.0) * 0.5 + arad) for cor in corridors):
                skipped_road += 1
                continue
            if any(math.hypot(px - it["pos"][0], pz - it["pos"][2]) < float(min_spacing) for it in placed):
                continue
            idx = len(placed) + 1
            placed.append({
                "objectId": f"gc_map_{seed}_{idx:03d}", "assetId": asset["assetId"], "name": f"{asset['name']}_{idx:02d}",
                "pos": [px, 0.0, pz], "rotY": round(rng.uniform(0.0, 360.0), 1), "scale": round(rng.uniform(0.88, 1.16), 3),
                "layer": layer, "locked": False, "snapToGround": True, "footprint": list(fp),
                "triangles": int(asset.get("triangles") or 120), "color": asset.get("color", "#274c37"),
                "material": asset.get("material", "Grass"), "hasLight": bool(asset.get("hasLight", False)),
                "lightColor": asset.get("lightColor"), "lightBrightness": asset.get("lightBrightness"), "lightRange": asset.get("lightRange"),
            })
        total_tris = sum(int(it["triangles"]) for it in placed)
        tier = "low" if total_tris <= 8000 else ("medium" if total_tris <= 25000 else "high")
        return {"ok": True, "seed": int(seed), "region": [x1, z1, x2, z2], "estimatedCount": len(placed), "estimatedTriangles": total_tris, "performanceTier": tier, "skippedByLocked": skipped_locked, "skippedByRoad": skipped_road, "placements": placed}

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
        if not isinstance(objs_map, dict):
            return {"ok": False, "status": "unverified", "error": "实机回读未完成，可能已经写入，请先核对现场。"}
        missing = []
        for oid in oids:
            live, item = objs_map.get(oid), planned[oid]
            if not isinstance(live, dict) or live.get("objectId") != oid or live.get("assetId") != item["assetId"]:
                missing.append(oid)
            elif kind == "forest" and (not live.get("tree") or (item["treeStyle"] == "C" and not live.get("glowing"))
                    or not live.get("fingerprint") or live.get("layer") != "foliage"
                    or len(live.get("pos") or []) != 3
                    or any(abs(live["pos"][i] - item["pos"][i]) > 0.1 for i in (0, 2))):
                missing.append(oid)
        if missing:
            return {"ok": False, "status": "unverified", "error": f"有 {len(missing)} 个物件未通过回读，请检查实机，暂勿重复提交。", "missingObjectIds": missing}
        batch = {
            "batchId": f"maptx_{uuid.uuid4().hex[:10]}",
            "studioId": sid,
            "kind": kind,
            "label": label,
            "status": "committed",
            "objectIds": oids,
            "committedObjects": {oid: objs_map[oid] for oid in oids},
            "meta": dict(meta or {}),
            "createdAt": int(time.time()),
        }
        self._state = self._load()
        self._state["batches"].append(batch)
        self._save()
        return {"ok": True, "batchId": batch["batchId"], "count": len(oids), "blocked": len(planned) - len(oids), "objects": [objs_map[oid] for oid in oids], "batch": batch}

    async def place_asset(self, bridge: Any, *, studio_id: str = "", asset_id: str, pos: list[float], rot_y: float = 0.0, scale: float = 1.0, layer: str = "default", locked: bool = False, snap_to_ground: bool = True, name: str = "") -> dict[str, Any]:
        asset = self.library.get_asset(asset_id)
        if not asset:
            return {"ok": False, "error": f"Asset not found in library: {asset_id}"}
        oid = f"gc_map_{uuid.uuid4().hex[:10]}"
        item = {
            "objectId": oid, "assetId": asset["assetId"], "name": name or asset["name"],
            "pos": [float(pos[0]), float(pos[1]), float(pos[2])], "rotY": float(rot_y), "scale": float(scale),
            "layer": layer, "locked": bool(locked), "snapToGround": bool(snap_to_ground),
            "footprint": list(asset.get("footprint") or [4, 4, 4]), "color": asset.get("color", "#cccccc"),
            "material": asset.get("material", "SmoothPlastic"), "hasLight": bool(asset.get("hasLight", False)),
            "lightColor": asset.get("lightColor"), "lightBrightness": asset.get("lightBrightness"), "lightRange": asset.get("lightRange"),
        }
        out = await self._execute_batch(bridge, studio_id=studio_id, placements=[item], kind="place_asset", label=f"放置 {item['name']}")
        if out.get("ok") and locked:
            fp = item["footprint"]
            self.register_locked_object(oid, pos=out["objects"][0]["pos"], radius=max(float(fp[0]), float(fp[2])) * 0.5 * float(scale), name=item["name"])
        return out

    async def plant_forest(self, bridge, *, studio_id, option, proposal_id, project_id, denser=False, context_ok, before_write=None):
        from .forest import REGION
        async with self._undo_lock:
            state = self._load()
            prior = [b for b in state["batches"] if b["studioId"] == studio_id and b["status"] != "undone"]
            if any(b["meta"].get("proposalId") == proposal_id for b in prior):
                return {"ok": False, "error": "这批树木已经种植过。"}
            avoid = [dict(pos=obj["pos"], radius=3.5) for batch in prior
                     for obj in batch["committedObjects"].values() if obj.get("pos")]
            seed = int(uuid.uuid4().hex[:7], 16)
            plan = self.estimate_scatter(
                region=REGION, asset_ids=["camp_pine_tree"], seed=seed, extra_keepouts=avoid,
                max_items=10 if denser else option["treeCount"], min_spacing=6 if denser else option["spacing"])
            if not plan.get("placements"):
                return {"ok": False, "error": plan.get("error") or "没有可用种植空间，请检查锁定区和道路。"}
            for item in plan["placements"]:
                item.update(treeStyle=option["key"], color=option["swatches"][1])
            if not context_ok():
                return {"ok": False, "error": "项目或会话已切换。"}
            return await self._execute_batch(bridge, studio_id=studio_id, placements=plan["placements"],
                kind="forest", label=option["title"], meta=dict(proposalId=proposal_id, projectId=project_id,
                seed=seed, region=REGION, choice=option["key"]), context_ok=context_ok, before_write=before_write)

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
            placements.append({
                "objectId": f"gc_pre_{uuid.uuid4().hex[:8]}_{idx}", "assetId": asset["assetId"], "name": it.get("name") or asset["name"],
                "pos": [round(ax + ox * ca - oz * sa, 2), round(ay + oy, 2), round(az + ox * sa + oz * ca, 2)],
                "rotY": round((float(it.get("rotY") or 0.0) + float(rot_y)) % 360.0, 2), "scale": float(it.get("scale") or 1.0),
                "layer": str(it.get("layer") or "default"), "locked": False, "snapToGround": bool(snap_to_ground),
                "footprint": list(asset.get("footprint") or [4, 4, 4]), "color": asset.get("color", "#cccccc"),
                "material": asset.get("material", "SmoothPlastic"), "hasLight": bool(asset.get("hasLight", False)),
                "lightColor": asset.get("lightColor"), "lightBrightness": asset.get("lightBrightness"), "lightRange": asset.get("lightRange"),
            })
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
            changed = [k for k in set(orig) | set(live) if k != "locked" and orig.get(k) != live.get(k)]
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
        batch["undoneAt"] = int(time.time())
        self._save()
        return {"ok": True, "status": batch["status"], "batchId": batch["batchId"], "removedIds": removable, "preservedConflicts": conflicts}
