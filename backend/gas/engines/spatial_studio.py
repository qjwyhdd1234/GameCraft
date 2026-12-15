"""Visual-to-3D Spatial Grounding engine for Roblox Studio.

Combines:
1. Atomic camera metadata capture (Camera.CFrame, FOV, ViewportSize) + 2D screen-space
   bounding-box projection of visible scene models/objects.
2. Exact 3D ray reconstruction from normalized screenshot click (u, v) or drag-box
   [u1, v1, u2, v2] — immune to later Studio camera movement.
3. Live Roblox Studio Raycast + nearby bounds + full descendant parts tree extraction.
4. High-contrast annotated overview + 2.5x zoomed local crop via Pillow for VLM grounding.
"""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
import re
import shutil
from typing import Any
import uuid

from PIL import Image, ImageDraw

from ..config import SNAPSHOTS_DIR
from .studio_bridge import StudioBridge
from .visual_parser import (
    build_hybrid_studio_regions,
    refine_regions_with_contours,
    render_four_view_inspection_sheet,
    render_motion_strip_and_animated_preview,
    segment_object_at_point,
)


# ---------------------------------------------------------------------------
# Pure Math: Exact Roblox Camera Ray Reconstruction & Projection (< 1e-6 err)
# ---------------------------------------------------------------------------

def _vec_add(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _vec_sub(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _vec_scale(v: tuple[float, float, float], s: float) -> tuple[float, float, float]:
    return (v[0] * s, v[1] * s, v[2] * s)


def _vec_dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _vec_norm(v: tuple[float, float, float]) -> tuple[float, float, float]:
    length = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if length <= 1e-12:
        return (0.0, 0.0, -1.0)
    return (v[0] / length, v[1] / length, v[2] / length)


def ray_from_camera_uv(camera: dict[str, Any], u: float, v: float) -> tuple[list[float], list[float]]:
    """Reconstruct exact world-space (origin, unit_direction) matching Roblox Camera:ViewportPointToRay.

    Args:
        camera: dict with keys pos [x,y,z], right [x,y,z], up [x,y,z], look [x,y,z],
                fov (vertical degrees), viewportWidth, viewportHeight.
        u: normalized horizontal pixel coord in [0, 1] (left -> right).
        v: normalized vertical pixel coord in [0, 1] (top -> bottom).
    """
    pos = tuple(float(x) for x in camera["pos"])
    right = tuple(float(x) for x in camera["right"])
    up = tuple(float(x) for x in camera["up"])
    look = tuple(float(x) for x in camera["look"])
    fov_deg = float(camera.get("fov") or 70.0)
    vw = max(1.0, float(camera.get("viewportWidth") or 1280.0))
    vh = max(1.0, float(camera.get("viewportHeight") or 720.0))
    aspect = vw / vh

    tan_half_y = math.tan(math.radians(fov_deg) * 0.5)
    tan_half_x = tan_half_y * aspect
    ndc_x = (2.0 * float(u)) - 1.0
    ndc_y = 1.0 - (2.0 * float(v))

    direction = _vec_add(
        look,
        _vec_add(
            _vec_scale(right, ndc_x * tan_half_x),
            _vec_scale(up, ndc_y * tan_half_y),
        ),
    )
    unit_dir = _vec_norm(direction)
    return [round(pos[0], 5), round(pos[1], 5), round(pos[2], 5)], [
        round(unit_dir[0], 6),
        round(unit_dir[1], 6),
        round(unit_dir[2], 6),
    ]


def project_world_to_uv(camera: dict[str, Any], world_pos: list[float]) -> tuple[float, float, float] | None:
    """Project a 3D world point back to (u, v, depth) using saved Roblox camera basis."""
    pos = tuple(float(x) for x in camera["pos"])
    right = tuple(float(x) for x in camera["right"])
    up = tuple(float(x) for x in camera["up"])
    look = tuple(float(x) for x in camera["look"])
    fov_deg = float(camera.get("fov") or 70.0)
    vw = max(1.0, float(camera.get("viewportWidth") or 1280.0))
    vh = max(1.0, float(camera.get("viewportHeight") or 720.0))
    aspect = vw / vh

    rel = _vec_sub((float(world_pos[0]), float(world_pos[1]), float(world_pos[2])), pos)
    depth = _vec_dot(rel, look)
    if depth <= 1e-4:
        return None
    tan_half_y = math.tan(math.radians(fov_deg) * 0.5)
    tan_half_x = tan_half_y * aspect
    x = _vec_dot(rel, right)
    y = _vec_dot(rel, up)
    u = 0.5 * (1.0 + x / (depth * tan_half_x))
    v = 0.5 * (1.0 - y / (depth * tan_half_y))
    return (u, v, depth)


def sample_rays_for_pick(
    camera: dict[str, Any], u: float, v: float, box: list[float] | None = None
) -> list[dict[str, Any]]:
    """Generate center ray + 3x3 sample rays when a drag-box [u1, v1, u2, v2] is provided."""
    rays: list[dict[str, Any]] = []
    origin, direction = ray_from_camera_uv(camera, u, v)
    rays.append({"tag": "center", "u": round(u, 4), "v": round(v, 4), "origin": origin, "dir": direction})
    if box and len(box) == 4:
        u1, v1, u2, v2 = sorted([float(box[0]), float(box[2])])[0], sorted([float(box[1]), float(box[3])])[0], sorted([float(box[0]), float(box[2])])[1], sorted([float(box[1]), float(box[3])])[1]
        w = max(0.005, u2 - u1)
        h = max(0.005, v2 - v1)
        for ix, fx in enumerate((0.2, 0.5, 0.8)):
            for iy, fy in enumerate((0.2, 0.5, 0.8)):
                if ix == 1 and iy == 1:
                    continue
                su = min(0.999, max(0.001, u1 + w * fx))
                sv = min(0.999, max(0.001, v1 + h * fy))
                o, d = ray_from_camera_uv(camera, su, sv)
                rays.append({"tag": f"grid_{ix}_{iy}", "u": round(su, 4), "v": round(sv, 4), "origin": o, "dir": d})
    return rays


# ---------------------------------------------------------------------------
# Luau Probes for Studio Camera + Visible Projection + Exact Raycast Grounding
# ---------------------------------------------------------------------------

CAPTURE_METADATA_LUAU = r"""
local HttpService = game:GetService("HttpService")
local cam = workspace.CurrentCamera
if not cam then
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = false, error = "No CurrentCamera"}) .. "@@END_GAS_JSON@@"
end

local cf = cam.CFrame
local vp = cam.ViewportSize
local vw = math.max(1, vp.X)
local vh = math.max(1, vp.Y)

local function vec3(v)
    return {math.floor(v.X * 1000 + 0.5) / 1000, math.floor(v.Y * 1000 + 0.5) / 1000, math.floor(v.Z * 1000 + 0.5) / 1000}
end

local function convexHull2D(pts)
    if #pts <= 3 then return pts end
    table.sort(pts, function(a, b)
        if a[1] == b[1] then return a[2] < b[2] end
        return a[1] < b[1]
    end)
    local function cross(o, a, b)
        return (a[1] - o[1]) * (b[2] - o[2]) - (a[2] - o[2]) * (b[1] - o[1])
    end
    local lower = {}
    for _, p in ipairs(pts) do
        while #lower >= 2 and cross(lower[#lower - 1], lower[#lower], p) <= 0 do
            table.remove(lower)
        end
        table.insert(lower, p)
    end
    local upper = {}
    for i = #pts, 1, -1 do
        local p = pts[i]
        while #upper >= 2 and cross(upper[#upper - 1], upper[#upper], p) <= 0 do
            table.remove(upper)
        end
        table.insert(upper, p)
    end
    table.remove(lower)
    table.remove(upper)
    for _, p in ipairs(upper) do
        table.insert(lower, p)
    end
    return lower
end

local function projectPartHull(boxCF, boxSize)
    local hx, hy, hz = boxSize.X * 0.5, boxSize.Y * 0.5, boxSize.Z * 0.5
    local pts = {}
    for _, sx in ipairs({-1, 1}) do
        for _, sy in ipairs({-1, 1}) do
            for _, sz in ipairs({-1, 1}) do
                local corner = boxCF:PointToWorldSpace(Vector3.new(sx * hx, sy * hy, sz * hz))
                local sp = cam:WorldToViewportPoint(corner)
                if sp.Z > 0.1 then
                    local u = math.floor(math.clamp(sp.X / vw, 0, 1) * 10000) / 10000
                    local v = math.floor(math.clamp(sp.Y / vh, 0, 1) * 10000) / 10000
                    table.insert(pts, {u, v})
                end
            end
        end
    end
    if #pts < 3 then return nil end
    return convexHull2D(pts)
end

local function projectBox(boxCF, boxSize)
    local hx, hy, hz = boxSize.X * 0.5, boxSize.Y * 0.5, boxSize.Z * 0.5
    local minU, minV, maxU, maxV = 2, 2, -1, -1
    local anyFront = false
    local centerScreen, onScreen = cam:WorldToViewportPoint(boxCF.Position)
    if centerScreen.Z <= 0.2 then
        return nil
    end
    for _, sx in ipairs({-1, 1}) do
        for _, sy in ipairs({-1, 1}) do
            for _, sz in ipairs({-1, 1}) do
                local corner = boxCF:PointToWorldSpace(Vector3.new(sx * hx, sy * hy, sz * hz))
                local sp = cam:WorldToViewportPoint(corner)
                if sp.Z > 0.1 then
                    anyFront = true
                    local u = sp.X / vw
                    local v = sp.Y / vh
                    if u < minU then minU = u end
                    if v < minV then minV = v end
                    if u > maxU then maxU = u end
                    if v > maxV then maxV = v end
                end
            end
        end
    end
    if not anyFront then return nil end
    minU = math.clamp(minU, 0, 1)
    minV = math.clamp(minV, 0, 1)
    maxU = math.clamp(maxU, 0, 1)
    maxV = math.clamp(maxV, 0, 1)
    local bw = maxU - minU
    local bh = maxV - minV
    if bw < 0.015 or bh < 0.015 or (bw > 0.96 and bh > 0.96) then
        return nil
    end
    return {
        u1 = math.floor(minU * 10000) / 10000,
        v1 = math.floor(minV * 10000) / 10000,
        u2 = math.floor(maxU * 10000) / 10000,
        v2 = math.floor(maxV * 10000) / 10000,
        depth = math.floor(centerScreen.Z * 100) / 100,
    }
end

local candidates = {}
local function collect(parent, depth)
    for _, child in ipairs(parent:GetChildren()) do
        if child:IsA("Camera") or child:IsA("Terrain") then
            -- skip camera/terrain here
        elseif child:IsA("Folder") and depth < 3 then
            collect(child, depth + 1)
        elseif child:IsA("Model") then
            local okB, bcf, bsize = pcall(function() return child:GetBoundingBox() end)
            if okB and bsize.Magnitude > 0.4 then
                local proj = projectBox(bcf, bsize)
                if proj then
                    local parts = {}
                    for _, d in ipairs(child:GetDescendants()) do
                        if d:IsA("BasePart") and d.Transparency < 0.95 and d.Size.Magnitude > 0.25 then
                            table.insert(parts, d)
                        end
                    end
                    table.sort(parts, function(a, b) return a.Size.Magnitude > b.Size.Magnitude end)
                    local hulls = {}
                    for pi = 1, math.min(18, #parts) do
                        local h2 = projectPartHull(parts[pi].CFrame, parts[pi].Size)
                        if h2 and #h2 >= 3 then
                            table.insert(hulls, h2)
                        end
                    end
                    table.insert(candidates, {
                        name = child.Name,
                        fullName = child:GetFullName(),
                        className = child.ClassName,
                        worldPos = vec3(bcf.Position),
                        worldSize = vec3(bsize),
                        childCount = #child:GetChildren(),
                        box = {proj.u1, proj.v1, proj.u2, proj.v2},
                        partHulls = hulls,
                        depth = proj.depth,
                    })
                end
            end
        elseif child:IsA("BasePart") and child.Transparency < 0.95 and child.Size.Magnitude > 1.0 then
            local proj = projectBox(child.CFrame, child.Size)
            if proj then
                local h2 = projectPartHull(child.CFrame, child.Size)
                table.insert(candidates, {
                    name = child.Name,
                    fullName = child:GetFullName(),
                    className = child.ClassName,
                    worldPos = vec3(child.Position),
                    worldSize = vec3(child.Size),
                    childCount = 0,
                    box = {proj.u1, proj.v1, proj.u2, proj.v2},
                    partHulls = h2 and {h2} or {},
                    depth = proj.depth,
                })
            end
        end
    end
end

collect(workspace, 0)
table.sort(candidates, function(a, b) return a.depth < b.depth end)
local trimmed = {}
for i = 1, math.min(48, #candidates) do
    trimmed[i] = candidates[i]
end

-- Adaptive 2-pass Viewport Raycast ID Buffer (44x26 coarse -> 88x52 boundary-refined, RLE encoded)
local cw, ch = 44, 26
local fw, fh = cw * 2, ch * 2
local rp = RaycastParams.new()
rp.FilterType = Enum.RaycastFilterType.Exclude
local excludeList = {}
local isoStage = workspace:FindFirstChild("__GAS_ISOLATE_STAGE__")
if isoStage then table.insert(excludeList, isoStage) end
rp.FilterDescendantsInstances = excludeList
rp.IgnoreWater = false

local function findOwnerRoot(inst)
    if not inst then return nil end
    if inst:IsA("Terrain") then return inst end
    local cur = inst
    local bestModel = nil
    while cur and cur ~= workspace and cur ~= game do
        if cur:IsA("Model") then bestModel = cur end
        cur = cur.Parent
    end
    return bestModel or inst
end

local pathToId = {}
local palette = {}
local nextId = 0

local function idForRoot(root)
    if not root then return 0 end
    local fp = root:GetFullName()
    local existing = pathToId[fp]
    if existing then return existing end
    if nextId >= 64 then return 0 end
    nextId += 1
    pathToId[fp] = nextId
    local entry = {
        id = nextId,
        name = root.Name,
        fullName = fp,
        className = root.ClassName,
        childCount = root:IsA("Terrain") and 0 or #root:GetChildren(),
    }
    if root:IsA("Model") then
        local okB, bcf, bsize = pcall(function() return root:GetBoundingBox() end)
        if okB then
            entry.worldPos = vec3(bcf.Position)
            entry.worldSize = vec3(bsize)
        end
    elseif root:IsA("BasePart") then
        entry.worldPos = vec3(root.Position)
        entry.worldSize = vec3(root.Size)
    end
    table.insert(palette, entry)
    return nextId
end

local function sampleRayId(u, v)
    local ray = cam:ViewportPointToRay(u * vw, v * vh)
    local hit = workspace:Raycast(ray.Origin, ray.Direction * 2400, rp)
    if not hit or not hit.Instance then return 0 end
    return idForRoot(findOwnerRoot(hit.Instance))
end

local coarse = table.create(cw * ch, 0)
for y = 1, ch do
    local v = (y - 0.5) / ch
    local rowOff = (y - 1) * cw
    for x = 1, cw do
        local u = (x - 0.5) / cw
        coarse[rowOff + x] = sampleRayId(u, v)
    end
end

local fine = table.create(fw * fh, 0)
for y = 1, ch do
    local rowOff = (y - 1) * cw
    for x = 1, cw do
        local id = coarse[rowOff + x]
        local isEdge = false
        if x < cw and coarse[rowOff + x + 1] ~= id then isEdge = true
        elseif x > 1 and coarse[rowOff + x - 1] ~= id then isEdge = true
        elseif y < ch and coarse[rowOff + cw + x] ~= id then isEdge = true
        elseif y > 1 and coarse[rowOff - cw + x] ~= id then isEdge = true
        end
        local fy0 = (y - 1) * 2
        local fx0 = (x - 1) * 2
        if not isEdge then
            fine[fy0 * fw + fx0 + 1] = id
            fine[fy0 * fw + fx0 + 2] = id
            fine[(fy0 + 1) * fw + fx0 + 1] = id
            fine[(fy0 + 1) * fw + fx0 + 2] = id
        else
            for dy = 0, 1 do
                local v = (fy0 + dy + 0.5) / fh
                local fRow = (fy0 + dy) * fw
                for dx = 0, 1 do
                    local u = (fx0 + dx + 0.5) / fw
                    fine[fRow + fx0 + dx + 1] = sampleRayId(u, v)
                end
            end
        end
    end
end

local runs = {}
local curVal = fine[1]
local curCnt = 1
for i = 2, fw * fh do
    local v = fine[i]
    if v == curVal then
        curCnt += 1
    else
        table.insert(runs, {curVal, curCnt})
        curVal = v
        curCnt = 1
    end
end
table.insert(runs, {curVal, curCnt})

local payload = {
    ok = true,
    camera = {
        pos = vec3(cf.Position),
        right = vec3(cf.RightVector),
        up = vec3(cf.UpVector),
        look = vec3(cf.LookVector),
        fov = cam.FieldOfView,
        viewportWidth = vw,
        viewportHeight = vh,
    },
    objects = trimmed,
    rayGrid = {
        w = fw,
        h = fh,
        palette = palette,
        runs = runs,
    },
    terrainPresent = workspace:FindFirstChildOfClass("Terrain") ~= nil,
}
return "@@GAS_JSON@@" .. HttpService:JSONEncode(payload) .. "@@END_GAS_JSON@@"
"""


def build_raycast_grounding_luau(rays: list[dict[str, Any]], nearby_radius: float = 14.0) -> str:
    """Build read-only Luau that raycasts saved rays and expands hit Model + descendant parts tree."""
    rays_json = json.dumps(rays)
    return f"""
local HttpService = game:GetService("HttpService")
local rays = HttpService:JSONDecode({json.dumps(rays_json)})
local nearbyRadius = {float(nearby_radius)}

local function vec3(v)
    return {{math.floor(v.X * 1000 + 0.5) / 1000, math.floor(v.Y * 1000 + 0.5) / 1000, math.floor(v.Z * 1000 + 0.5) / 1000}}
end

local function colorHex(c)
    if not c then return nil end
    return string.format("#%02X%02X%02X", math.floor(c.R * 255 + 0.5), math.floor(c.G * 255 + 0.5), math.floor(c.B * 255 + 0.5))
end

local function findOwningModel(inst)
    local cur = inst
    local bestModel = nil
    while cur and cur ~= workspace and cur ~= game do
        if cur:IsA("Model") then
            bestModel = cur
        end
        cur = cur.Parent
    end
    return bestModel
end

local function summarizePart(p)
    local entry = {{
        name = p.Name,
        fullName = p:GetFullName(),
        className = p.ClassName,
        position = vec3(p.Position),
        size = vec3(p.Size),
        material = tostring(p.Material):gsub("^Enum%.Material%.", ""),
        color = colorHex(p.Color),
        transparency = math.floor(p.Transparency * 100) / 100,
        anchored = p.Anchored,
        canCollide = p.CanCollide,
    }}
    if p:IsA("MeshPart") then
        entry.meshId = p.MeshId
        entry.textureId = p.TextureID
    end
    return entry
end

local function collectChildren(rootInst, maxParts)
    local out = {{}}
    if not rootInst then return out end
    if rootInst:IsA("BasePart") then
        table.insert(out, summarizePart(rootInst))
    end
    for _, d in ipairs(rootInst:GetDescendants()) do
        if d:IsA("BasePart") then
            table.insert(out, summarizePart(d))
            if #out >= maxParts then break end
        end
    end
    return out
end

local rp = RaycastParams.new()
rp.FilterType = Enum.RaycastFilterType.Exclude
rp.FilterDescendantsInstances = {{}}
rp.IgnoreWater = false

local hits = {{}}
local primary = nil
local uniqueTargets = {{}}
local seenTarget = {{}}

for _, r in ipairs(rays) do
    local origin = Vector3.new(r.origin[1], r.origin[2], r.origin[3])
    local dir = Vector3.new(r.dir[1], r.dir[2], r.dir[3]) * 2500
    local hit = workspace:Raycast(origin, dir, rp)
    if hit then
        local inst = hit.Instance
        local owner = findOwningModel(inst)
        local targetRoot = owner or inst
        local targetPath = targetRoot:GetFullName()
        local item = {{
            tag = r.tag,
            u = r.u,
            v = r.v,
            worldPosition = vec3(hit.Position),
            normal = vec3(hit.Normal),
            distance = math.floor(hit.Distance * 100) / 100,
            material = tostring(hit.Material):gsub("^Enum%.Material%.", ""),
            hitInstance = {{
                name = inst.Name,
                fullName = inst:GetFullName(),
                className = inst.ClassName,
            }},
            ownerModel = owner and {{
                name = owner.Name,
                fullName = owner:GetFullName(),
                className = owner.ClassName,
            }} or nil,
        }}
        if owner then
            local okB, bcf, bsize = pcall(function() return owner:GetBoundingBox() end)
            if okB then
                item.ownerModel.worldPos = vec3(bcf.Position)
                item.ownerModel.worldSize = vec3(bsize)
            end
        elseif inst:IsA("BasePart") then
            item.hitInstance.position = vec3(inst.Position)
            item.hitInstance.size = vec3(inst.Size)
            item.hitInstance.color = colorHex(inst.Color)
        end
        table.insert(hits, item)
        if r.tag == "center" or not primary then
            primary = item
        end
        if not seenTarget[targetPath] then
            seenTarget[targetPath] = true
            local tInfo = {{
                name = targetRoot.Name,
                fullName = targetPath,
                className = targetRoot.ClassName,
                hitCount = 1,
            }}
            if targetRoot:IsA("Model") then
                local okB, bcf, bsize = pcall(function() return targetRoot:GetBoundingBox() end)
                if okB then
                    tInfo.worldPos = vec3(bcf.Position)
                    tInfo.worldSize = vec3(bsize)
                end
            elseif targetRoot:IsA("BasePart") then
                tInfo.worldPos = vec3(targetRoot.Position)
                tInfo.worldSize = vec3(targetRoot.Size)
            end
            table.insert(uniqueTargets, tInfo)
        else
            for _, t in ipairs(uniqueTargets) do
                if t.fullName == targetPath then t.hitCount = t.hitCount + 1 end
            end
        end
    end
end

local containedParts = {{}}
local nearbyObjects = {{}}
if primary then
    local targetPath = (primary.ownerModel and primary.ownerModel.fullName) or primary.hitInstance.fullName
    local function resolvePath(fullPath)
        local cur = game
        for seg in string.gmatch(fullPath, "[^%.]+") do
            if cur == game and seg == "Workspace" then
                cur = workspace
            else
                cur = cur:FindFirstChild(seg)
            end
            if not cur then return nil end
        end
        return cur
    end
    local resolvedRoot = resolvePath(targetPath)
    if resolvedRoot and not resolvedRoot:IsA("Terrain") then
        containedParts = collectChildren(resolvedRoot, 40)
    end
    local hp = Vector3.new(primary.worldPosition[1], primary.worldPosition[2], primary.worldPosition[3])
    local op = OverlapParams.new()
    op.MaxParts = 40
    local partsNear = workspace:GetPartBoundsInRadius(hp, nearbyRadius, op)
    local seenNear = {{}}
    for _, np in ipairs(partsNear) do
        local own = findOwningModel(np) or np
        local fp = own:GetFullName()
        if not seenNear[fp] and fp ~= targetPath and not own:IsA("Terrain") then
            seenNear[fp] = true
            local pos = own:IsA("BasePart") and own.Position or (own:GetPivot().Position)
            table.insert(nearbyObjects, {{
                name = own.Name,
                fullName = fp,
                className = own.ClassName,
                worldPos = vec3(pos),
                distanceFromHit = math.floor((pos - hp).Magnitude * 100) / 100,
            }})
            if #nearbyObjects >= 16 then break end
        end
    end
end

local result = {{
    ok = true,
    hitCount = #hits,
    primary = primary,
    uniqueTargets = uniqueTargets,
    containedParts = containedParts,
    nearbyObjects = nearbyObjects,
}}
return "@@GAS_JSON@@" .. HttpService:JSONEncode(result) .. "@@END_GAS_JSON@@"
"""


def build_restore_camera_luau(camera: dict[str, Any]) -> str:
    """Restore Studio CurrentCamera to the exact saved snapshot CFrame + FOV for Before/After comparison."""
    p = camera["pos"]
    r = camera["right"]
    u = camera["up"]
    l = camera["look"]
    fov = float(camera.get("fov") or 70.0)
    # Roblox CFrame.fromMatrix(pos, right, up, -look)
    return (
        "local cam = workspace.CurrentCamera\n"
        "if cam then\n"
        f"  cam.CFrame = CFrame.fromMatrix(Vector3.new({p[0]},{p[1]},{p[2]}), "
        f"Vector3.new({r[0]},{r[1]},{r[2]}), Vector3.new({u[0]},{u[1]},{u[2]}), "
        f"Vector3.new({-l[0]},{-l[1]},{-l[2]}))\n"
        f"  cam.FieldOfView = {fov}\n"
        "end\n"
        "return 'OK'\n"
    )


def build_smart_camera_luau(preset: str = "hero_34", target_path: str = "", fov: float = 52.0) -> str:
    """Position Studio CurrentCamera at a concept-art-friendly anti-occlusion viewpoint."""
    preset_clean = preset if preset in ("hero_34", "eye_level", "overview_45", "closeup") else "hero_34"
    return f"""
local HttpService = game:GetService("HttpService")
local cam = workspace.CurrentCamera
if not cam then
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = false, error = "No CurrentCamera"}}) .. "@@END_GAS_JSON@@"
end

local preset = {json.dumps(preset_clean)}
local targetPath = {json.dumps(target_path or "")}

local function findByPath(pathStr)
    if not pathStr or pathStr == "" then return nil end
    local cur = game
    for seg in string.gmatch(pathStr, "[^%.]+") do
        if seg == "Workspace" and cur == game then
            cur = workspace
        else
            cur = cur:FindFirstChild(seg)
        end
        if not cur then return nil end
    end
    return cur
end

local center = Vector3.new(0, 12, 0)
local radius = 60

local targetInst = findByPath(targetPath)
if targetInst and targetInst:IsA("Model") then
    local ok, bcf, bsize = pcall(function() return targetInst:GetBoundingBox() end)
    if ok and bsize.Magnitude > 0.5 then
        center = bcf.Position
        radius = math.max(10, bsize.Magnitude * 0.55)
    end
elseif targetInst and targetInst:IsA("BasePart") then
    center = targetInst.Position
    radius = math.max(8, targetInst.Size.Magnitude * 0.6)
else
    -- Auto-compute bounding box of non-baseplate models in Workspace
    local minV = Vector3.new(1e9, 1e9, 1e9)
    local maxV = Vector3.new(-1e9, -1e9, -1e9)
    local count = 0
    for _, child in ipairs(workspace:GetChildren()) do
        if child:IsA("Model") or (child:IsA("Folder") and child.Name ~= "Terrain") then
            for _, d in ipairs(child:GetDescendants()) do
                if d:IsA("BasePart") and d.Transparency < 0.95 and d.Size.Magnitude < 600 then
                    local p = d.Position
                    minV = Vector3.new(math.min(minV.X, p.X), math.min(minV.Y, p.Y), math.min(minV.Z, p.Z))
                    maxV = Vector3.new(math.max(maxV.X, p.X), math.max(maxV.Y, p.Y), math.max(maxV.Z, p.Z))
                    count += 1
                    if count >= 400 then break end
                end
            end
        end
        if count >= 400 then break end
    end
    if count > 0 then
        center = (minV + maxV) * 0.5
        radius = math.clamp((maxV - minV).Magnitude * 0.45, 22, 220)
    end
end

local azDeg, elDeg, distMult, outFov = 35, 20, 2.05, {float(fov)}
if preset == "eye_level" then
    azDeg, elDeg, distMult, outFov = 28, 7, 1.55, 55
elseif preset == "overview_45" then
    azDeg, elDeg, distMult, outFov = 40, 42, 2.45, 48
elseif preset == "closeup" then
    azDeg, elDeg, distMult, outFov = 32, 16, 1.35, 44
end

local az = math.rad(azDeg)
local el = math.rad(elDeg)
local dist = math.max(16, radius * distMult)
local offset = Vector3.new(
    math.cos(el) * math.sin(az) * dist,
    math.sin(el) * dist,
    math.cos(el) * math.cos(az) * dist
)
local desiredPos = center + offset
if preset == "eye_level" then
    desiredPos = Vector3.new(desiredPos.X, math.max(center.Y + 6.5, desiredPos.Y), desiredPos.Z)
end

-- Anti-occlusion raycast: if a tree/wall sits between focus and camera, pull clear cleanly
local rp = RaycastParams.new()
rp.FilterType = Enum.RaycastFilterType.Exclude
if targetInst then rp.FilterDescendantsInstances = {{targetInst}} end
local dirVec = desiredPos - center
local hit = workspace:Raycast(center + Vector3.new(0, 2, 0), dirVec, rp)
local occluded = false
if hit and hit.Distance < dirVec.Magnitude - 3 then
    occluded = true
    local safeDist = math.max(12, hit.Distance - 3.5)
    desiredPos = center + Vector3.new(0, 2, 0) + dirVec.Unit * safeDist + Vector3.new(0, 4.5, 0)
end

cam.CameraType = Enum.CameraType.Scriptable
cam.FieldOfView = outFov
cam.CFrame = CFrame.lookAt(desiredPos, center)
task.wait(0.08)
cam.CameraType = Enum.CameraType.Fixed

return "@@GAS_JSON@@" .. HttpService:JSONEncode({{
    ok = true,
    preset = preset,
    occludedAdjusted = occluded,
    focus = {{math.floor(center.X*10)/10, math.floor(center.Y*10)/10, math.floor(center.Z*10)/10}},
    fov = outFov,
}}) .. "@@END_GAS_JSON@@"
"""


AUDIT_SCENE_LUAU = r"""
local HttpService = game:GetService("HttpService")
local Lighting = game:GetService("Lighting")
local Terrain = workspace:FindFirstChildOfClass("Terrain")

local function hex(c)
    if not c then return nil end
    return string.format("#%02X%02X%02X", math.floor(c.R*255+0.5), math.floor(c.G*255+0.5), math.floor(c.B*255+0.5))
end

local floating = {}
local greyBlocks = {}
local modelCount, partCount = 0, 0

local rp = RaycastParams.new()
rp.FilterType = Enum.RaycastFilterType.Exclude

local function scan(parent, depth)
    for _, ch in ipairs(parent:GetChildren()) do
        if ch:IsA("Camera") or ch:IsA("Terrain") then
            -- skip
        elseif ch:IsA("Folder") and depth < 3 then
            scan(ch, depth + 1)
        elseif ch:IsA("Model") then
            modelCount += 1
            local ok, bcf, bsize = pcall(function() return ch:GetBoundingBox() end)
            if ok and bsize.Magnitude > 1.2 and bsize.Magnitude < 220 and #floating < 18 then
                local bottomY = bcf.Position.Y - bsize.Y * 0.5
                rp.FilterDescendantsInstances = {ch}
                local hit = workspace:Raycast(Vector3.new(bcf.Position.X, bottomY + 3, bcf.Position.Z), Vector3.new(0, -40, 0), rp)
                if hit then
                    local gap = bottomY - hit.Position.Y
                    if gap > 0.75 then
                        table.insert(floating, {
                            name = ch.Name,
                            fullName = ch:GetFullName(),
                            gapStuds = math.floor(gap * 100) / 100,
                            pos = {math.floor(bcf.Position.X*10)/10, math.floor(bcf.Position.Y*10)/10, math.floor(bcf.Position.Z*10)/10},
                        })
                    end
                end
            end
        elseif ch:IsA("BasePart") then
            partCount += 1
            if ch.Transparency < 0.8 and ch.Size.Magnitude > 8 and #greyBlocks < 15 then
                local h, s, v = ch.Color:ToHSV()
                if (ch.Material == Enum.Material.Plastic or ch.Material == Enum.Material.SmoothPlastic) and s < 0.08 and v > 0.35 and v < 0.8 then
                    table.insert(greyBlocks, {
                        name = ch.Name,
                        fullName = ch:GetFullName(),
                        size = {math.floor(ch.Size.X*10)/10, math.floor(ch.Size.Y*10)/10, math.floor(ch.Size.Z*10)/10},
                    })
                end
            end
        end
    end
end
scan(workspace, 0)

local atm = Lighting:FindFirstChildOfClass("Atmosphere")
local cc = Lighting:FindFirstChildOfClass("ColorCorrectionEffect")
local bloom = Lighting:FindFirstChildOfClass("BloomEffect")
local terrainColors = {}
if Terrain then
    for _, mat in ipairs({Enum.Material.Grass, Enum.Material.LeafyGrass, Enum.Material.Rock, Enum.Material.Sand, Enum.Material.Ground}) do
        local okC, col = pcall(function() return Terrain:GetMaterialColor(mat) end)
        if okC then terrainColors[mat.Name] = hex(col) end
    end
end

local payload = {
    ok = true,
    modelCount = modelCount,
    partCount = partCount,
    floatingCount = #floating,
    floatingModels = floating,
    primitiveGreyBlockCount = #greyBlocks,
    primitiveGreyBlocks = greyBlocks,
    lighting = {
        clockTime = Lighting.ClockTime,
        brightness = Lighting.Brightness,
        ambient = hex(Lighting.Ambient),
        outdoorAmbient = hex(Lighting.OutdoorAmbient),
        hasAtmosphere = atm ~= nil,
        atmosphereDensity = atm and atm.Density or 0,
        atmosphereHaze = atm and atm.Haze or 0,
        hasColorCorrection = cc ~= nil,
        hasBloom = bloom ~= nil,
    },
    terrainColors = terrainColors,
}
return "@@GAS_JSON@@" .. HttpService:JSONEncode(payload) .. "@@END_GAS_JSON@@"
"""


# ---------------------------------------------------------------------------
# Visual Annotation & Zoom Crop Helper (Pillow)
# ---------------------------------------------------------------------------

def render_pick_visuals(
    image_path: Path,
    u: float,
    v: float,
    box: list[float] | None,
    out_dir: Path,
    label: str = "",
    polygons: list[list[list[float]]] | None = None,
) -> tuple[Path, Path]:
    """Generate (1) annotated overview PNG with crisp contour/pin and (2) 2.5x zoomed local crop PNG."""
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = uuid.uuid4().hex[:8]
    annotated_path = out_dir / f"pick_{tag}_annotated.png"
    crop_path = out_dir / f"pick_{tag}_crop.png"

    with Image.open(image_path) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        cx = int(max(0, min(w - 1, round(u * w))))
        cy = int(max(0, min(h - 1, round(v * h))))

        # 1. Annotated overview (pixel-hugging contour outline when available, else tight box)
        over = rgb.copy()
        draw = ImageDraw.Draw(over)
        drew_poly = False
        if isinstance(polygons, list) and polygons:
            for poly in polygons:
                if isinstance(poly, list) and len(poly) >= 3:
                    pts = [(int(round(float(p[0]) * (w - 1))), int(round(float(p[1]) * (h - 1)))) for p in poly]
                    draw.line(pts + [pts[0]], fill=(255, 76, 102), width=3)
                    drew_poly = True
        if not drew_poly and box and len(box) == 4:
            x1 = int(max(0, min(w - 1, round(min(box[0], box[2]) * w))))
            y1 = int(max(0, min(h - 1, round(min(box[1], box[3]) * h))))
            x2 = int(max(0, min(w - 1, round(max(box[0], box[2]) * w))))
            y2 = int(max(0, min(h - 1, round(max(box[1], box[3]) * h))))
            for pad in range(3):
                draw.rectangle([x1 - pad, y1 - pad, x2 + pad, y2 + pad], outline=(255, 68, 88))
        rad = max(8, min(w, h) // 48)
        draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=(255, 68, 88), width=3)
        draw.ellipse([cx - 3, cy - 3, cx + 3, cy + 3], fill=(255, 255, 255), outline=(255, 68, 88))
        draw.line([cx - rad * 2, cy, cx - rad - 2, cy], fill=(255, 68, 88), width=2)
        draw.line([cx + rad + 2, cy, cx + rad * 2, cy], fill=(255, 68, 88), width=2)
        draw.line([cx, cy - rad * 2, cx, cy - rad - 2], fill=(255, 68, 88), width=2)
        draw.line([cx, cy + rad + 2, cx, cy + rad * 2], fill=(255, 68, 88), width=2)
        over.save(annotated_path, format="PNG")

        # 2. Zoomed local crop centered on pick/box
        if box and len(box) == 4:
            bx1 = min(box[0], box[2]) * w
            by1 = min(box[1], box[3]) * h
            bx2 = max(box[0], box[2]) * w
            by2 = max(box[1], box[3]) * h
            bw = max(bx2 - bx1, w * 0.18)
            bh = max(by2 - by1, h * 0.18)
            pad_x, pad_y = bw * 0.45, bh * 0.45
            lx1 = int(max(0, bx1 - pad_x))
            ly1 = int(max(0, by1 - pad_y))
            lx2 = int(min(w, bx2 + pad_x))
            ly2 = int(min(h, by2 + pad_y))
        else:
            half_w = int(max(120, w * 0.18))
            half_h = int(max(90, h * 0.22))
            lx1 = max(0, cx - half_w)
            ly1 = max(0, cy - half_h)
            lx2 = min(w, cx + half_w)
            ly2 = min(h, cy + half_h)

        crop = over.crop((lx1, ly1, max(lx1 + 16, lx2), max(ly1 + 16, ly2)))
        crop.save(crop_path, format="PNG")

    return annotated_path, crop_path


# ---------------------------------------------------------------------------
# High-Level Studio Spatial Capture & Grounding Operations
# ---------------------------------------------------------------------------

def _default_regions_from_objects(objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build immediate clickable regions from Studio 2D projected bounding boxes before VLM enrichment."""
    regions: list[dict[str, Any]] = []
    for idx, obj in enumerate(objects[:24]):
        box = obj.get("box")
        if not isinstance(box, list) or len(box) != 4:
            continue
        regions.append(
            {
                "id": f"reg_{idx + 1}",
                "label": obj.get("name") or f"Object {idx + 1}",
                "category": obj.get("className") or "Model",
                "fullName": obj.get("fullName") or "",
                "box": box,
                "worldPos": obj.get("worldPos"),
                "worldSize": obj.get("worldSize"),
                "childCount": obj.get("childCount", 0),
                "source": "engine_projection",
            }
        )
    return regions


async def capture_studio_spatial_snapshot(
    bridge: StudioBridge,
    project_id: str,
    *,
    studio_id: str | None = None,
    title: str = "Roblox Studio 实机快照",
    restore_camera: dict[str, Any] | None = None,
    camera_preset: str = "current",
    target_path: str = "",
) -> dict[str, Any]:
    """Capture live Studio screenshot paired with exact Camera basis, anti-occlusion preset, & 2D boxes."""
    if restore_camera:
        await bridge.execute_luau(build_restore_camera_luau(restore_camera), studio_id=studio_id, timeout=15)
    elif camera_preset and camera_preset != "current":
        await bridge.execute_luau(
            build_smart_camera_luau(preset=camera_preset, target_path=target_path),
            studio_id=studio_id,
            timeout=20,
        )

    meta = await bridge.execute_luau(CAPTURE_METADATA_LUAU, studio_id=studio_id, timeout=25)
    if not isinstance(meta, dict) or not meta.get("ok"):
        raise RuntimeError(f"Failed to read Roblox Studio camera metadata: {meta}")

    snap_id = f"snap_{uuid.uuid4().hex[:12]}"
    snap_dir = SNAPSHOTS_DIR / project_id
    snap_dir.mkdir(parents=True, exist_ok=True)
    img_path = snap_dir / f"{snap_id}.png"
    await bridge.capture_image(img_path, studio_id=studio_id)

    with Image.open(img_path) as im:
        meta["imageWidth"], meta["imageHeight"] = im.size
    (snap_dir / f"{snap_id}.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    regions = _default_regions_from_objects(meta.get("objects") or [])
    try:
        regions = await asyncio.to_thread(
            build_hybrid_studio_regions,
            img_path,
            meta=meta,
            base_regions=regions,
            include_sam_fill=False,
        )
    except Exception:
        try:
            regions = await asyncio.to_thread(
                refine_regions_with_contours,
                img_path,
                regions,
                studio_objects=meta.get("objects") or [],
                ray_grid=meta.get("rayGrid"),
            )
        except Exception:
            pass
    return {
        "snapshot_id": snap_id,
        "title": title,
        "image_path": str(img_path),
        "meta": meta,
        "regions": regions,
    }


async def ground_studio_pick(
    bridge: StudioBridge,
    snapshot: dict[str, Any],
    *,
    u: float,
    v: float,
    box: list[float] | None = None,
    radius: float = 14.0,
    studio_id: str | None = None,
) -> dict[str, Any]:
    """Resolve screenshot click (u, v) or box to exact Studio 3D coordinates, hit Model, and child parts."""
    meta = snapshot.get("meta") or {}
    camera = meta.get("camera")
    if not isinstance(camera, dict) or "pos" not in camera:
        raise ValueError("Snapshot lacks camera metadata required for 3D raycast grounding.")

    rays = sample_rays_for_pick(camera, u, v, box)
    luau = build_raycast_grounding_luau(rays, nearby_radius=radius)
    raw = await bridge.execute_luau(luau, studio_id=studio_id, timeout=25)
    if not isinstance(raw, dict) or not raw.get("ok"):
        raise RuntimeError(f"Studio raycast grounding failed: {raw}")

    img_path = Path(snapshot["image_path"])
    out_dir = SNAPSHOTS_DIR / snapshot["project_id"] / "picks"
    primary = raw.get("primary") or {}
    owner = primary.get("ownerModel") or primary.get("hitInstance") or {}
    owner_full = str(owner.get("fullName") or "")
    label = str(owner.get("name") or "")

    # Always run fresh MobileSAM point/box segmentation on click/drag-box so clicking ANY unselected part
    # immediately hugs that exact part (and drag-box hugs the object inside the box), falling back to precomputed region.
    silhouette: dict[str, Any] | None = None
    try:
        silhouette = await asyncio.to_thread(segment_object_at_point, img_path, u, v, box=box)
        if silhouette and label:
            silhouette.setdefault("label", label)
    except Exception:
        silhouette = None

    if not silhouette or not silhouette.get("polygons"):
        for reg in snapshot.get("regions") or []:
            if owner_full and reg.get("fullName") == owner_full and reg.get("polygons"):
                silhouette = {
                    "polygons": reg["polygons"],
                    "box": reg.get("box"),
                    "centroid": reg.get("centroid") or [round(u, 4), round(v, 4)],
                    "label": reg.get("label") or label,
                    "engine": reg.get("source") or "studio_ray_sam",
                }
                break

    annotated_path, crop_path = await asyncio.to_thread(
        render_pick_visuals,
        img_path,
        u,
        v,
        box or (silhouette.get("box") if silhouette else None),
        out_dir,
        label=label,
        polygons=silhouette.get("polygons") if silhouette else None,
    )

    anchor = {
        "kind": "roblox_studio",
        "snapshotId": snapshot["id"],
        "uv": [round(u, 4), round(v, 4)],
        "box": [round(float(x), 4) for x in box] if box else (silhouette.get("box") if silhouette else None),
        "silhouette": silhouette,
        "camera": camera,
        "primary": primary,
        "uniqueTargets": raw.get("uniqueTargets") or [],
        "containedParts": raw.get("containedParts") or [],
        "nearbyObjects": raw.get("nearbyObjects") or [],
    }
    return {
        "annotated_path": str(annotated_path),
        "crop_path": str(crop_path),
        "anchor": anchor,
    }


# ---------------------------------------------------------------------------
# Non-Destructive Isolated Live Model Turntable Renderer (4-View Inspection)
# ---------------------------------------------------------------------------

ISOLATE_ANGLES: list[dict[str, Any]] = [
    {"key": "front_34", "label": "正面 3/4 主视", "az": 32.0, "el": 16.0, "dist": 2.25, "fov": 42.0},
    {"key": "side_right", "label": "右侧正视", "az": 95.0, "el": 12.0, "dist": 2.35, "fov": 42.0},
    {"key": "back_34", "label": "背面 3/4 视", "az": 212.0, "el": 16.0, "dist": 2.25, "fov": 42.0},
    {"key": "top_45", "label": "45° 俯视全貌", "az": 42.0, "el": 46.0, "dist": 2.45, "fov": 44.0},
]


def build_isolate_stage_setup_luau(target_path: str = "", query: str = "") -> str:
    """Create a temporary isolated inspection stage at Y=8000 with a safe clone of target model."""
    return f"""
local HttpService = game:GetService("HttpService")
local ServerStorage = game:GetService("ServerStorage")
local ReplicatedStorage = game:GetService("ReplicatedStorage")
local cam = workspace.CurrentCamera
if not cam then
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = false, error = "No CurrentCamera"}}) .. "@@END_GAS_JSON@@"
end

local targetPath = {json.dumps(target_path or "")}
local queryText = {json.dumps(query or "")}

local function vec3(v)
    return {{math.floor(v.X * 1000 + 0.5) / 1000, math.floor(v.Y * 1000 + 0.5) / 1000, math.floor(v.Z * 1000 + 0.5) / 1000}}
end

local function colorHex(c)
    if not c then return nil end
    return string.format("#%02X%02X%02X", math.floor(c.R * 255 + 0.5), math.floor(c.G * 255 + 0.5), math.floor(c.B * 255 + 0.5))
end

local function resolveByPath(pathStr)
    if pathStr == "" then return nil end
    local cur = game
    for seg in string.gmatch(pathStr, "[^%.]+") do
        if cur == game and (seg == "Workspace" or seg == "workspace") then
            cur = workspace
        else
            cur = cur:FindFirstChild(seg)
        end
        if not cur then return nil end
    end
    return cur
end

local function promoteToModel(inst)
    if not inst then return nil end
    if inst:IsA("Model") then return inst end
    if inst:IsA("BasePart") then
        local cur = inst.Parent
        local best = nil
        while cur and cur ~= workspace and cur ~= game and cur ~= ServerStorage and cur ~= ReplicatedStorage do
            if cur:IsA("Model") then best = cur end
            cur = cur.Parent
        end
        return best or inst
    end
    return nil
end

local function searchByQuery(q)
    local ql = string.lower(q or "")
    if ql == "" then return nil end
    local best, bestScore = nil, 0
    local function scan(parent, depth)
        for _, ch in ipairs(parent:GetChildren()) do
            if ch.Name ~= "__GAS_ISOLATE_STAGE__" and not ch:IsA("Camera") and not ch:IsA("Terrain") then
                local nl = string.lower(ch.Name)
                local fl = string.lower(ch:GetFullName())
                local score = 0
                if ch:IsA("Model") or ch:IsA("BasePart") then
                    if nl == ql or fl == ql then
                        score = 100
                    elseif string.find(nl, ql, 1, true) then
                        score = 70
                    elseif string.find(fl, ql, 1, true) then
                        score = 45
                    else
                        for tok in string.gmatch(ql, "[%w_]+") do
                            if #tok >= 2 and string.find(nl, tok, 1, true) then
                                score += 18
                            end
                        end
                    end
                    if ch:IsA("Model") and score > 0 then score += 10 end
                    if score > bestScore then
                        bestScore = score
                        best = ch
                    end
                end
                if depth < 4 and (ch:IsA("Folder") or ch:IsA("Model")) then
                    scan(ch, depth + 1)
                end
            end
        end
    end
    scan(workspace, 0)
    if not best then scan(ServerStorage, 0) end
    if not best then scan(ReplicatedStorage, 0) end
    return best
end

local rawTarget = resolveByPath(targetPath)
if not rawTarget and queryText ~= "" then
    rawTarget = searchByQuery(queryText)
end
if not rawTarget and targetPath ~= "" then
    local lastSeg = targetPath:match("([^%.]+)$") or targetPath
    rawTarget = searchByQuery(lastSeg)
end
local target = promoteToModel(rawTarget)
if not target then
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({{
        ok = false,
        error = "在 Studio 中未找到目标模型：" .. (targetPath ~= "" and targetPath or queryText),
    }}) .. "@@END_GAS_JSON@@"
end

-- Save original camera to restore cleanly after inspection
local cf0 = cam.CFrame
local savedCam = {{
    pos = vec3(cf0.Position),
    right = vec3(cf0.RightVector),
    up = vec3(cf0.UpVector),
    look = vec3(cf0.LookVector),
    fov = cam.FieldOfView,
    cameraType = tostring(cam.CameraType):gsub("^Enum%.CameraType%.", ""),
}}

local oldStage = workspace:FindFirstChild("__GAS_ISOLATE_STAGE__")
if oldStage then oldStage:Destroy() end

local stage = Instance.new("Folder")
stage.Name = "__GAS_ISOLATE_STAGE__"
stage.Archivable = false
stage.Parent = workspace

-- Temporarily allow cloning without modifying original scene state
local origArch = {{}}
local function forceArch(inst)
    table.insert(origArch, {{inst, inst.Archivable}})
    inst.Archivable = true
    for _, d in ipairs(inst:GetDescendants()) do
        table.insert(origArch, {{d, d.Archivable}})
        d.Archivable = true
    end
end
forceArch(target)
local okClone, clone = pcall(function() return target:Clone() end)
for i = #origArch, 1, -1 do
    pcall(function() origArch[i][1].Archivable = origArch[i][2] end)
end
if not okClone or not clone then
    stage:Destroy()
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = false, error = "无法克隆目标模型用于隔离检查"}}) .. "@@END_GAS_JSON@@"
end

-- Map every cloned BasePart back to its REAL world fullName before cleaning scripts
local origDesc = target:GetDescendants()
local cloneDesc = clone:GetDescendants()
if target:IsA("BasePart") and clone:IsA("BasePart") then
    clone:SetAttribute("_GAS_RealPath", target:GetFullName())
end
for i = 1, math.min(#origDesc, #cloneDesc) do
    if origDesc[i]:IsA("BasePart") and cloneDesc[i]:IsA("BasePart") then
        cloneDesc[i]:SetAttribute("_GAS_RealPath", origDesc[i]:GetFullName())
    end
end

-- Strip scripts inside the temporary clone only
for _, d in ipairs(clone:GetDescendants()) do
    if d:IsA("BaseScript") then
        d:Destroy()
    elseif d:IsA("BasePart") then
        d.Anchored = true
        d.CanCollide = false
    end
end
if clone:IsA("BasePart") then
    clone.Anchored = true
    clone.CanCollide = false
end

clone.Name = "__TARGET_CLONE__"
clone.Parent = stage

local bcf, bsize
if clone:IsA("Model") then
    bcf, bsize = clone:GetBoundingBox()
else
    bcf, bsize = clone.CFrame, clone.Size
end
if bsize.Magnitude < 0.1 then
    bsize = Vector3.new(4, 4, 4)
end

local stageY = 8000
local targetCenter = Vector3.new(0, stageY + bsize.Y * 0.5 + 0.05, 0)
if clone:IsA("Model") then
    local piv = clone:GetPivot()
    local delta = piv.Position - bcf.Position
    clone:PivotTo(CFrame.new(targetCenter + delta) * (piv - piv.Position))
else
    clone.CFrame = CFrame.new(targetCenter) * (clone.CFrame - clone.CFrame.Position)
end

local radius = math.clamp(bsize.Magnitude * 0.5, 1.5, 320)
local roomR = math.max(radius * 5.2, 34)

-- Clean dark neutral studio cyclorama walls (blocks map/sky clutter)
local function makeWall(name, pos, size, col, mat)
    local p = Instance.new("Part")
    p.Name = name
    p.Anchored = true
    p.CanCollide = false
    p.CastShadow = false
    p.Material = mat or Enum.Material.SmoothPlastic
    p.Color = col
    p.Size = size
    p.CFrame = CFrame.new(pos)
    p.Parent = stage
    return p
end

local bgCol = Color3.fromRGB(26, 31, 43)
local t = 2
makeWall("BgFloor", Vector3.new(0, stageY - roomR * 0.6, 0), Vector3.new(roomR * 2.2, t, roomR * 2.2), bgCol)
makeWall("BgCeil", Vector3.new(0, stageY + roomR * 1.4, 0), Vector3.new(roomR * 2.2, t, roomR * 2.2), bgCol)
makeWall("BgN", Vector3.new(0, stageY + roomR * 0.4, -roomR), Vector3.new(roomR * 2.2, roomR * 2.2, t), bgCol)
makeWall("BgS", Vector3.new(0, stageY + roomR * 0.4, roomR), Vector3.new(roomR * 2.2, roomR * 2.2, t), bgCol)
makeWall("BgE", Vector3.new(roomR, stageY + roomR * 0.4, 0), Vector3.new(t, roomR * 2.2, roomR * 2.2), bgCol)
makeWall("BgW", Vector3.new(-roomR, stageY + roomR * 0.4, 0), Vector3.new(t, roomR * 2.2, roomR * 2.2), bgCol)

-- Subtle inspection turntable pedestal disc flush at Y=8000
local disc = Instance.new("Part")
disc.Name = "TurntableDisc"
disc.Shape = Enum.PartType.Cylinder
disc.Anchored = true
disc.CanCollide = false
disc.CastShadow = false
disc.Material = Enum.Material.SmoothPlastic
disc.Color = Color3.fromRGB(40, 48, 64)
local discD = math.max(bsize.X, bsize.Z) * 1.45 + 2
disc.Size = Vector3.new(0.4, discD, discD)
disc.CFrame = CFrame.new(0, stageY - 0.2, 0) * CFrame.Angles(0, 0, math.rad(90))
disc.Parent = stage

-- Balanced 3-point inspection lighting around the isolated model
local function makeLight(pos, brightness, col)
    local p = Instance.new("Part")
    p.Name = "StudioLight"
    p.Anchored = true
    p.CanCollide = false
    p.Transparency = 1
    p.Size = Vector3.new(0.5, 0.5, 0.5)
    p.Position = pos
    p.Parent = stage
    local l = Instance.new("PointLight")
    l.Brightness = brightness
    l.Range = math.min(60, math.max(18, radius * 4.5))
    l.Color = col
    l.Shadows = false
    l.Parent = p
end
local lr = math.max(6, radius * 1.9)
makeLight(targetCenter + Vector3.new(lr, lr * 0.85, lr), 1.9, Color3.fromRGB(255, 250, 240))
makeLight(targetCenter + Vector3.new(-lr, lr * 0.55, lr * 0.4), 1.25, Color3.fromRGB(215, 232, 255))
makeLight(targetCenter + Vector3.new(-lr * 0.4, lr * 0.7, -lr), 1.35, Color3.fromRGB(235, 244, 255))

-- Gather real sub-part diagnostics for the inspector
local partSummaries = {{}}
local matSet = {{}}
local meshCount = 0
local partCount = 0
local function recordPart(p)
    partCount += 1
    if p:IsA("MeshPart") then meshCount += 1 end
    local matName = tostring(p.Material):gsub("^Enum%.Material%.", "")
    matSet[matName] = true
    if #partSummaries < 48 then
        table.insert(partSummaries, {{
            name = p.Name,
            fullName = p:GetAttribute("_GAS_RealPath") or p:GetFullName(),
            className = p.ClassName,
            size = vec3(p.Size),
            material = matName,
            color = colorHex(p.Color),
            transparency = math.floor(p.Transparency * 100) / 100,
        }})
    end
end
if clone:IsA("BasePart") then recordPart(clone) end
for _, d in ipairs(clone:GetDescendants()) do
    if d:IsA("BasePart") then recordPart(d) end
end
local materials = {{}}
for m, _ in pairs(matSet) do table.insert(materials, m) end

return "@@GAS_JSON@@" .. HttpService:JSONEncode({{
    ok = true,
    targetName = target.Name,
    targetFullName = target:GetFullName(),
    className = target.ClassName,
    sizeStuds = vec3(bsize),
    partCount = partCount,
    meshPartCount = meshCount,
    materials = materials,
    partSummaries = partSummaries,
    center = vec3(targetCenter),
    radius = math.floor(radius * 100) / 100,
    savedCamera = savedCam,
}}) .. "@@END_GAS_JSON@@"
"""


def build_isolate_angle_luau(angle: dict[str, Any], center: list[float], radius: float) -> str:
    """Frame the isolated Studio clone at a turntable angle and project every sub-part's 2D hull."""
    return f"""
local HttpService = game:GetService("HttpService")
local cam = workspace.CurrentCamera
local stage = workspace:FindFirstChild("__GAS_ISOLATE_STAGE__")
local clone = stage and stage:FindFirstChild("__TARGET_CLONE__")
if not cam or not clone then
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = false, error = "Isolate stage missing"}}) .. "@@END_GAS_JSON@@"
end

local center = Vector3.new({float(center[0])}, {float(center[1])}, {float(center[2])})
local radius = math.max(1.5, {float(radius)})
local az = math.rad({float(angle["az"])})
local el = math.rad({float(angle["el"])})
local dist = math.max(5.5, radius * {float(angle["dist"])})
local camPos = center + Vector3.new(
    math.cos(el) * math.sin(az) * dist,
    math.sin(el) * dist,
    math.cos(el) * math.cos(az) * dist
)

cam.CameraType = Enum.CameraType.Scriptable
cam.FieldOfView = {float(angle["fov"])}
cam.CFrame = CFrame.lookAt(camPos, center)
task.wait(0.12)

local cf = cam.CFrame
local vp = cam.ViewportSize
local vw = math.max(1, vp.X)
local vh = math.max(1, vp.Y)

local function vec3(v)
    return {{math.floor(v.X * 1000 + 0.5) / 1000, math.floor(v.Y * 1000 + 0.5) / 1000, math.floor(v.Z * 1000 + 0.5) / 1000}}
end

local function convexHull2D(pts)
    if #pts <= 3 then return pts end
    table.sort(pts, function(a, b)
        if a[1] == b[1] then return a[2] < b[2] end
        return a[1] < b[1]
    end)
    local function cross(o, a, b)
        return (a[1] - o[1]) * (b[2] - o[2]) - (a[2] - o[2]) * (b[1] - o[1])
    end
    local lower = {{}}
    for _, p in ipairs(pts) do
        while #lower >= 2 and cross(lower[#lower - 1], lower[#lower], p) <= 0 do table.remove(lower) end
        table.insert(lower, p)
    end
    local upper = {{}}
    for i = #pts, 1, -1 do
        local p = pts[i]
        while #upper >= 2 and cross(upper[#upper - 1], upper[#upper], p) <= 0 do table.remove(upper) end
        table.insert(upper, p)
    end
    table.remove(lower)
    table.remove(upper)
    for _, p in ipairs(upper) do table.insert(lower, p) end
    return lower
end

local function projectPart(p)
    local hx, hy, hz = p.Size.X * 0.5, p.Size.Y * 0.5, p.Size.Z * 0.5
    local minU, minV, maxU, maxV = 2, 2, -1, -1
    local pts = {{}}
    local cs = cam:WorldToViewportPoint(p.Position)
    if cs.Z <= 0.1 then return nil end
    for _, sx in ipairs({{-1, 1}}) do
        for _, sy in ipairs({{-1, 1}}) do
            for _, sz in ipairs({{-1, 1}}) do
                local corner = p.CFrame:PointToWorldSpace(Vector3.new(sx * hx, sy * hy, sz * hz))
                local sp = cam:WorldToViewportPoint(corner)
                if sp.Z > 0.05 then
                    local u = math.clamp(sp.X / vw, 0, 1)
                    local v = math.clamp(sp.Y / vh, 0, 1)
                    if u < minU then minU = u end
                    if v < minV then minV = v end
                    if u > maxU then maxU = u end
                    if v > maxV then maxV = v end
                    table.insert(pts, {{math.floor(u * 10000) / 10000, math.floor(v * 10000) / 10000}})
                end
            end
        end
    end
    if #pts < 3 or (maxU - minU) < 0.015 or (maxV - minV) < 0.015 then return nil end
    local realFull = p:GetAttribute("_GAS_RealPath") or p:GetFullName()
    return {{
        name = p.Name,
        fullName = realFull,
        realFullName = realFull,
        className = p.ClassName,
        material = tostring(p.Material):gsub("^Enum%.Material%.", ""),
        worldPos = vec3(p.Position),
        worldSize = vec3(p.Size),
        box = {{math.floor(minU * 10000) / 10000, math.floor(minV * 10000) / 10000, math.floor(maxU * 10000) / 10000, math.floor(maxV * 10000) / 10000}},
        partHulls = {{convexHull2D(pts)}},
        depth = math.floor(cs.Z * 100) / 100,
    }}
end

local parts = {{}}
if clone:IsA("BasePart") and clone.Transparency < 0.95 then table.insert(parts, clone) end
for _, d in ipairs(clone:GetDescendants()) do
    if d:IsA("BasePart") and d.Transparency < 0.95 then table.insert(parts, d) end
end
table.sort(parts, function(a, b) return a.Size.Magnitude > b.Size.Magnitude end)

local objects = {{}}
for i = 1, math.min(28, #parts) do
    local entry = projectPart(parts[i])
    if entry then table.insert(objects, entry) end
end
table.sort(objects, function(a, b) return a.depth < b.depth end)

return "@@GAS_JSON@@" .. HttpService:JSONEncode({{
    ok = true,
    camera = {{
        pos = vec3(cf.Position),
        right = vec3(cf.RightVector),
        up = vec3(cf.UpVector),
        look = vec3(cf.LookVector),
        fov = cam.FieldOfView,
        viewportWidth = vw,
        viewportHeight = vh,
    }},
    objects = objects,
}}) .. "@@END_GAS_JSON@@"
"""


def build_isolate_cleanup_luau(saved_camera: dict[str, Any] | None) -> str:
    """Remove the temporary isolated stage and restore exact original Studio camera."""
    restore_block = ""
    if saved_camera and "pos" in saved_camera:
        p = saved_camera["pos"]
        r = saved_camera["right"]
        u = saved_camera["up"]
        l = saved_camera["look"]
        fov = float(saved_camera.get("fov") or 70.0)
        restore_block = f"""
local cam = workspace.CurrentCamera
if cam then
    cam.CameraType = Enum.CameraType.Scriptable
    cam.FieldOfView = {fov}
    cam.CFrame = CFrame.fromMatrix(
        Vector3.new({p[0]}, {p[1]}, {p[2]}),
        Vector3.new({r[0]}, {r[1]}, {r[2]}),
        Vector3.new({u[0]}, {u[1]}, {u[2]}),
        Vector3.new({-l[0]}, {-l[1]}, {-l[2]})
    )
    task.wait(0.05)
    cam.CameraType = Enum.CameraType.Fixed
end
"""
    return f"""
local HttpService = game:GetService("HttpService")
local stage = workspace:FindFirstChild("__GAS_ISOLATE_STAGE__")
if stage then stage:Destroy() end
{restore_block}
return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, cleaned = true}}) .. "@@END_GAS_JSON@@"
"""


async def isolate_render_studio_model(
    bridge: StudioBridge,
    project_id: str,
    project_root: Path | None = None,
    *,
    target_path: str = "",
    query: str = "",
    source_snapshot_id: str = "",
    studio_id: str | None = None,
) -> dict[str, Any]:
    """Non-destructively clone target Studio model onto a clean turntable stage, capture 4 views + sub-part silhouettes, and restore scene."""
    setup = await bridge.execute_luau(
        build_isolate_stage_setup_luau(target_path=target_path, query=query),
        studio_id=studio_id,
        timeout=30,
    )
    if not isinstance(setup, dict) or not setup.get("ok"):
        raise RuntimeError(str((setup or {}).get("error") or f"模型隔离渲染初始化失败: {setup}"))

    saved_cam = setup.get("savedCamera")
    center = setup.get("center") or [0.0, 8004.0, 0.0]
    radius = float(setup.get("radius") or 6.0)
    target_name = str(setup.get("targetName") or "SelectedModel")
    target_full = str(setup.get("targetFullName") or target_path or target_name)
    size_studs = setup.get("sizeStuds") or [0, 0, 0]
    part_count = int(setup.get("partCount") or 0)
    mesh_count = int(setup.get("meshPartCount") or 0)
    materials = setup.get("materials") or []
    part_summaries = setup.get("partSummaries") or []

    snap_dir = SNAPSHOTS_DIR / project_id
    snap_dir.mkdir(parents=True, exist_ok=True)
    sheet_id = f"snapiso_{uuid.uuid4().hex[:10]}"

    view_payloads: list[dict[str, Any]] = []
    sheet_inputs: list[tuple[str, Path]] = []

    try:
        for angle in ISOLATE_ANGLES:
            ang_meta = await bridge.execute_luau(
                build_isolate_angle_luau(angle, center, radius),
                studio_id=studio_id,
                timeout=25,
            )
            if not isinstance(ang_meta, dict) or not ang_meta.get("ok"):
                continue
            vid = f"snapiso_{uuid.uuid4().hex[:10]}"
            vpath = snap_dir / f"{vid}.png"
            await bridge.capture_image(vpath, studio_id=studio_id)
            with Image.open(vpath) as im:
                ang_meta["imageWidth"], ang_meta["imageHeight"] = im.size

            raw_objs = ang_meta.get("objects") or []
            regions = _default_regions_from_objects(raw_objs)
            try:
                regions = refine_regions_with_contours(vpath, regions, studio_objects=raw_objs)
            except Exception:
                pass
            if not regions:
                from .visual_parser import fallback_local_regions
                regions = fallback_local_regions(vpath, content_kind="modeling")

            view_payloads.append(
                {
                    "snapshot_id": vid,
                    "angleKey": angle["key"],
                    "angleLabel": angle["label"],
                    "title": f"单模型检查 · {target_name} ({angle['label']})",
                    "image_path": str(vpath),
                    "meta": ang_meta,
                    "regions": regions,
                }
            )
            sheet_inputs.append((angle["label"], vpath))
    finally:
        try:
            await asyncio.wait_for(
                asyncio.shield(bridge.execute_luau(build_isolate_cleanup_luau(saved_cam), studio_id=studio_id, timeout=15)),
                timeout=8.0,
            )
        except Exception:
            pass

    if not view_payloads:
        raise RuntimeError("隔离渲染未能拍到有效视角，请确认 Roblox Studio 视口已开启。")

    sheet_path = snap_dir / f"{sheet_id}.png"
    subtitle = f"{size_studs[0]} x {size_studs[1]} x {size_studs[2]} studs  |  {part_count} parts ({mesh_count} MeshParts)"
    render_four_view_inspection_sheet(
        sheet_inputs,
        sheet_path,
        title=f"ISOLATED MODEL: {target_name}",
        subtitle=subtitle,
    )

    # Optionally mirror inspection sheet into project's docs/design/inspections for permanent canvas archive
    archived_rel = ""
    if project_root and project_root.is_dir():
        try:
            safe_slug = re.sub(r"[^A-Za-z0-9_\-]+", "_", target_name).strip("_")[:48] or "model"
            insp_dir = project_root / "docs" / "design" / "inspections"
            insp_dir.mkdir(parents=True, exist_ok=True)
            dst_insp = insp_dir / f"{safe_slug}_inspect.png"
            shutil.copy2(sheet_path, dst_insp)
            archived_rel = f"docs/design/inspections/{dst_insp.name}"
        except Exception:
            archived_rel = ""

    views_manifest = [
        {
            "key": "sheet",
            "label": "四视图总览",
            "snapshotId": sheet_id,
        }
    ] + [
        {
            "key": vp["angleKey"],
            "label": vp["angleLabel"],
            "snapshotId": vp["snapshot_id"],
        }
        for vp in view_payloads
    ]

    isolation_meta = {
        "targetName": target_name,
        "targetFullName": target_full,
        "className": setup.get("className") or "Model",
        "sizeStuds": size_studs,
        "partCount": part_count,
        "meshPartCount": mesh_count,
        "materials": materials,
        "partSummaries": part_summaries,
        "sourceSnapshotId": source_snapshot_id,
        "archivedDesignPath": archived_rel,
        "sheetSnapshotId": sheet_id,
        "views": views_manifest,
    }

    # Attach shared isolation manifest onto every view & the 4-view overview sheet
    for vp in view_payloads:
        vp["meta"]["isolation"] = {**isolation_meta, "activeViewKey": vp["angleKey"]}

    sheet_regions = []
    try:
        from .visual_parser import fallback_local_regions
        sheet_regions = fallback_local_regions(sheet_path, content_kind="modeling")
        for r in sheet_regions:
            r["fullName"] = target_full
    except Exception:
        sheet_regions = []

    sheet_payload = {
        "snapshot_id": sheet_id,
        "title": f"单独渲染检查 · {target_name}",
        "image_path": str(sheet_path),
        "meta": {
            "sourcePath": archived_rel or f"inspections/{sheet_id}.png",
            "objects": [],
            "isolation": {**isolation_meta, "activeViewKey": "sheet"},
        },
        "regions": sheet_regions,
    }
    return {
        "sheet_payload": sheet_payload,
        "view_payloads": view_payloads,
        "isolation": isolation_meta,
    }


def _studio_has_client(state: Any) -> bool:
    """Check flexibly whether StudioMCP get_studio_state reports live Play Client datamodel."""
    if isinstance(state, dict):
        dms = state.get("available_datamodel_types") or state.get("datamodel_types") or state.get("dataModelTypes") or []
        if isinstance(dms, list) and any(str(x).lower() == "client" for x in dms):
            return True
        if state.get("is_playing") or state.get("isPlaying") or str(state.get("state") or "").lower() in ("playing", "running"):
            return True
    txt = json.dumps(state, ensure_ascii=False).lower() if state is not None else ""
    return '"client"' in txt or "playing" in txt


def _extract_console_lines(raw_console: Any) -> list[str]:
    """Normalize get_console_output responses into a clean list of non-empty lines."""
    if isinstance(raw_console, dict):
        lines_raw: Any = None
        found_key = False
        for k in ("lines", "output", "logs", "messages"):
            if k in raw_console and raw_console[k] is not None:
                lines_raw = raw_console[k]
                found_key = True
                break
        if found_key:
            if isinstance(lines_raw, list):
                return [str(x).strip() for x in lines_raw if str(x).strip()]
            return [ln.strip() for ln in str(lines_raw).splitlines() if ln.strip()]
        explicit_errs = raw_console.get("errors")
        if isinstance(explicit_errs, list):
            return [str(x).strip() for x in explicit_errs if str(x).strip()]
        return []
    if isinstance(raw_console, list):
        return [str(x).strip() for x in raw_console if str(x).strip()]
    return [ln.strip() for ln in str(raw_console or "").splitlines() if ln.strip()]


def _diff_console_lines(before: list[str], after: list[str]) -> list[str]:
    """Return only console lines newly emitted after the pre-playtest baseline."""
    if not before:
        return list(after)
    if not after:
        return []
    n_b = len(before)
    if len(after) >= n_b and after[:n_b] == before:
        return after[n_b:]
    # Rolling ring-buffer overlap: find longest suffix of `before` matching prefix of `after`
    max_ov = min(n_b, len(after))
    for k in range(max_ov, 0, -1):
        if before[n_b - k :] == after[:k]:
            return after[k:]
    # Fallback multiset subtraction preserving chronological order
    counts: dict[str, int] = {}
    for ln in before:
        counts[ln] = counts.get(ln, 0) + 1
    delta: list[str] = []
    for ln in after:
        c = counts.get(ln, 0)
        if c > 0:
            counts[ln] = c - 1
        else:
            delta.append(ln)
    return delta


def _parse_console_diagnostics(raw_console: Any) -> tuple[list[str], list[str], list[str]]:
    """Extract runtime error lines, warning lines, and clean tail lines from get_console_output."""
    lines = _extract_console_lines(raw_console)
    errors: list[str] = []
    warnings: list[str] = []
    for ln in lines:
        low = ln.lower()
        if any(tok in low for tok in ("error", "exception", "stack begin", "script timeout", "attempt to ", "not a valid member")):
            errors.append(ln[:260])
        elif any(tok in low for tok in ("warn", "infinite yield", "deprecated")):
            warnings.append(ln[:260])
    return errors[-20:], warnings[-20:], lines[-35:]


async def capture_studio_motion_preview(
    bridge: StudioBridge,
    project_id: str,
    project_root: Path | None = None,
    *,
    target_path: str = "",
    query: str = "",
    step_luau: str = "",
    frame_count: int = 8,
    interval_sec: float = 0.18,
    in_playtest: bool = False,
    title: str = "",
    studio_id: str | None = None,
) -> dict[str, Any]:
    """Capture N dynamic animation/turntable frames -> Animated WebP preview + 2x4 Contact Sheet PNG."""
    n_frames = max(4, min(10, int(frame_count)))
    dt = max(0.08, min(1.5, float(interval_sec)))
    snap_dir = SNAPSHOTS_DIR / project_id
    snap_dir.mkdir(parents=True, exist_ok=True)

    captured_frames: list[tuple[str, Path]] = []
    target_name = Path(target_path.replace(".", "/")).name if target_path else (query or "DynamicMotion")
    target_full = target_path or query or "Workspace"
    motion_mode = "playtest_live" if in_playtest else "edit_motion"
    started_play_here = False
    setup: dict[str, Any] | None = None
    saved_cam = None

    try:
        if in_playtest:
            st = await bridge.get_studio_state(studio_id=studio_id)
            if not _studio_has_client(st):
                await bridge.start_stop_play(True, studio_id=studio_id)
                started_play_here = True
                for _ in range(25):
                    await asyncio.sleep(0.45)
                    st2 = await bridge.get_studio_state(studio_id=studio_id)
                    if _studio_has_client(st2):
                        break
                await asyncio.sleep(0.8)
            if step_luau.strip():
                await bridge.execute_luau(step_luau, studio_id=studio_id, datamodel_type="Client", timeout=25)
                await asyncio.sleep(0.15)
            for idx in range(n_frames):
                fid = f"snapmot_{uuid.uuid4().hex[:10]}"
                fpath = snap_dir / f"{fid}.png"
                await bridge.capture_image(fpath, studio_id=studio_id)
                captured_frames.append((f"F{idx + 1} · {idx * dt:.2f}s", fpath))
                if idx + 1 < n_frames:
                    await asyncio.sleep(dt)
        else:
            if target_path or query:
                setup = await bridge.execute_luau(
                    build_isolate_stage_setup_luau(target_path=target_path, query=query),
                    studio_id=studio_id,
                    timeout=30,
                )
            if isinstance(setup, dict) and setup.get("ok"):
                saved_cam = setup.get("savedCamera")
                center = setup.get("center") or [0.0, 8004.0, 0.0]
                radius = float(setup.get("radius") or 6.0)
                target_name = str(setup.get("targetName") or target_name)
                target_full = str(setup.get("targetFullName") or target_full)

                for idx in range(n_frames):
                    phase = idx / max(1, n_frames - 1)
                    ang_deg = round((idx / n_frames) * 360.0, 1)
                    step_code = (
                        f"local stage = workspace:FindFirstChild('__GAS_ISOLATE_STAGE__')\n"
                        f"local target = stage and (stage:FindFirstChild('__TARGET_CLONE__') or stage:FindFirstChildWhichIsA('Model'))\n"
                        f"local frameIdx, frameCount, phase = {idx + 1}, {n_frames}, {phase:.5f}\n"
                        + (
                            f"if target then\n{step_luau}\nend\n"
                            if step_luau.strip()
                            else (
                                # Sample any embedded KeyframeSequence onto Motor6D joints if present; also smooth camera orbit if no KeyframeSequence moves it
                                "local appliedKf = false\n"
                                "if target then\n"
                                "  local ks = target:FindFirstChildWhichIsA('KeyframeSequence', true)\n"
                                "  if ks then\n"
                                "    local kfs = ks:GetKeyframes()\n"
                                "    table.sort(kfs, function(a, b) return a.Time < b.Time end)\n"
                                "    if #kfs > 0 then\n"
                                "      local maxT = math.max(0.01, kfs[#kfs].Time)\n"
                                "      local t = phase * maxT\n"
                                "      local chosen = kfs[1]\n"
                                "      for _, k in ipairs(kfs) do if k.Time <= t then chosen = k end end\n"
                                "      local motors = {}\n"
                                "      for _, d in ipairs(target:GetDescendants()) do if d:IsA('Motor6D') and d.Part1 then motors[d.Part1.Name] = d end end\n"
                                "      for _, pose in ipairs(chosen:GetDescendants()) do\n"
                                "        if pose:IsA('Pose') and motors[pose.Name] then motors[pose.Name].Transform = pose.CFrame; appliedKf = true end\n"
                                "      end\n"
                                "    end\n"
                                "  end\n"
                                "end\n"
                            )
                        )
                    )
                    await bridge.execute_luau(step_code, studio_id=studio_id, timeout=20)
                    orbit_angle = {
                        "key": f"m_{idx}",
                        "label": f"帧 {idx + 1}/{n_frames}",
                        "az": 32.0 if step_luau.strip() else (28.0 + ang_deg),
                        "el": 18.0,
                        "dist": 2.35,
                        "fov": 44.0,
                    }
                    await bridge.execute_luau(build_isolate_angle_luau(orbit_angle, center, radius), studio_id=studio_id, timeout=20)
                    fid = f"snapmot_{uuid.uuid4().hex[:10]}"
                    fpath = snap_dir / f"{fid}.png"
                    await bridge.capture_image(fpath, studio_id=studio_id)
                    label = f"{int(phase * 100)}%" if step_luau.strip() else f"{int(ang_deg)}° · F{idx + 1}"
                    captured_frames.append((label, fpath))
            else:
                motion_mode = "scene_step"
                for idx in range(n_frames):
                    if step_luau.strip():
                        phase = idx / max(1, n_frames - 1)
                        await bridge.execute_luau(
                            f"local frameIdx, frameCount, phase = {idx + 1}, {n_frames}, {phase:.5f}\n{step_luau}",
                            studio_id=studio_id,
                            timeout=20,
                        )
                    else:
                        await asyncio.sleep(dt)
                    fid = f"snapmot_{uuid.uuid4().hex[:10]}"
                    fpath = snap_dir / f"{fid}.png"
                    await bridge.capture_image(fpath, studio_id=studio_id)
                    captured_frames.append((f"F{idx + 1}/{n_frames}", fpath))
    finally:
        if started_play_here:
            try:
                await asyncio.wait_for(
                    asyncio.shield(bridge.start_stop_play(False, studio_id=studio_id)),
                    timeout=8.0,
                )
            except Exception:
                pass
        if isinstance(setup, dict) and setup.get("ok"):
            try:
                await asyncio.wait_for(
                    asyncio.shield(bridge.execute_luau(build_isolate_cleanup_luau(saved_cam), studio_id=studio_id, timeout=15)),
                    timeout=8.0,
                )
            except Exception:
                pass

    if not captured_frames:
        raise RuntimeError("未能采集到动作动态帧。")

    anim_id = f"snapdyn_{uuid.uuid4().hex[:10]}"
    sheet_id = f"snapstrip_{uuid.uuid4().hex[:10]}"
    anim_path = snap_dir / f"{anim_id}.webp"
    sheet_path = snap_dir / f"{sheet_id}.png"
    view_title = title.strip() or f"动态动作检验 · {target_name}"

    try:
        await asyncio.to_thread(
            render_motion_strip_and_animated_preview,
            captured_frames,
            sheet_path,
            anim_path,
            title=f"DYNAMIC MOTION: {target_name}",
            subtitle=f"{len(captured_frames)} frames ({motion_mode})",
            frame_duration_ms=max(120, int(dt * 1000)),
        )
    finally:
        # Clean up intermediate temp frame PNGs to prevent unbounded disk growth
        for _lbl, fpath in captured_frames:
            try:
                if fpath.is_file() and fpath.name.startswith("snapmot_"):
                    fpath.unlink()
            except OSError:
                pass

    archived_anim_rel = ""
    archived_sheet_rel = ""
    if project_root and project_root.is_dir():
        try:
            safe_slug = re.sub(r"[^A-Za-z0-9_\-]+", "_", target_name).strip("_")[:42] or "motion"
            insp_dir = project_root / "docs" / "design" / "inspections"
            insp_dir.mkdir(parents=True, exist_ok=True)
            dst_anim = insp_dir / f"{safe_slug}_motion.webp"
            dst_sheet = insp_dir / f"{safe_slug}_motion_sheet.png"
            shutil.copy2(anim_path, dst_anim)
            shutil.copy2(sheet_path, dst_sheet)
            archived_anim_rel = f"docs/design/inspections/{dst_anim.name}"
            archived_sheet_rel = f"docs/design/inspections/{dst_sheet.name}"
        except Exception:
            pass

    from .visual_parser import fallback_local_regions
    sheet_regions = await asyncio.to_thread(fallback_local_regions, sheet_path, content_kind="modeling")
    anim_meta = {
        "sourcePath": archived_anim_rel or f"inspections/{anim_id}.webp",
        "motion": {
            "targetName": target_name,
            "targetFullName": target_full,
            "mode": motion_mode,
            "frameCount": len(captured_frames),
            "sheetSnapshotId": sheet_id,
            "archivedAnimPath": archived_anim_rel,
            "archivedSheetPath": archived_sheet_rel,
        },
        "objects": [],
    }
    sheet_meta = {
        "sourcePath": archived_sheet_rel or f"inspections/{sheet_id}.png",
        "motion": {**anim_meta["motion"], "animSnapshotId": anim_id},
        "objects": [],
    }

    return {
        "anim_payload": {
            "snapshot_id": anim_id,
            "title": view_title,
            "image_path": str(anim_path),
            "meta": anim_meta,
            "regions": [],
        },
        "sheet_payload": {
            "snapshot_id": sheet_id,
            "title": f"{view_title}（关键帧分解）",
            "image_path": str(sheet_path),
            "meta": sheet_meta,
            "regions": sheet_regions,
        },
        "motion": anim_meta["motion"],
    }


async def verify_studio_gameplay(
    bridge: StudioBridge,
    project_id: str,
    project_root: Path | None = None,
    *,
    test_goal: str = "实机运行玩法与交互自检",
    navigate_to: str = "",
    key_actions: list[dict[str, Any]] | None = None,
    client_test_luau: str = "",
    server_test_luau: str = "",
    capture_motion: bool = True,
    stop_after: bool = True,
    studio_id: str | None = None,
) -> dict[str, Any]:
    """Run live Playtest verification: boot Client+Server, execute probes, capture boot/action/motion frames & inspect console."""
    snap_dir = SNAPSHOTS_DIR / project_id
    snap_dir.mkdir(parents=True, exist_ok=True)
    started_here = False
    probe_results: dict[str, Any] = {}
    frames: list[tuple[str, Path]] = []

    before_console_lines: list[str] = []
    try:
        st = await bridge.get_studio_state(studio_id=studio_id)
        if not _studio_has_client(st):
            try:
                pre_console = await bridge.get_console_output(studio_id=studio_id)
                before_console_lines = _extract_console_lines(pre_console)
                probe_results["preExistingConsoleLines"] = len(before_console_lines)
            except Exception:
                before_console_lines = []
            start_res = await bridge.start_stop_play(True, studio_id=studio_id)
            probe_results["startPlay"] = start_res
            started_here = True
            ready = False
            for _ in range(24):
                await asyncio.sleep(0.5)
                st2 = await bridge.get_studio_state(studio_id=studio_id)
                if _studio_has_client(st2):
                    ready = True
                    break
            probe_results["clientReady"] = ready
            if ready:
                await asyncio.sleep(0.8)
            else:
                probe_results["clientError"] = "Playtest 未能在 12s 内进入 Client/Server 运行态（Studio 可能处于编辑态弹窗、未聚焦或云端同步中）"
        else:
            probe_results["clientReady"] = True

        # 1. Boot / HUD initial screenshot
        boot_id = f"snapplay_{uuid.uuid4().hex[:10]}"
        boot_path = snap_dir / f"{boot_id}.png"
        await bridge.capture_image(boot_path, studio_id=studio_id)
        frames.append(("首屏状态", boot_path))

        if probe_results.get("clientReady"):
            # 2. Optional Server probe
            if server_test_luau.strip():
                probe_results["serverTest"] = await bridge.execute_luau(
                    server_test_luau, studio_id=studio_id, datamodel_type="Server", timeout=25
                )

            # 3. Optional Character Navigation
            if navigate_to.strip():
                probe_results["navigation"] = await bridge.character_navigation(
                    instance_path=navigate_to.strip(), studio_id=studio_id
                )
                mid_path = snap_dir / f"snapplay_{uuid.uuid4().hex[:10]}.png"
                await bridge.capture_image(mid_path, studio_id=studio_id)
                frames.append(("角色移动后", mid_path))

            # 4. Optional Keyboard Actions
            if key_actions:
                probe_results["keyboardInput"] = await bridge.user_keyboard_input(
                    key_actions, datamodel_type="Client", studio_id=studio_id
                )
                await asyncio.sleep(0.25)

            # 5. Optional Client probe
            if client_test_luau.strip():
                probe_results["clientTest"] = await bridge.execute_luau(
                    client_test_luau, studio_id=studio_id, datamodel_type="Client", timeout=25
                )

            # 6. Burst capture live action frames
            burst_n = 5 if capture_motion else 1
            for i in range(burst_n):
                fpath = snap_dir / f"snapplay_{uuid.uuid4().hex[:10]}.png"
                await bridge.capture_image(fpath, studio_id=studio_id)
                frames.append((f"交互帧 {i + 1}", fpath))
                if i + 1 < burst_n:
                    await asyncio.sleep(0.22)

        raw_console = await bridge.get_console_output(studio_id=studio_id)
        after_lines = _extract_console_lines(raw_console)
        delta_lines = _diff_console_lines(before_console_lines, after_lines)
        errors, warnings, tail = _parse_console_diagnostics(delta_lines)
        probe_results["newConsoleLines"] = len(delta_lines)
    finally:
        if started_here and stop_after:
            try:
                await asyncio.wait_for(
                    asyncio.shield(bridge.start_stop_play(False, studio_id=studio_id)),
                    timeout=8.0,
                )
            except Exception:
                pass

    passed = len(errors) == 0 and bool(probe_results.get("clientReady", True))
    sheet_id = f"snapplaystrip_{uuid.uuid4().hex[:10]}"
    anim_id = f"snapplayanim_{uuid.uuid4().hex[:10]}"
    sheet_path = snap_dir / f"{sheet_id}.png"
    anim_path = snap_dir / f"{anim_id}.webp"

    try:
        render_motion_strip_and_animated_preview(
            frames,
            sheet_path,
            anim_path,
            title=f"PLAYTEST VERIFY: {test_goal[:36]}",
            subtitle=f"{'PASS (0 Errors)' if passed else f'FAIL ({len(errors)} Errors)'} | {len(frames)} captures",
            frame_duration_ms=260,
        )
    finally:
        for _lbl, fpath in frames:
            try:
                if fpath.is_file() and fpath.name.startswith("snapplay_"):
                    fpath.unlink()
            except OSError:
                pass

    if project_root and project_root.is_dir():
        try:
            proof_dir = project_root / "docs" / "proof"
            proof_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sheet_path, proof_dir / "latest_playtest_verify_sheet.png")
            shutil.copy2(anim_path, proof_dir / "latest_playtest_verify.webp")
        except Exception:
            pass

    return {
        "ok": True,
        "passed": passed,
        "testGoal": test_goal,
        "errors": errors,
        "warnings": warnings,
        "consoleTail": tail,
        "probeResults": probe_results,
        "anim_payload": {
            "snapshot_id": anim_id,
            "title": f"玩法运行验证 · {'通过' if passed else '发现报错'}",
            "image_path": str(anim_path),
            "meta": {
                "gameplayVerify": {
                    "passed": passed,
                    "errorCount": len(errors),
                    "warningCount": len(warnings),
                    "errors": errors,
                    "probeResults": probe_results,
                    "sheetSnapshotId": sheet_id,
                },
                "motion": {"sheetSnapshotId": sheet_id, "animSnapshotId": anim_id, "targetName": test_goal, "frameCount": len(frames)},
                "objects": [],
            },
            "regions": [],
        },
        "sheet_payload": {
            "snapshot_id": sheet_id,
            "title": f"玩法检验分帧 · {test_goal[:24]}",
            "image_path": str(sheet_path),
            "meta": {
                "gameplayVerify": {
                    "passed": passed,
                    "errorCount": len(errors),
                    "warningCount": len(warnings),
                    "errors": errors,
                    "animSnapshotId": anim_id,
                },
                "motion": {"animSnapshotId": anim_id, "targetName": test_goal, "frameCount": len(frames)},
                "objects": [],
            },
            "regions": [],
        },
    }
