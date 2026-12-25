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

local function findNearestModel(inst)
    if not inst then return nil end
    local cur = inst
    while cur and cur ~= workspace and cur ~= game do
        if cur:IsA("Model") then return cur end
        cur = cur.Parent
    end
    return nil
end

local instToId = {}
local palette = {}
local nextId = 0

local function idForRoot(root, hitInst)
    if not root then return 0 end
    local existing = instToId[root]
    if existing then return existing end
    if nextId >= 64 then return 0 end
    nextId += 1
    instToId[root] = nextId
    local fp = root:GetFullName()
    local nearM = findNearestModel(hitInst or root)
    local entry = {
        id = nextId,
        candidateId = string.format("%02d", nextId),
        name = root.Name,
        fullName = fp,
        className = root.ClassName,
        childCount = root:IsA("Terrain") and 0 or #root:GetChildren(),
        hitPart = hitInst and hitInst:GetFullName() or nil,
        nearestModel = nearM and nearM:GetFullName() or nil,
        outerModel = root:IsA("Model") and fp or nil,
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
    return idForRoot(findOwnerRoot(hit.Instance), hit.Instance)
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


def build_smart_camera_luau(
    preset: str = "hero_34",
    target_path: str = "",
    fov: float = 52.0,
    *,
    scope: str = "object",
    min_distance: float = 0.0,
    sector_radius_hint: float = 145.0,
) -> str:
    """Position Studio CurrentCamera at a concept-art-friendly anti-occlusion viewpoint.

    When scope='sector', expands target_path from a single clicked prop (e.g. S4_WillowSpring_GlassAqueduct)
    to the ENTIRE sector/zone bounding box (matching sector prefix siblings or all models within sector_radius_hint),
    honors min_distance from the user's current sector shot, and lifts above local trees instead of collapsing inward.
    """
    valid_presets = ("hero_34", "hero_front", "eye_level", "overview_45", "top_overview", "side_flank", "back_reverse", "closeup")
    preset_clean = preset if preset in valid_presets else "hero_34"
    scope_clean = "sector" if scope == "sector" else "object"
    return f"""
local HttpService = game:GetService("HttpService")
local cam = workspace.CurrentCamera
if not cam then
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = false, error = "No CurrentCamera"}}) .. "@@END_GAS_JSON@@"
end

local preset = {json.dumps(preset_clean)}
local targetPath = {json.dumps(target_path or "")}
local scopeMode = {json.dumps(scope_clean)}
local minDistanceFloor = {float(max(0.0, min_distance)):.2f}
local sectorSearchRadius = {float(max(60.0, min(320.0, sector_radius_hint))):.1f}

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
local matchedSectorPrefix = ""
local sectorMemberCount = 0

local targetInst = findByPath(targetPath)
local seedCenter = nil
if targetInst and targetInst:IsA("Model") then
    local ok, bcf, bsize = pcall(function() return targetInst:GetBoundingBox() end)
    if ok and bsize.Magnitude > 0.5 then
        seedCenter = bcf.Position
        center = bcf.Position
        radius = math.max(10, bsize.Magnitude * 0.55)
    end
elseif targetInst and targetInst:IsA("BasePart") then
    seedCenter = targetInst.Position
    center = targetInst.Position
    radius = math.max(8, targetInst.Size.Magnitude * 0.6)
elseif targetInst and targetInst:IsA("Folder") then
    local minV, maxV, cnt = Vector3.new(1e9, 1e9, 1e9), Vector3.new(-1e9, -1e9, -1e9), 0
    for _, d in ipairs(targetInst:GetDescendants()) do
        if d:IsA("BasePart") and d.Transparency < 0.95 and d.Size.Magnitude < 600 then
            local p = d.Position
            minV = Vector3.new(math.min(minV.X, p.X), math.min(minV.Y, p.Y), math.min(minV.Z, p.Z))
            maxV = Vector3.new(math.max(maxV.X, p.X), math.max(maxV.Y, p.Y), math.max(maxV.Z, p.Z))
            cnt += 1
        end
    end
    if cnt > 0 then
        seedCenter = (minV + maxV) * 0.5
        center = seedCenter
        radius = math.clamp((maxV - minV).Magnitude * 0.52, 24, 240)
    end
end

if scopeMode == "sector" then
    -- Expand single clicked prop inside a sector to the ENTIRE sector's bounding hull!
    local minV = Vector3.new(1e9, 1e9, 1e9)
    local maxV = Vector3.new(-1e9, -1e9, -1e9)
    local function includeBox(pos, sz)
        local half = sz * 0.5
        local lo, hi = pos - half, pos + half
        minV = Vector3.new(math.min(minV.X, lo.X), math.min(minV.Y, lo.Y), math.min(minV.Z, lo.Z))
        maxV = Vector3.new(math.max(maxV.X, hi.X), math.max(maxV.Y, hi.Y), math.max(maxV.Z, hi.Z))
        sectorMemberCount += 1
    end

    if not seedCenter and cam then
        seedCenter = cam.Focus and cam.Focus.Position or (cam.CFrame.Position + cam.CFrame.LookVector * 80)
    end

    -- 1) Try matching named sector prefix (e.g. S4_WillowSpring_GlassAqueduct -> S4_WillowSpring_ or S4_)
    local prefixes = {{}}
    if targetInst then
        local nm = targetInst.Name
        local p2 = string.match(nm, "^([A-Za-z0-9]+_[A-Za-z0-9]+)_")
        if p2 and #p2 >= 4 then table.insert(prefixes, p2 .. "_") end
        local p1 = string.match(nm, "^([SsZzAa]%d+)_") or string.match(nm, "^(Sector%w+)_") or string.match(nm, "^(Zone%w+)_") or string.match(nm, "^(Area%w+)_")
        if p1 and #p1 >= 2 then table.insert(prefixes, p1 .. "_") end
    end

    for _, pref in ipairs(prefixes) do
        local tmpMin, tmpMax, tmpCnt = Vector3.new(1e9, 1e9, 1e9), Vector3.new(-1e9, -1e9, -1e9), 0
        local function scanPref(parent, depth)
            for _, ch in ipairs(parent:GetChildren()) do
                if ch:IsA("Terrain") or ch:IsA("Camera") or ch.Name == "__GAS_ISOLATE_STAGE__" then
                    -- skip
                elseif string.sub(ch.Name, 1, #pref) == pref then
                    if ch:IsA("Model") then
                        local okB, bcf, bsz = pcall(function() return ch:GetBoundingBox() end)
                        if okB and bsz.Magnitude > 0.5 and bsz.Magnitude < 550 then
                            local lo, hi = bcf.Position - bsz * 0.5, bcf.Position + bsz * 0.5
                            tmpMin = Vector3.new(math.min(tmpMin.X, lo.X), math.min(tmpMin.Y, lo.Y), math.min(tmpMin.Z, lo.Z))
                            tmpMax = Vector3.new(math.max(tmpMax.X, hi.X), math.max(tmpMax.Y, hi.Y), math.max(tmpMax.Z, hi.Z))
                            tmpCnt += 1
                        end
                    elseif ch:IsA("BasePart") and ch.Size.Magnitude < 550 then
                        local lo, hi = ch.Position - ch.Size * 0.5, ch.Position + ch.Size * 0.5
                        tmpMin = Vector3.new(math.min(tmpMin.X, lo.X), math.min(tmpMin.Y, lo.Y), math.min(tmpMin.Z, lo.Z))
                        tmpMax = Vector3.new(math.max(tmpMax.X, hi.X), math.max(tmpMax.Y, hi.Y), math.max(tmpMax.Z, hi.Z))
                        tmpCnt += 1
                    end
                elseif ch:IsA("Folder") and depth < 3 then
                    scanPref(ch, depth + 1)
                end
            end
        end
        scanPref(workspace, 0)
        if tmpCnt >= 2 then
            minV, maxV, sectorMemberCount = tmpMin, tmpMax, tmpCnt
            matchedSectorPrefix = pref
            break
        end
    end

    -- 2) Also union nearby non-baseplate models within sectorSearchRadius of seedCenter so trees/ponds/cliffs without prefix stay in frame!
    if seedCenter then
        local function scanNear(parent, depth)
            for _, ch in ipairs(parent:GetChildren()) do
                if ch:IsA("Terrain") or ch:IsA("Camera") or ch.Name == "__GAS_ISOLATE_STAGE__" then
                    -- skip
                elseif ch:IsA("Folder") and depth < 2 then
                    scanNear(ch, depth + 1)
                elseif ch:IsA("Model") then
                    local okB, bcf, bsz = pcall(function() return ch:GetBoundingBox() end)
                    if okB and bsz.Magnitude > 1.5 and bsz.Magnitude < 360 then
                        local dXZ = (Vector3.new(bcf.Position.X, 0, bcf.Position.Z) - Vector3.new(seedCenter.X, 0, seedCenter.Z)).Magnitude
                        if dXZ <= sectorSearchRadius then
                            includeBox(bcf.Position, bsz)
                        end
                    end
                elseif ch:IsA("BasePart") and ch.Transparency < 0.95 and ch.Size.Magnitude > 3 and ch.Size.Magnitude < 280 then
                    local dXZ = (Vector3.new(ch.Position.X, 0, ch.Position.Z) - Vector3.new(seedCenter.X, 0, seedCenter.Z)).Magnitude
                    if dXZ <= sectorSearchRadius then
                        includeBox(ch.Position, ch.Size)
                    end
                end
            end
        end
        scanNear(workspace, 0)
    end

    if sectorMemberCount > 0 then
        center = (minV + maxV) * 0.5
        local spanXZ = math.max(maxV.X - minV.X, maxV.Z - minV.Z)
        local spanY = maxV.Y - minV.Y
        local diag = math.sqrt(spanXZ * spanXZ + spanY * spanY)
        radius = math.clamp(math.max(spanXZ * 0.58, diag * 0.48), 68, 250)
    elseif seedCenter then
        center = seedCenter
        radius = math.max(radius, 85)
    end
elseif not targetInst then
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
if scopeMode == "sector" then
    if preset == "eye_level" then
        azDeg, elDeg, distMult, outFov = 28, 12, 1.45, 62
    elseif preset == "hero_front" then
        azDeg, elDeg, distMult, outFov = 22, 22, 1.75, 58
    elseif preset == "overview_45" or preset == "top_overview" then
        azDeg, elDeg, distMult, outFov = 42, 52, 2.05, 58
    elseif preset == "side_flank" then
        azDeg, elDeg, distMult, outFov = 95, 20, 1.85, 54
    elseif preset == "back_reverse" then
        azDeg, elDeg, distMult, outFov = 208, 24, 1.85, 58
    elseif preset == "closeup" then
        azDeg, elDeg, distMult, outFov = 32, 18, 1.35, 50
    end
else
    if preset == "eye_level" then
        azDeg, elDeg, distMult, outFov = 28, 7, 1.55, 55
    elseif preset == "hero_front" then
        azDeg, elDeg, distMult, outFov = 22, 14, 1.95, 50
    elseif preset == "overview_45" or preset == "top_overview" then
        azDeg, elDeg, distMult, outFov = 40, 48, 2.55, 48
    elseif preset == "side_flank" then
        azDeg, elDeg, distMult, outFov = 92, 10, 2.25, 42
    elseif preset == "back_reverse" then
        azDeg, elDeg, distMult, outFov = 205, 16, 2.05, 52
    elseif preset == "closeup" then
        azDeg, elDeg, distMult, outFov = 32, 16, 1.35, 44
    end
end

local az = math.rad(azDeg)
local el = math.rad(elDeg)
local dist = math.max(16, radius * distMult, minDistanceFloor)
local offset = Vector3.new(
    math.cos(el) * math.sin(az) * dist,
    math.sin(el) * dist,
    math.cos(el) * math.cos(az) * dist
)
local desiredPos = center + offset
if preset == "eye_level" then
    desiredPos = Vector3.new(desiredPos.X, math.max(center.Y + 6.5, desiredPos.Y), desiredPos.Z)
end

-- Anti-occlusion: for single objects pull clear of blockers; for whole-sector shots NEVER collapse inward into the middle of the sector — lift camera up above tree canopies instead!
local rp = RaycastParams.new()
rp.FilterType = Enum.RaycastFilterType.Exclude
if targetInst then rp.FilterDescendantsInstances = {{targetInst}} end
local occluded = false
if scopeMode == "sector" then
    -- Check only immediate camera neighborhood (within 24 studs of lens) so interior landmarks don't cause false zoom-in
    local toCenter = (center - desiredPos)
    local nearHit = workspace:Raycast(desiredPos, toCenter.Unit * math.min(26, toCenter.Magnitude * 0.35), rp)
    if nearHit then
        occluded = true
        desiredPos = desiredPos + Vector3.new(0, 26, 0)
    end
else
    local dirVec = desiredPos - center
    local hit = workspace:Raycast(center + Vector3.new(0, 2, 0), dirVec, rp)
    if hit and hit.Distance < dirVec.Magnitude - 3 then
        occluded = true
        local safeDist = math.max(12, hit.Distance - 3.5)
        desiredPos = center + Vector3.new(0, 2, 0) + dirVec.Unit * safeDist + Vector3.new(0, 4.5, 0)
    end
end

cam.CameraType = Enum.CameraType.Scriptable
cam.FieldOfView = outFov
cam.CFrame = CFrame.lookAt(desiredPos, center)
task.wait(0.08)
cam.CameraType = Enum.CameraType.Custom

return "@@GAS_JSON@@" .. HttpService:JSONEncode({{
    ok = true,
    preset = preset,
    scope = scopeMode,
    matchedSectorPrefix = matchedSectorPrefix,
    sectorMemberCount = sectorMemberCount,
    occludedAdjusted = occluded,
    focus = {{math.floor(center.X*10)/10, math.floor(center.Y*10)/10, math.floor(center.Z*10)/10}},
    radius = math.floor(radius*10)/10,
    dist = math.floor(dist*10)/10,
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


MULTI_ANGLE_SCENE_VIEWS: list[dict[str, str]] = [
    {"key": "hero_front", "label": "主英雄视角 (Hero Front)", "preset": "hero_front"},
    {"key": "top_overview", "label": "45° 高空鸟瞰 (Top Overview)", "preset": "top_overview"},
    {"key": "side_flank", "label": "侧翼高低差剖面 (Side Elevation)", "preset": "side_flank"},
    {"key": "back_reverse", "label": "反向回望视角 (Back Reverse)", "preset": "back_reverse"},
]


def _overlay_side_elevation_ruler(image_path: Path, focus_y: float = 0.0, radius: float = 40.0) -> None:
    """Stamp crisp elevation ruler tick marks onto the right edge of side_flank shots for visual height judgment."""
    try:
        with Image.open(image_path) as im:
            rgb = im.convert("RGB")
            w, h = rgb.size
            draw = ImageDraw.Draw(rgb)
            rx = w - 74
            draw.rectangle([rx - 6, 10, w - 8, h - 10], fill=(16, 22, 32))
            draw.line([(rx, 24), (rx, h - 24)], fill=(96, 220, 255), width=2)
            half_span = max(12.0, min(80.0, radius * 0.75))
            ticks = [(-1.0, -half_span), (-0.5, -half_span * 0.5), (0.0, 0.0), (0.5, half_span * 0.5), (1.0, half_span)]
            for frac, dy in ticks:
                py = int(round((h * 0.5) - frac * (h * 0.38)))
                draw.line([(rx - 4, py), (rx + 10, py)], fill=(255, 224, 102), width=2)
                abs_y = focus_y + dy
                draw.text((rx + 14, py - 6), f"{abs_y:+.0f}s", fill=(235, 244, 255))
            rgb.save(image_path, format="PNG")
    except Exception:
        pass


def render_reference_vs_live_comparison_board(
    reference_image: Path,
    live_image: Path,
    out_path: Path,
    *,
    title: str = "REFERENCE vs LIVE STUDIO",
    subtitle: str = "",
) -> Path:
    """Compose a clean side-by-side (Left Reference | Right Live Capture) comparison PNG."""
    with Image.open(reference_image) as rim, Image.open(live_image) as lim:
        ref_rgb = rim.convert("RGB")
        live_rgb = lim.convert("RGB")
    cell_w, cell_h = 640, 440
    header_h = 52
    pad = 12
    canvas_w = cell_w * 2 + pad * 3
    canvas_h = header_h + cell_h + pad * 2
    board = Image.new("RGB", (canvas_w, canvas_h), (18, 22, 30))
    draw = ImageDraw.Draw(board)
    draw.rectangle([0, 0, canvas_w, header_h], fill=(24, 30, 42))
    draw.text((16, 8), title[:78], fill=(240, 246, 255))
    if subtitle:
        draw.text((16, 30), subtitle[:104], fill=(160, 178, 204))

    for idx, (lbl, im_obj) in enumerate((("REFERENCE CONCEPT", ref_rgb), ("LIVE REAL-TIME CAPTURE", live_rgb))):
        x0 = pad + idx * (cell_w + pad)
        y0 = header_h + pad
        draw.rectangle([x0, y0, x0 + cell_w, y0 + cell_h], fill=(28, 34, 46), outline=(56, 70, 92))
        draw.rectangle([x0, y0, x0 + cell_w, y0 + 26], fill=(36, 44, 60))
        draw.text((x0 + 10, y0 + 6), lbl, fill=(226, 238, 255))
        scale = min(cell_w / max(1, im_obj.width), (cell_h - 26) / max(1, im_obj.height))
        nw, nh = max(1, int(round(im_obj.width * scale))), max(1, int(round(im_obj.height * scale)))
        rs = im_obj.resize((nw, nh), Image.Resampling.LANCZOS)
        board.paste(rs, (x0 + (cell_w - nw) // 2, y0 + 26 + ((cell_h - 26) - nh) // 2))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    board.save(out_path, format="PNG")
    return out_path


_SECTOR_PROBE_LUAU_BODY = r"""
local HttpService = game:GetService("HttpService")
local ws = workspace
local cam = ws.CurrentCamera
if not cam then
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = false, error = "No CurrentCamera"}) .. "@@END_GAS_JSON@@"
end

local function findByPath(pathStr)
    if not pathStr or pathStr == "" then return nil end
    local cur = game
    for seg in string.gmatch(pathStr, "[^%.]+") do
        if seg == "Workspace" and cur == game then
            cur = ws
        else
            cur = cur:FindFirstChild(seg)
        end
        if not cur then return nil end
    end
    return cur
end

if baseLook.Magnitude < 1e-4 then
    baseLook = Vector3.new(0, -0.5, -0.866)
else
    baseLook = baseLook.Unit
end

local targetInst = findByPath(targetPath)
if not seedCenter and targetInst then
    if targetInst:IsA("Model") then
        local okB, bcf, bsz = pcall(function() return targetInst:GetBoundingBox() end)
        if okB and bsz.Magnitude > 0.5 then seedCenter = bcf.Position end
    elseif targetInst:IsA("BasePart") and not targetInst:IsA("Terrain") then
        seedCenter = targetInst.Position
    elseif targetInst:IsA("Folder") then
        local fMin, fMax, fCnt = Vector3.new(1e9, 1e9, 1e9), Vector3.new(-1e9, -1e9, -1e9), 0
        for _, d in ipairs(targetInst:GetDescendants()) do
            if d:IsA("BasePart") and not d:IsA("Terrain") and d.Transparency < 0.95 and d.Size.X < 450 and d.Size.Z < 450 then
                local p = d.Position
                fMin = Vector3.new(math.min(fMin.X, p.X), math.min(fMin.Y, p.Y), math.min(fMin.Z, p.Z))
                fMax = Vector3.new(math.max(fMax.X, p.X), math.max(fMax.Y, p.Y), math.max(fMax.Z, p.Z))
                fCnt += 1
            end
        end
        if fCnt > 0 then seedCenter = (fMin + fMax) * 0.5 end
    end
end

if not seedCenter then
    local rpC = RaycastParams.new()
    rpC.FilterType = Enum.RaycastFilterType.Exclude
    local hitC = ws:Raycast(basePos, baseLook * 1800, rpC)
    if hitC then
        seedCenter = hitC.Position
    else
        seedCenter = basePos + baseLook * 240
    end
end

local v0 = basePos - seedCenter
local baseDist = math.max(24.0, v0.Magnitude)
local horiz0 = math.sqrt(v0.X * v0.X + v0.Z * v0.Z)
local baseAz = math.atan2(v0.X, v0.Z)
local baseEl = math.atan2(v0.Y, math.max(1e-4, horiz0))

local vp = cam.ViewportSize
local aspect = (vp.X > 1 and vp.Y > 1) and (vp.X / vp.Y) or aspectFallback
local tanHalfY = math.tan(math.rad(fovDeg) * 0.5)
local tanHalfX = tanHalfY * aspect

-- 1) Build raycast filters:
--    ignoreSea: giant ocean/baseplate BaseParts ONLY (CRITICAL: NEVER exclude workspace.Terrain because Terrain:IsA("BasePart") == true!)
--    ignoreBridgeAndSea: additionally skips narrow bridges/docks/walkways/piers during island flood-fill so BFS NEVER leaks across a bridge to a neighboring island!
local ignoreSea = {}
local ignoreBridgeAndSea = {}
local function isBridgeLikeName(nm)
    return string.find(nm, "bridge", 1, true)
        or string.find(nm, "pier", 1, true)
        or string.find(nm, "dock", 1, true)
        or string.find(nm, "walkway", 1, true)
        or string.find(nm, "boardwalk", 1, true)
        or string.find(nm, "causeway", 1, true)
        or string.find(nm, "plank", 1, true)
end
for _, ch in ipairs(ws:GetDescendants()) do
    if ch:IsA("BasePart") and not ch:IsA("Terrain") then
        local nm = string.lower(ch.Name)
        local sz = ch.Size
        local isGiantSea = (sz.X > 450 or sz.Z > 450 or string.find(nm, "ocean", 1, true) or string.find(nm, "baseplate", 1, true))
        if isGiantSea then
            table.insert(ignoreSea, ch)
            table.insert(ignoreBridgeAndSea, ch)
        elseif isBridgeLikeName(nm) or (math.min(sz.X, sz.Z) < 30 and math.max(sz.X, sz.Z) > 26 and sz.Y < 16 and ch.Position.Y < seedCenter.Y + 45) then
            table.insert(ignoreBridgeAndSea, ch)
        end
    end
end

local rpFull = RaycastParams.new()
rpFull.FilterType = Enum.RaycastFilterType.Exclude
rpFull.FilterDescendantsInstances = ignoreSea

local rpLand = RaycastParams.new()
rpLand.FilterType = Enum.RaycastFilterType.Exclude
rpLand.FilterDescendantsInstances = ignoreBridgeAndSea

-- 2) Indoor / Cave / Roof Detection: only if solid roof sits overhead AND user's camera is ALSO beneath that roof
local isIndoor = false
local ceilingY = 1e9
local roofHit = ws:Raycast(seedCenter + Vector3.new(0, 2.5, 0), Vector3.new(0, 95, 0), rpFull)
if roofHit and roofHit.Instance then
    local rInst = roofHit.Instance
    local solidRoof = rInst:IsA("Terrain") or (rInst:IsA("BasePart") and rInst.Size.Magnitude > 14 and rInst.Transparency < 0.6)
    if solidRoof and basePos.Y < roofHit.Position.Y - 1.5 then
        isIndoor = true
        ceilingY = roofHit.Position.Y - 2.2
    end
end

local sectorKind = "open_mainland"
local matchedContainer = ""
local hullPts = {}
local minX, minY, minZ = seedCenter.X, seedCenter.Y, seedCenter.Z
local maxX, maxY, maxZ = seedCenter.X, seedCenter.Y, seedCenter.Z
local seaLevelY = seedCenter.Y - 68.0
local gridStep = math.clamp(math.floor(baseDist * 0.085), 8, 28)
local isBasin = false
local islandDetected = false

if isIndoor then
    sectorKind = "indoor"
    minX, maxX = seedCenter.X - 18, seedCenter.X + 18
    minZ, maxZ = seedCenter.Z - 18, seedCenter.Z + 18
    minY = seedCenter.Y
    maxY = math.max(seedCenter.Y + 8.0, ceilingY)
    -- 16 horizontal wall probes to bound the interior room accurately
    for i = 0, 15 do
        local a = (i / 16.0) * math.pi * 2
        local dir = Vector3.new(math.cos(a), 0, math.sin(a))
        local wh = ws:Raycast(seedCenter + Vector3.new(0, 4.0, 0), dir * 160, rpFull)
        local distW = wh and math.max(6.0, wh.Distance - 1.5) or math.min(60.0, baseDist * 0.9)
        local wp = seedCenter + dir * distW
        if wp.X < minX then minX = wp.X end
        if wp.X > maxX then maxX = wp.X end
        if wp.Z < minZ then minZ = wp.Z end
        if wp.Z > maxZ then maxZ = wp.Z end
        table.insert(hullPts, Vector3.new(wp.X, minY, wp.Z))
        table.insert(hullPts, Vector3.new(wp.X, maxY, wp.Z))
    end
elseif fitFlag then
    -- 3) Detect true ocean surface Y across 3 rings (so elevated mountain ponds/waterfalls stay part of land!)
    local minWaterY = 1e9
    local minFarY = 1e9
    local r1 = math.clamp(baseDist * 1.4, 340, 520)
    for _, rad in ipairs({r1, 750, 1150}) do
        for i = 0, 7 do
            local a = i * (math.pi / 4)
            local sx = seedCenter.X + math.cos(a) * rad
            local sz = seedCenter.Z + math.sin(a) * rad
            local h = ws:Raycast(Vector3.new(sx, seedCenter.Y + 350, sz), Vector3.new(0, -850, 0), rpLand)
            if h then
                if h.Material == Enum.Material.Water and h.Position.Y < minWaterY then
                    minWaterY = h.Position.Y
                end
                if h.Position.Y < minFarY then
                    minFarY = h.Position.Y
                end
            end
        end
    end
    seaLevelY = (minWaterY < 1e8) and minWaterY or ((minFarY < seedCenter.Y - 12) and minFarY or (seedCenter.Y - 68.0))
    local function isOceanHit(h)
        if not h then return true end
        if h.Material == Enum.Material.Water and h.Position.Y <= seaLevelY + 4.5 then return true end
        if h.Position.Y <= seaLevelY + 1.2 then return true end
        return false
    end

    -- 4) Adaptive-step Connected BFS Landmass Flood-Fill (anti-bridge-leak via rpLand)
    local maxGrid = 28
    local maxCells = 1200
    local visited = {}
    local landMap = {}
    local queue = {}
    local startGx, startGz = 0, 0
    local foundSeed = false
    for sr = 0, 4 do
        for gx = -sr, sr do
            for gz = -sr, sr do
                if not foundSeed then
                    local h = ws:Raycast(Vector3.new(seedCenter.X + gx * gridStep, seedCenter.Y + 380, seedCenter.Z + gz * gridStep), Vector3.new(0, -900, 0), rpLand)
                    if not isOceanHit(h) then
                        startGx, startGz = gx, gz
                        foundSeed = true
                    end
                end
            end
        end
        if foundSeed then break end
    end

    if foundSeed then
        visited[tostring(startGx) .. "," .. tostring(startGz)] = true
        table.insert(queue, {startGx, startGz})
    end

    minX, minY, minZ = 1e9, 1e9, 1e9
    maxX, maxY, maxZ = -1e9, -1e9, -1e9
    local waterEdges = 0
    local fenceEdges = 0
    local head = 1
    local cellList = {}

    while head <= #queue and #cellList < maxCells do
        local cur = queue[head]
        head += 1
        local gx, gz = cur[1], cur[2]
        local wx = seedCenter.X + gx * gridStep
        local wz = seedCenter.Z + gz * gridStep
        local h = ws:Raycast(Vector3.new(wx, seedCenter.Y + 380, wz), Vector3.new(0, -900, 0), rpLand)
        if not isOceanHit(h) then
            local p = h.Position
            landMap[tostring(gx) .. "," .. tostring(gz)] = p
            table.insert(cellList, {gx, gz, p})
            if p.X < minX then minX = p.X end
            if p.Y < minY then minY = p.Y end
            if p.Z < minZ then minZ = p.Z end
            if p.X > maxX then maxX = p.X end
            if p.Y > maxY then maxY = p.Y end
            if p.Z > maxZ then maxZ = p.Z end
            for _, nb in ipairs({{1,0}, {-1,0}, {0,1}, {0,-1}}) do
                local nx, nz = gx + nb[1], gz + nb[2]
                if math.abs(nx) > maxGrid or math.abs(nz) > maxGrid then
                    fenceEdges += 1
                else
                    local nkey = tostring(nx) .. "," .. tostring(nz)
                    if not visited[nkey] then
                        visited[nkey] = true
                        table.insert(queue, {nx, nz})
                    end
                end
            end
        else
            waterEdges += 1
        end
    end
    if #cellList >= maxCells then
        fenceEdges += 100
    end

    islandDetected = (#cellList >= 10) and (waterEdges >= 8) and (fenceEdges == 0 or (waterEdges / math.max(1, waterEdges + fenceEdges)) >= 0.62)

    if islandDetected then
        sectorKind = "island"
        local sumCenterY, cntCenter = 0.0, 0
        local sumRimY, cntRim = 0.0, 0
        local midX = (minX + maxX) * 0.5
        local midZ = (minZ + maxZ) * 0.5
        local radRef = math.max(30.0, math.max(maxX - minX, maxZ - minZ) * 0.28)
        for _, cell in ipairs(cellList) do
            local gx, gz, p = cell[1], cell[2], cell[3]
            -- Top headroom (+20 studs) for tall cherry/palm trees & landmarks
            table.insert(hullPts, Vector3.new(p.X, p.Y + 20.0, p.Z))
            local isShore = false
            for _, nb in ipairs({{1,0}, {-1,0}, {0,1}, {0,-1}}) do
                if not landMap[tostring(gx + nb[1]) .. "," .. tostring(gz + nb[2])] then
                    isShore = true
                    break
                end
            end
            if isShore then
                table.insert(hullPts, Vector3.new(p.X, math.max(seaLevelY, p.Y - 120.0), p.Z))
                sumRimY += p.Y
                cntRim += 1
            else
                local dC = math.sqrt((p.X - midX)^2 + (p.Z - midZ)^2)
                if dC <= radRef then
                    sumCenterY += p.Y
                    cntCenter += 1
                end
            end
        end
        if cntCenter >= 4 and cntRim >= 6 and (sumRimY / cntRim) > (sumCenterY / cntCenter) + 14.0 then
            isBasin = true
        end
    else
        -- 5) Seamless Mainland / Multi-Sector Continent: 2-Level Tight Container Match (Level 1 + Level 2 Folders/Models)
        local targetPrefix = ""
        if targetInst then
            local p1 = string.match(targetInst.Name, "^([SsZzAa]%d+)_") or string.match(targetInst.Name, "^([A-Za-z0-9]+_[A-Za-z0-9]+)_")
            if p1 then targetPrefix = string.lower(p1) end
        end
        local function isSectorKeyword(nm)
            return string.find(nm, "sector", 1, true)
                or string.find(nm, "zone", 1, true)
                or string.find(nm, "biome", 1, true)
                or string.find(nm, "area", 1, true)
                or string.find(nm, "island", 1, true)
                or string.find(nm, "village", 1, true)
                or string.find(nm, "town", 1, true)
                or string.find(nm, "arena", 1, true)
                or string.find(nm, "dungeon", 1, true)
                or string.find(nm, "stage", 1, true)
                or string.find(nm, "hub", 1, true)
                or string.find(nm, "meadow", 1, true)
                or string.find(nm, "highland", 1, true)
                or string.find(nm, "plaza", 1, true)
                or string.find(nm, "castle", 1, true)
                or string.find(nm, "harbor", 1, true)
                or (string.match(nm, "^s%d+_") ~= nil)
        end
        local candidates = {}
        for _, ch in ipairs(ws:GetChildren()) do
            if (ch:IsA("Folder") or ch:IsA("Model")) and not ch:IsA("Terrain") and ch.Name ~= "__GAS_ISOLATE_STAGE__" then
                table.insert(candidates, ch)
                if ch:IsA("Folder") and #ch:GetChildren() <= 40 then
                    for _, sub in ipairs(ch:GetChildren()) do
                        if (sub:IsA("Folder") or sub:IsA("Model")) and not sub:IsA("Terrain") then
                            table.insert(candidates, sub)
                        end
                    end
                end
            end
        end
        local bestPts = nil
        local bestScore = 1e9
        local bestName = ""
        local bResMin, bResMax = nil, nil
        for _, cand in ipairs(candidates) do
            local bMinX, bMinY, bMinZ = 1e9, 1e9, 1e9
            local bMaxX, bMaxY, bMaxZ = -1e9, -1e9, -1e9
            local cnt = 0
            for _, d in ipairs(cand:GetDescendants()) do
                if d:IsA("BasePart") and not d:IsA("Terrain") and d.Size.X < 450 and d.Size.Z < 450 and d.Transparency < 0.95 then
                    cnt += 1
                    local lo = d.Position - d.Size * 0.5
                    local hi = d.Position + d.Size * 0.5
                    if lo.X < bMinX then bMinX = lo.X end
                    if lo.Y < bMinY then bMinY = lo.Y end
                    if lo.Z < bMinZ then bMinZ = lo.Z end
                    if hi.X > bMaxX then bMaxX = hi.X end
                    if hi.Y > bMaxY then bMaxY = hi.Y end
                    if hi.Z > bMaxZ then bMaxZ = hi.Z end
                    if cnt >= 1800 then break end
                end
            end
            if cnt >= 6 and seedCenter.X >= bMinX - 24 and seedCenter.X <= bMaxX + 24 and seedCenter.Z >= bMinZ - 24 and seedCenter.Z <= bMaxZ + 24 then
                local spanXZ = math.max(bMaxX - bMinX, bMaxZ - bMinZ)
                if spanXZ >= 40 and spanXZ <= 900 then
                    local nmL = string.lower(cand.Name)
                    local mult = 1.0
                    if targetPrefix ~= "" and string.find(nmL, targetPrefix, 1, true) then
                        mult = 0.65
                    elseif isSectorKeyword(nmL) then
                        mult = 0.78
                    end
                    local sc = spanXZ * mult
                    if sc < bestScore then
                        bestScore = sc
                        bestName = cand.Name
                        bResMin = Vector3.new(bMinX, bMinY, bMinZ)
                        bResMax = Vector3.new(bMaxX, bMaxY + 14.0, bMaxZ)
                        bestPts = {
                            Vector3.new(bMinX, bMinY, bMinZ), Vector3.new(bMaxX, bMinY, bMinZ),
                            Vector3.new(bMinX, bMaxY + 14.0, bMinZ), Vector3.new(bMaxX, bMaxY + 14.0, bMinZ),
                            Vector3.new(bMinX, bMinY, bMaxZ), Vector3.new(bMaxX, bMinY, bMaxZ),
                            Vector3.new(bMinX, bMaxY + 14.0, bMaxZ), Vector3.new(bMaxX, bMaxY + 14.0, bMaxZ),
                        }
                    end
                end
            end
        end
        if bestPts and bResMin and bResMax then
            sectorKind = "continent_folder"
            matchedContainer = bestName
            hullPts = bestPts
            minX, minY, minZ = bResMin.X, bResMin.Y, bResMin.Z
            maxX, maxY, maxZ = bResMax.X, bResMax.Y, bResMax.Z
        else
            -- Open seamless mainland fallback: viewport-bounded terrain disc (never swallows whole continent!)
            sectorKind = "open_mainland"
            local discR = math.clamp(baseDist * 0.92, 65.0, 240.0)
            minX, minY, minZ = 1e9, 1e9, 1e9
            maxX, maxY, maxZ = -1e9, -1e9, -1e9
            local sumC, cntC, sumR, cntR = 0.0, 0, 0.0, 0
            for _, cell in ipairs(cellList) do
                local p = cell[3]
                local d2 = math.sqrt((p.X - seedCenter.X)^2 + (p.Z - seedCenter.Z)^2)
                if d2 <= discR then
                    table.insert(hullPts, Vector3.new(p.X, p.Y + 16.0, p.Z))
                    if p.X < minX then minX = p.X end
                    if p.Y < minY then minY = p.Y end
                    if p.Z < minZ then minZ = p.Z end
                    if p.X > maxX then maxX = p.X end
                    if p.Y > maxY then maxY = p.Y end
                    if p.Z > maxZ then maxZ = p.Z end
                    if d2 <= discR * 0.45 then
                        sumC += p.Y; cntC += 1
                    elseif d2 >= discR * 0.72 then
                        sumR += p.Y; cntR += 1
                    end
                end
            end
            if cntC >= 4 and cntR >= 6 and (sumR / cntR) > (sumC / cntC) + 14.0 then
                isBasin = true
            end
        end
    end
end

-- 6) Compute canonical elevation (Basin / Indoor / Standard relief)
local canonEl = elOverride
if canonEl == nil then
    if isIndoor then
        canonEl = math.clamp(baseEl, math.rad(12.0), math.rad(28.0))
    elseif isBasin then
        canonEl = math.clamp(baseEl, math.rad(40.0), math.rad(54.0))
    else
        canonEl = math.clamp(baseEl, math.rad(28.0), math.rad(48.0))
    end
end

local trueCenter = (#hullPts >= 4) and Vector3.new((minX + maxX) * 0.5, (minY + maxY) * 0.5, (minZ + maxZ) * 0.5) or seedCenter
local spanX = math.max(1.0, maxX - minX)
local spanY = math.max(1.0, maxY - minY)
local spanZ = math.max(1.0, maxZ - minZ)
local aspectRatio = math.max(spanX, spanZ) / math.min(spanX, spanZ)

-- 7) Exact pinhole perspective solver for any (azRad, elRad) with optional forcedDist for turntable consistency!
local function solveAngle(azRad, elRad, forcedDist)
    local lookDir = Vector3.new(
        math.cos(elRad) * math.sin(azRad),
        math.sin(elRad),
        math.cos(elRad) * math.cos(azRad)
    ).Unit
    local camLook = -lookDir
    local camRight = camLook:Cross(Vector3.new(0, 1, 0))
    if camRight.Magnitude < 1e-4 then camRight = Vector3.new(1, 0, 0) else camRight = camRight.Unit end
    local camUp = camRight:Cross(camLook).Unit

    local lookTarget = trueCenter
    local diag = Vector3.new(spanX, spanY, spanZ).Magnitude
    local dist = forcedDist or math.max(baseDist, diag * 0.85)
    local targetFillX = isIndoor and 0.80 or 0.85
    local targetFillY = isIndoor and 0.78 or 0.82

    if #hullPts >= 6 then
        local iters = forcedDist and 4 or 10
        for _ = 1, iters do
            local minNX, maxNX = 1e9, -1e9
            local minNY, maxNY = 1e9, -1e9
            local maxFront = -1e9
            for _, pt in ipairs(hullPts) do
                local rel = pt - lookTarget
                local front = rel:Dot(lookDir)
                if front > maxFront then maxFront = front end
                local depth = math.max(10.0, dist - front)
                local nx = rel:Dot(camRight) / (depth * tanHalfX)
                local ny = rel:Dot(camUp) / (depth * tanHalfY)
                if nx < minNX then minNX = nx end
                if nx > maxNX then maxNX = nx end
                if ny < minNY then minNY = ny end
                if ny > maxNY then maxNY = ny end
            end
            local midNX = (minNX + maxNX) * 0.5
            local midNY = (minNY + maxNY) * 0.5
            local halfX = math.max(0.05, (maxNX - minNX) * 0.5)
            local halfY = math.max(0.05, (maxNY - minNY) * 0.5)
            lookTarget = lookTarget + camRight * (midNX * dist * tanHalfX * 0.72) + camUp * (midNY * dist * tanHalfY * 0.72)
            if not forcedDist then
                local scale = math.max(halfX / targetFillX, halfY / targetFillY)
                dist = math.max(maxFront + 30.0, dist * (0.28 + 0.72 * scale))
            end
        end
    else
        dist = forcedDist or math.max(24.0, baseDist * distScaleFallback)
    end
    local pos = lookTarget + lookDir * dist
    return {pos = pos, target = lookTarget, dist = dist, azRad = azRad, elRad = elRad, occludedAdjusted = false}
end

-- 8) Full-Path Line-of-Sight (LOS) & Indoor Ceiling/Wall Anti-Occlusion
local sectorOuterR = math.sqrt((spanX * 0.5)^2 + (spanZ * 0.5)^2)
local function isOutdoorOccluded(pos, tgt)
    local vec = tgt - pos
    local d = vec.Magnitude
    if d < 12.0 then return false end
    -- Check if camera itself is embedded inside terrain/cliff (ray straight down from above camera)
    local aboveHit = ws:Raycast(pos + Vector3.new(0, 120, 0), Vector3.new(0, -124, 0), rpFull)
    if aboveHit and aboveHit.Position.Y > pos.Y - 2.0 then
        return true
    end
    -- Only flag EXTERNAL blockers strictly outside the target sector's own hull radius (never treat the sector's own front cliff as occlusion!)
    local extCheckDist = math.min(d * 0.55, math.max(24.0, d - sectorOuterR - 14.0))
    if extCheckDist >= 18.0 then
        local losHit = ws:Raycast(pos, vec.Unit * extCheckDist, rpFull)
        if losHit and losHit.Position.Y > tgt.Y - 10.0 then
            return true
        end
    end
    return false
end

local function applyLOS(sol, forcedDist)
    if isIndoor then
        local pos = sol.pos
        if pos.Y > ceilingY then
            pos = Vector3.new(pos.X, ceilingY, pos.Z)
            sol.occludedAdjusted = true
        end
        local dirOut = pos - sol.target
        if dirOut.Magnitude > 2.0 then
            local wh = ws:Raycast(sol.target, dirOut, rpFull)
            if wh and wh.Distance < dirOut.Magnitude - 1.5 then
                local safeD = math.max(6.0, wh.Distance - 2.5)
                pos = sol.target + dirOut.Unit * safeD
                sol.dist = safeD
                sol.occludedAdjusted = true
            end
        end
        sol.pos = pos
        return sol
    end
    if not isOutdoorOccluded(sol.pos, sol.target) then
        return sol
    end
    -- Lift elevation first (+12 deg, +22 deg) to clear neighboring mountains/trees without collapsing zoom!
    for _, addElDeg in ipairs({12.0, 22.0}) do
        local tryEl = math.min(math.rad(68.0), sol.elRad + math.rad(addElDeg))
        local cand = solveAngle(sol.azRad, tryEl, forcedDist)
        if not isOutdoorOccluded(cand.pos, cand.target) then
            cand.occludedAdjusted = true
            return cand
        end
    end
    -- Still blocked: slight azimuth sidestep (+12 deg, -12 deg) at +12 deg elevation
    for _, addAzDeg in ipairs({12.0, -12.0}) do
        local tryEl = math.min(math.rad(65.0), sol.elRad + math.rad(12.0))
        local cand = solveAngle(sol.azRad + math.rad(addAzDeg), tryEl, forcedDist)
        if not isOutdoorOccluded(cand.pos, cand.target) then
            cand.occludedAdjusted = true
            return cand
        end
    end
    -- Final safe lift so lens is never buried inside geometry
    sol.pos = sol.pos + Vector3.new(0, 36, 0)
    sol.occludedAdjusted = true
    return sol
end

-- 9) Hybrid Turntable Rule:
--    Round/Square sectors (aspectRatio < 1.45) -> uniform FIXED RADIUS across all 4 angles (1:1 turntable consistency!)
--    Elongated sectors (aspectRatio >= 1.45) -> per-angle exact fit (never clips broadside or shrinks narrow end!)
local orbitMode = isIndoor and "indoor_safe" or ((aspectRatio < 1.45) and "fixed_radius" or "elongated_fit")

local raw0 = solveAngle(baseAz, canonEl, nil)
local raw90 = solveAngle(baseAz + math.rad(90.0), canonEl, nil)
local raw180 = solveAngle(baseAz + math.rad(180.0), canonEl, nil)
local raw270 = solveAngle(baseAz + math.rad(270.0), canonEl, nil)

local fixedDist = math.max(raw0.dist, raw90.dist, raw180.dist, raw270.dist)
local useFixed = (orbitMode == "fixed_radius") and (#hullPts >= 6)

local sol0 = applyLOS(useFixed and solveAngle(baseAz, canonEl, fixedDist) or raw0, useFixed and fixedDist or nil)
local sol90 = applyLOS(useFixed and solveAngle(baseAz + math.rad(90.0), canonEl, fixedDist) or raw90, useFixed and fixedDist or nil)
local sol180 = applyLOS(useFixed and solveAngle(baseAz + math.rad(180.0), canonEl, fixedDist) or raw180, useFixed and fixedDist or nil)
local sol270 = applyLOS(useFixed and solveAngle(baseAz + math.rad(270.0), canonEl, fixedDist) or raw270, useFixed and fixedDist or nil)
local solTop = applyLOS(solveAngle(baseAz + math.rad(42.0), math.rad(isIndoor and 30.0 or 56.0), nil), nil)

local function packSol(s)
    return {
        pos = {math.floor(s.pos.X*10)/10, math.floor(s.pos.Y*10)/10, math.floor(s.pos.Z*10)/10},
        target = {math.floor(s.target.X*10)/10, math.floor(s.target.Y*10)/10, math.floor(s.target.Z*10)/10},
        dist = math.floor(s.dist*10)/10,
        elDeg = math.floor(math.deg(s.elRad)*10)/10,
        occludedAdjusted = s.occludedAdjusted,
    }
end

if applyDeltaDeg ~= nil then
    local chosen = sol0
    local normD = ((applyDeltaDeg % 360) + 360) % 360
    if math.abs(normD - 90) < 1 then
        chosen = sol90
    elseif math.abs(normD - 180) < 1 then
        chosen = sol180
    elseif math.abs(normD - 270) < 1 then
        chosen = sol270
    elseif math.abs(normD) >= 1 then
        chosen = applyLOS(solveAngle(baseAz + math.rad(applyDeltaDeg), canonEl, useFixed and fixedDist or nil), useFixed and fixedDist or nil)
    end
    cam.CameraType = Enum.CameraType.Scriptable
    cam.FieldOfView = fovDeg
    cam.CFrame = CFrame.lookAt(chosen.pos, chosen.target)
    task.wait(0.10)
    cam.CameraType = Enum.CameraType.Custom
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({
        ok = true,
        orbitDeltaDeg = applyDeltaDeg,
        sectorKind = sectorKind,
        orbitMode = orbitMode,
        matchedContainer = matchedContainer,
        isBasin = isBasin,
        aspectRatio = math.floor(aspectRatio * 100) / 100,
        islandDetected = islandDetected,
        hullCount = #hullPts,
        occludedAdjusted = chosen.occludedAdjusted,
        focus = {math.floor(chosen.target.X*10)/10, math.floor(chosen.target.Y*10)/10, math.floor(chosen.target.Z*10)/10},
        radius = math.floor(chosen.dist * 4.5) / 10,
        dist = math.floor(chosen.dist * 10) / 10,
        fixedDist = math.floor(fixedDist * 10) / 10,
        fov = fovDeg,
    }) .. "@@END_GAS_JSON@@"
end

return "@@GAS_JSON@@" .. HttpService:JSONEncode({
    ok = true,
    sectorKind = sectorKind,
    orbitMode = orbitMode,
    matchedContainer = matchedContainer,
    isBasin = isBasin,
    aspectRatio = math.floor(aspectRatio * 100) / 100,
    gridStep = gridStep,
    islandDetected = islandDetected,
    hullCount = #hullPts,
    fixedDist = math.floor(fixedDist * 10) / 10,
    canonElDeg = math.floor(math.deg(canonEl) * 10) / 10,
    fov = fovDeg,
    trueCenter = {math.floor(trueCenter.X*10)/10, math.floor(trueCenter.Y*10)/10, math.floor(trueCenter.Z*10)/10},
    span = {math.floor(spanX*10)/10, math.floor(spanY*10)/10, math.floor(spanZ*10)/10},
    angles = {
        deg_0 = packSol(sol0),
        deg_90 = packSol(sol90),
        deg_180 = packSol(sol180),
        deg_270 = packSol(sol270),
        top_56 = packSol(solTop),
    },
}) .. "@@END_GAS_JSON@@"
"""


def _build_sector_probe_header(
    center: list[float] | None,
    base_camera: dict[str, Any],
    *,
    target_path: str = "",
    el_override_deg: float | None = None,
    dist_scale: float = 1.18,
    fit_island_bounds: bool = True,
    apply_delta_deg: float | None = None,
) -> str:
    cp = base_camera.get("pos") or [0.0, 120.0, 160.0]
    lk = base_camera.get("look") or [0.0, -0.5, -0.866]
    fov = float(base_camera.get("fov") or 70.0)
    vw = max(1.0, float(base_camera.get("viewportWidth") or 1280.0))
    vh = max(1.0, float(base_camera.get("viewportHeight") or 720.0))
    aspect = vw / vh
    center_lua = (
        f"Vector3.new({float(center[0]):.3f}, {float(center[1]):.3f}, {float(center[2]):.3f})"
        if (center and len(center) >= 3)
        else "nil"
    )
    el_lua = f"{math.radians(float(el_override_deg)):.5f}" if el_override_deg is not None else "nil"
    fit_lua = "true" if fit_island_bounds else "false"
    apply_lua = f"{float(apply_delta_deg):.2f}" if apply_delta_deg is not None else "nil"
    return (
        f"local basePos = Vector3.new({float(cp[0]):.3f}, {float(cp[1]):.3f}, {float(cp[2]):.3f})\n"
        f"local baseLook = Vector3.new({float(lk[0]):.6f}, {float(lk[1]):.6f}, {float(lk[2]):.6f})\n"
        f"local seedCenter = {center_lua}\n"
        f"local targetPath = {json.dumps(target_path or '')}\n"
        f"local fovDeg = {fov:.2f}\n"
        f"local aspectFallback = {aspect:.4f}\n"
        f"local elOverride = {el_lua}\n"
        f"local distScaleFallback = {float(dist_scale):.3f}\n"
        f"local fitFlag = {fit_lua}\n"
        f"local applyDeltaDeg = {apply_lua}\n"
    )


def build_sector_probe_luau(
    center: list[float] | None,
    base_camera: dict[str, Any],
    *,
    target_path: str = "",
    el_override_deg: float | None = None,
    dist_scale: float = 1.18,
    fit_island_bounds: bool = True,
) -> str:
    """1-pass complex-terrain sector detector & 360° hybrid fixed-radius turntable solver.

    Handles islands (anti-bridge-leak Terrain BFS), seamless continents (2-level tight container match
    + viewport disc), indoor/cave rooms (roof clamp + wall pull-in), deep basins (lifted elevation),
    elongated corridors (per-angle fit), and full-path LOS anti-occlusion — returning all 4 cardinal
    angles + top overview in a single ~20ms Studio call.
    """
    return _build_sector_probe_header(
        center,
        base_camera,
        target_path=target_path,
        el_override_deg=el_override_deg,
        dist_scale=dist_scale,
        fit_island_bounds=fit_island_bounds,
        apply_delta_deg=None,
    ) + _SECTOR_PROBE_LUAU_BODY


def build_place_camera_luau(pos: list[float], target: list[float], fov: float = 70.0) -> str:
    """Fast <5ms camera placement helper used after 1-pass build_sector_probe_luau."""
    return f"""
local HttpService = game:GetService("HttpService")
local cam = workspace.CurrentCamera
if not cam then
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = false, error = "No CurrentCamera"}}) .. "@@END_GAS_JSON@@"
end
local p = Vector3.new({float(pos[0]):.3f}, {float(pos[1]):.3f}, {float(pos[2]):.3f})
local t = Vector3.new({float(target[0]):.3f}, {float(target[1]):.3f}, {float(target[2]):.3f})
cam.CameraType = Enum.CameraType.Scriptable
cam.FieldOfView = {float(fov):.2f}
cam.CFrame = CFrame.lookAt(p, t)
task.wait(0.10)
cam.CameraType = Enum.CameraType.Custom
return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, focus = {{{float(target[0]):.1f}, {float(target[1]):.1f}, {float(target[2]):.1f}}}, dist = math.floor((p - t).Magnitude * 10) / 10, fov = {float(fov):.1f}}}) .. "@@END_GAS_JSON@@"
"""


def build_orbit_camera_luau(
    center: list[float] | None,
    base_camera: dict[str, Any],
    *,
    delta_az_deg: float = 90.0,
    el_override_deg: float | None = None,
    dist_scale: float = 1.18,
    fit_island_bounds: bool = True,
    target_path: str = "",
) -> str:
    """Orbit camera using the unified complex-terrain sector detector & hybrid fixed-radius solver."""
    return _build_sector_probe_header(
        center,
        base_camera,
        target_path=target_path,
        el_override_deg=el_override_deg,
        dist_scale=dist_scale,
        fit_island_bounds=fit_island_bounds,
        apply_delta_deg=delta_az_deg,
    ) + _SECTOR_PROBE_LUAU_BODY


async def capture_studio_multi_angle_snapshots(
    bridge: StudioBridge,
    project_id: str,
    *,
    studio_id: str | None = None,
    title: str = "多角度实机总览",
    target_path: str = "",
    reference_camera: dict[str, Any] | None = None,
    reference_image: Path | None = None,
    angles: list[str] | None = None,
    scope: str = "sector",
    min_distance: float = 0.0,
    anchor_view_image: Path | None = None,
    orbit_camera: dict[str, Any] | None = None,
    orbit_center: list[float] | None = None,
) -> dict[str, Any]:
    """Capture synchronized live Studio camera angles in one call, restore Custom camera, and composite 2x2 sheet.

    Unified Complex-Terrain Standard (applies BOTH to user-triggered 3/4-angle shots AND post-edit AI
    verification 4-view sheets whenever `scope == 'sector'`):
    - Runs 1-pass `build_sector_probe_luau` ONCE (~20ms) to detect true center, terrain kind
      (island / continent_folder / indoor / open_mainland), basin elevation, hybrid fixed-radius
      turntable scale, and full-path LOS anti-occlusion for all 4 cardinal angles (0/+90/+180/+270).
    - Places camera rapidly via `build_place_camera_luau` (<5ms/angle) so every view shares ONE center!
    """
    saved_meta = await bridge.execute_luau(CAPTURE_METADATA_LUAU, studio_id=studio_id, timeout=20)
    saved_cam = (saved_meta or {}).get("camera") if isinstance(saved_meta, dict) else None

    def _valid_cam(c: Any) -> bool:
        return bool(isinstance(c, dict) and isinstance(c.get("pos"), list) and len(c["pos"]) >= 3)

    base_cam_for_probe: dict[str, Any] | None = (
        orbit_camera if _valid_cam(orbit_camera)
        else (reference_camera if _valid_cam(reference_camera) else (saved_cam if _valid_cam(saved_cam) else None))
    )
    use_unified_sector = bool((scope == "sector" or _valid_cam(orbit_camera)) and base_cam_for_probe)

    # Map legacy or explicit angle keys onto our unified 1-pass probe slots
    _PROBE_KEY_MAP: dict[str, tuple[str, str]] = {
        "orbit_0": ("deg_0", "正面全景 (0°)"),
        "hero_front": ("deg_0", "正面全景 (0°)"),
        "orbit_90": ("deg_90", "右侧全景 (+90°)"),
        "side_flank": ("deg_90", "右侧全景 (+90°)"),
        "orbit_180": ("deg_180", "背面全景 (+180°)"),
        "back_reverse": ("deg_180", "背面全景 (+180°)"),
        "orbit_270": ("deg_270", "左侧全景 (+270°)"),
        "top_overview": ("top_56", "高空俯瞰 (+56°)"),
    }

    probe_res: dict[str, Any] | None = None
    if use_unified_sector and base_cam_for_probe:
        try:
            probe_out = await bridge.execute_luau(
                build_sector_probe_luau(
                    orbit_center,
                    base_cam_for_probe,
                    target_path=target_path,
                ),
                studio_id=studio_id,
                timeout=25,
            )
            if isinstance(probe_out, dict) and probe_out.get("ok") and isinstance(probe_out.get("angles"), dict):
                probe_res = probe_out
        except Exception:
            probe_res = None

    has_anchor = bool(anchor_view_image and anchor_view_image.is_file())
    if probe_res is not None:
        if angles:
            wanted = []
            seen_slots: set[str] = set()
            for ak in angles:
                slot, lbl = _PROBE_KEY_MAP.get(str(ak), ("deg_90", str(ak)))
                if slot not in seen_slots:
                    seen_slots.add(slot)
                    wanted.append({"key": str(ak), "label": lbl, "probe_slot": slot})
            # If user passed 3 angles (other_three_only) + anchor_view_image, keep those 3!
        elif has_anchor and _valid_cam(orbit_camera):
            wanted = [
                {"key": "orbit_90", "label": "右侧全景 (+90°)", "probe_slot": "deg_90"},
                {"key": "orbit_180", "label": "背面全景 (+180°)", "probe_slot": "deg_180"},
                {"key": "orbit_270", "label": "左侧全景 (+270°)", "probe_slot": "deg_270"},
            ]
        else:
            # Post-edit AI verification 4-view sheet OR full 4-angle sector capture:
            # Unified 360° turntable standard (0° / +90° / +180° / +270°) around ONE shared true center!
            wanted = [
                {"key": "orbit_0", "label": "正面全景 (0°)", "probe_slot": "deg_0"},
                {"key": "orbit_90", "label": "右侧全景 (+90°)", "probe_slot": "deg_90"},
                {"key": "orbit_180", "label": "背面全景 (+180°)", "probe_slot": "deg_180"},
                {"key": "orbit_270", "label": "左侧全景 (+270°)", "probe_slot": "deg_270"},
            ]
    else:
        wanted = [v for v in MULTI_ANGLE_SCENE_VIEWS if not angles or v["key"] in angles]
        if not wanted:
            wanted = list(MULTI_ANGLE_SCENE_VIEWS)

    snap_dir = SNAPSHOTS_DIR / project_id
    snap_dir.mkdir(parents=True, exist_ok=True)
    captured: list[tuple[str, Path]] = []
    if len(wanted) == 3 and has_anchor and anchor_view_image:
        captured.append(("原当前视角 (0° 基准)", anchor_view_image))
    view_payloads: list[dict[str, Any]] = []
    hero_path: Path | None = None
    sector_info: dict[str, Any] = {}
    if probe_res:
        sector_info = {
            "scope": "unified_sector",
            "sectorKind": probe_res.get("sectorKind") or "island",
            "orbitMode": probe_res.get("orbitMode") or "fixed_radius",
            "matchedContainer": probe_res.get("matchedContainer") or "",
            "isBasin": bool(probe_res.get("isBasin")),
            "aspectRatio": probe_res.get("aspectRatio") or 1.0,
            "gridStep": probe_res.get("gridStep") or 24,
            "fixedDist": probe_res.get("fixedDist") or 0,
            "canonElDeg": probe_res.get("canonElDeg") or 35.0,
            "trueCenter": probe_res.get("trueCenter") or [],
            "span": probe_res.get("span") or [],
        }

    try:
        for view in wanted:
            focus_y = 0.0
            rad_val = 40.0
            if probe_res is not None and view.get("probe_slot"):
                slot_data = (probe_res.get("angles") or {}).get(view["probe_slot"]) or {}
                pos_v = slot_data.get("pos")
                tgt_v = slot_data.get("target")
                fov_v = float(probe_res.get("fov") or 70.0)
                if isinstance(pos_v, list) and len(pos_v) >= 3 and isinstance(tgt_v, list) and len(tgt_v) >= 3:
                    cam_res = await bridge.execute_luau(
                        build_place_camera_luau(pos_v, tgt_v, fov=fov_v),
                        studio_id=studio_id,
                        timeout=15,
                    )
                else:
                    cam_res = {}
            elif view["key"] == "hero_front" and reference_camera:
                cam_res = await bridge.execute_luau(build_restore_camera_luau(reference_camera), studio_id=studio_id, timeout=15)
            else:
                cam_res = await bridge.execute_luau(
                    build_smart_camera_luau(
                        preset=view.get("preset", "hero_34"),
                        target_path=target_path,
                        scope=scope,
                        min_distance=min_distance,
                    ),
                    studio_id=studio_id,
                    timeout=20,
                )
            if isinstance(cam_res, dict):
                if isinstance(cam_res.get("focus"), list) and len(cam_res["focus"]) >= 2:
                    focus_y = float(cam_res["focus"][1])
                    rad_val = float(cam_res.get("radius") or (float(cam_res.get("dist") or 80.0) * 0.45))
                if not sector_info:
                    sector_info = {
                        "scope": cam_res.get("scope") or scope,
                        "matchedSectorPrefix": cam_res.get("matchedSectorPrefix") or "",
                        "sectorMemberCount": cam_res.get("sectorMemberCount") or 0,
                        "radius": cam_res.get("radius") or rad_val,
                        "dist": cam_res.get("dist") or 0,
                    }
            view_meta = await bridge.execute_luau(CAPTURE_METADATA_LUAU, studio_id=studio_id, timeout=20)
            vmeta: dict[str, Any] = dict(view_meta) if isinstance(view_meta, dict) and view_meta.get("ok") else {"objects": []}
            vmeta["angleKey"] = view["key"]
            vid = f"snapma_{uuid.uuid4().hex[:10]}"
            vpath = snap_dir / f"{vid}.png"
            await bridge.capture_image(vpath, studio_id=studio_id)
            try:
                with Image.open(vpath) as vim:
                    vmeta["imageWidth"], vmeta["imageHeight"] = vim.size
            except Exception:
                pass
            if probe_res is None and view["key"] == "side_flank":
                await asyncio.to_thread(_overlay_side_elevation_ruler, vpath, focus_y, rad_val)
            if hero_path is None:
                hero_path = vpath
            captured.append((view["label"], vpath))
            view_payloads.append(
                {
                    "snapshot_id": vid,
                    "angleKey": view["key"],
                    "angleLabel": view["label"],
                    "title": f"{title} · {view['label']}",
                    "image_path": str(vpath),
                    "meta": vmeta,
                    "regions": _default_regions_from_objects(vmeta.get("objects") or []),
                }
            )
    finally:
        try:
            if saved_cam:
                restore_code = (
                    build_restore_camera_luau(saved_cam)
                    + "\nlocal c = workspace.CurrentCamera; if c then c.CameraType = Enum.CameraType.Custom end\n"
                )
                await asyncio.wait_for(asyncio.shield(bridge.execute_luau(restore_code, studio_id=studio_id, timeout=15)), timeout=6.0)
            else:
                await asyncio.wait_for(
                    asyncio.shield(
                        bridge.execute_luau(
                            "local c = workspace.CurrentCamera; if c then c.CameraType = Enum.CameraType.Custom end; return 'OK'",
                            studio_id=studio_id,
                            timeout=10,
                        )
                    ),
                    timeout=5.0,
                )
        except Exception:
            pass

    if not captured:
        raise RuntimeError("多角度实机联拍未能采集到有效视角")

    sheet_id = f"snapmasheet_{uuid.uuid4().hex[:10]}"
    sheet_path = snap_dir / f"{sheet_id}.png"
    if probe_res is not None:
        sk = sector_info.get("sectorKind", "sector")
        om = sector_info.get("orbitMode", "fixed_radius")
        fd = sector_info.get("fixedDist", 0)
        sheet_subtitle = f"{len(captured)} synchronized 360° whole-sector angles · {sk} · {om} (R={fd}s)"
    else:
        sheet_subtitle = f"{len(captured)} synchronized angles | side elevation ruler included"
    await asyncio.to_thread(
        render_four_view_inspection_sheet,
        captured,
        sheet_path,
        title=f"MULTI-ANGLE LIVE STUDIO: {title[:36]}",
        subtitle=sheet_subtitle,
    )

    compare_path: Path | None = None
    if reference_image and reference_image.is_file() and hero_path and hero_path.is_file():
        compare_path = snap_dir / f"snapmacmp_{uuid.uuid4().hex[:10]}.png"
        await asyncio.to_thread(
            render_reference_vs_live_comparison_board,
            reference_image,
            hero_path,
            compare_path,
            title=f"CONCEPT vs LIVE: {title[:34]}",
            subtitle="Left: Reference Concept | Right: Live Hero Angle",
        )

    sheet_payload = {
        "snapshot_id": sheet_id,
        "title": f"{title}（{len(captured)} 视角联拍）",
        "image_path": str(sheet_path),
        "meta": {
            "multiAngle": {
                "angles": [v["angleKey"] for v in view_payloads],
                "heroPath": str(hero_path) if hero_path else "",
                "comparePath": str(compare_path) if compare_path else "",
                "sectorInfo": sector_info,
            },
            "objects": [],
        },
        "regions": [],
    }
    return {
        "ok": True,
        "sheet_payload": sheet_payload,
        "view_payloads": view_payloads,
        "hero_path": str(hero_path) if hero_path else str(sheet_path),
        "compare_path": str(compare_path) if compare_path else "",
        "sector_info": sector_info,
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
        err_detail = setup.get("error") if isinstance(setup, dict) else setup
        raise RuntimeError(str(err_detail or f"模型隔离渲染初始化失败: {setup}"))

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


_STUDIO_MODE_RE = re.compile(r"Current\s+Studio\s+Mode\s*:\s*([A-Za-z]+)", re.IGNORECASE)
_STUDIO_DMS_RE = re.compile(r"Available\s+DataModels\s*:\s*([^\n\r]+)", re.IGNORECASE)
_STUDIO_FOCUSED_DM_RE = re.compile(r"Focused\s+DataModel(?:\s+in\s+the\s+viewport)?\s*:\s*([A-Za-z]+)", re.IGNORECASE)
_STUDIO_PLAY_MODES = frozenset({"play", "playing", "playtest", "run", "running", "client", "server"})


def _extract_datamodel_names(norm: dict[str, Any]) -> tuple[set[str], bool]:
    """Return (lowercased_datamodel_names, had_explicit_datamodel_field)."""
    found: set[str] = set()
    has_field = False
    for key in ("available_datamodel_types", "datamodel_types", "dataModelTypes"):
        if key in norm and norm[key] is not None:
            has_field = True
            val = norm[key]
            if isinstance(val, list):
                for item in val:
                    s = str(item).strip().lower()
                    if s:
                        found.add(s)
            elif isinstance(val, str):
                for item in val.split(","):
                    s = item.strip().lower()
                    if s:
                        found.add(s)
    if "datamodels" in norm and norm["datamodels"] is not None:
        has_field = True
        val = norm["datamodels"]
        if isinstance(val, list):
            for item in val:
                if isinstance(item, dict):
                    s = str(item.get("type") or item.get("name") or "").strip().lower()
                    if s:
                        found.add(s)
                elif isinstance(item, str):
                    s = item.strip().lower()
                    if s:
                        found.add(s)
    return found, has_field


def _studio_state_flags(norm: dict[str, Any]) -> dict[str, Any]:
    """Inspect a normalized Studio state dict for explicit flags, datamodels, errors, and conflicts."""
    if not isinstance(norm, dict) or not norm:
        return {
            "empty": True,
            "error": False,
            "conflict": False,
            "modes": set(),
            "dms": set(),
            "hasDmField": False,
            "isPlayingTrue": False,
            "isPlayingFalse": False,
            "isEditTrue": False,
            "isEditFalse": False,
        }

    has_error = bool(
        norm.get("error")
        or norm.get("isError") is True
        or norm.get("is_error") is True
        or norm.get("ok") is False
    )

    modes: set[str] = set()
    for key in ("mode", "state", "datamodelType", "currentMode", "studioMode"):
        val = norm.get(key)
        if val is not None:
            s = str(val).strip().lower()
            if s:
                modes.add(s)

    dms, has_dm_field = _extract_datamodel_names(norm)

    is_playing_true = any(norm.get(k) is True for k in ("isPlaying", "is_playing", "isRunning", "is_running"))
    is_playing_false = any(norm.get(k) is False for k in ("isPlaying", "is_playing", "isRunning", "is_running"))
    is_edit_true = any(norm.get(k) is True for k in ("isEditMode", "is_edit_mode", "isEdit"))
    is_edit_false = any(norm.get(k) is False for k in ("isEditMode", "is_edit_mode", "isEdit"))

    has_mode_edit = "edit" in modes
    has_mode_play = bool(modes & _STUDIO_PLAY_MODES)
    has_live_dm = bool(dms & {"client", "server"})
    edit_only_dm = bool(dms) and dms == {"edit"}

    conflict = bool(norm.get("conflict") is True)
    if is_playing_true and is_playing_false:
        conflict = True
    if is_edit_true and is_edit_false:
        conflict = True
    if is_playing_true and is_edit_true:
        conflict = True
    if has_mode_edit and has_mode_play:
        conflict = True
    if has_mode_edit and (is_playing_true or is_edit_false or has_live_dm):
        conflict = True
    if has_mode_play and (is_playing_false or is_edit_true or edit_only_dm):
        conflict = True
    if (is_edit_true or is_playing_false) and has_live_dm:
        conflict = True
    if edit_only_dm and is_playing_true:
        conflict = True

    return {
        "empty": False,
        "error": has_error,
        "conflict": conflict,
        "modes": modes,
        "dms": dms,
        "hasDmField": has_dm_field,
        "isPlayingTrue": is_playing_true,
        "isPlayingFalse": is_playing_false,
        "isEditTrue": is_edit_true,
        "isEditFalse": is_edit_false,
    }


def normalize_studio_state(state: Any) -> dict[str, Any]:
    """Normalize both dict and real StudioMCP plain-text get_studio_state() responses."""
    if isinstance(state, dict):
        return dict(state)
    if isinstance(state, str):
        text = state.strip()
        if not text:
            return {}
        if text.startswith("{") and text.endswith("}"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except (ValueError, TypeError):
                pass
        out: dict[str, Any] = {"rawText": text}
        m_mode = _STUDIO_MODE_RE.search(text)
        mode = m_mode.group(1).strip() if m_mode else ""
        if mode:
            out["mode"] = mode
        m_dms = _STUDIO_DMS_RE.search(text)
        dms: list[str] = []
        if m_dms:
            dms = [x.strip() for x in m_dms.group(1).split(",") if x.strip()]
            out["available_datamodel_types"] = dms
        m_focus = _STUDIO_FOCUSED_DM_RE.search(text)
        if m_focus:
            out["focusedDataModel"] = m_focus.group(1).strip()
        mode_low = mode.lower()
        dm_lows = {x.lower() for x in dms}
        has_mode_play = mode_low in _STUDIO_PLAY_MODES
        has_mode_edit = mode_low == "edit"
        has_live_dm = bool(dm_lows & {"client", "server"})
        edit_only_dm = dm_lows == {"edit"}
        if (has_mode_edit and has_live_dm) or (has_mode_play and edit_only_dm):
            out["conflict"] = True
        elif has_mode_play or has_live_dm:
            out["isPlaying"] = True
            out["isEditMode"] = False
        elif has_mode_edit or edit_only_dm:
            out["isPlaying"] = False
            out["isEditMode"] = True
        return out
    return {}


def is_studio_playing_state(state: Any) -> bool:
    """Return True only for unambiguous, error-free Play/Run states (text or dict)."""
    norm = normalize_studio_state(state)
    flags = _studio_state_flags(norm)
    if flags["empty"] or flags["error"] or flags["conflict"]:
        return False
    if flags["isPlayingFalse"] or flags["isEditTrue"] or "edit" in flags["modes"]:
        return False
    if flags["modes"] and not (flags["modes"] <= _STUDIO_PLAY_MODES):
        return False
    if flags["isPlayingTrue"]:
        return True
    if flags["modes"] & _STUDIO_PLAY_MODES:
        return True
    if flags["dms"] & {"client", "server"}:
        return True
    return False


def is_studio_edit_state(state: Any) -> bool:
    """Return True only for unambiguous, error-free Edit states (text or dict)."""
    norm = normalize_studio_state(state)
    flags = _studio_state_flags(norm)
    if flags["empty"] or flags["error"] or flags["conflict"]:
        return False
    if flags["isPlayingTrue"] or flags["isEditFalse"] or (flags["modes"] & _STUDIO_PLAY_MODES):
        return False
    if flags["modes"] and flags["modes"] != {"edit"}:
        return False
    if flags["dms"] & {"client", "server"}:
        return False
    if flags["isEditTrue"]:
        return True
    if "edit" in flags["modes"]:
        return True
    if flags["dms"] and "edit" in flags["dms"]:
        return True
    return False


def _studio_has_client(state: Any) -> bool:
    """Return True only when Studio state unambiguously reports an active Client datamodel."""
    norm = normalize_studio_state(state)
    flags = _studio_state_flags(norm)
    if flags["empty"] or flags["error"] or flags["conflict"]:
        return False
    if flags["isPlayingFalse"] or flags["isEditTrue"] or "edit" in flags["modes"]:
        return False
    if flags["modes"] and not (flags["modes"] <= _STUDIO_PLAY_MODES):
        return False
    return "client" in flags["dms"]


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


def _diff_console_lines_with_meta(before: list[str], after: list[str]) -> tuple[list[str], bool]:
    """Diff Studio Output lines while detecting Output buffer clears on Playtest start.

    Returns ``(delta_lines, buffer_reset)``.
    Real Roblox Studio clears/replaces the Output console buffer when starting a new Playtest.
    When that happens, ``current`` either shrinks below ``baseline`` or diverges completely
    from ``baseline``. Treating ``current`` as a fresh post-reset buffer avoids cancelling
    identical repeated runtime errors via multiset subtraction.
    """
    if not before:
        return list(after), False
    if not after:
        return [], True
    if len(after) >= len(before) and after[: len(before)] == before:
        return list(after[len(before) :]), False
    # Rolling log buffer (fixed-size ring buffer) where a suffix of baseline matches prefix of current.
    if len(after) >= len(before):
        min_overlap = min(2, len(before))
        max_k = min(len(before) - 1, len(after))
        for k in range(max_k, min_overlap - 1, -1):
            if before[-k:] == after[:k]:
                return list(after[k:]), False
    # Buffer shrank or diverged completely -> Studio cleared/reset Output on Play start.
    return list(after), True


def _diff_console_lines(before: list[str], after: list[str]) -> list[str]:
    """Return console lines newly emitted after the pre-playtest baseline (never hides reset repeats)."""
    delta, _ = _diff_console_lines_with_meta(before, after)
    return delta


def _parse_console_diagnostics(raw_console: Any) -> tuple[list[str], list[str], list[str]]:
    """Extract runtime error lines, warning lines, and clean tail lines from get_console_output."""
    lines = _extract_console_lines(raw_console)
    errors: list[str] = []
    warnings: list[str] = []
    for ln in lines:
        low = ln.lower()
        if any(tok in low for tok in ("error", "exception", "stack begin", "script timeout", "attempt to ", "not a valid member")):
            if re.search(r"\b(?:0|no|zero)\s+errors?\b|errors?\s*[:=]\s*0\b", low):
                continue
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
    dual_angle: bool = False,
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
                    orbit_az = (
                        (32.0 if idx < (n_frames // 2) else 92.0)
                        if dual_angle
                        else (32.0 if step_luau.strip() else (28.0 + ang_deg))
                    )
                    orbit_angle = {
                        "key": f"m_{idx}",
                        "label": f"帧 {idx + 1}/{n_frames}",
                        "az": orbit_az,
                        "el": 12.0 if (dual_angle and idx >= (n_frames // 2)) else 18.0,
                        "dist": 2.35,
                        "fov": 44.0,
                    }
                    await bridge.execute_luau(build_isolate_angle_luau(orbit_angle, center, radius), studio_id=studio_id, timeout=20)
                    fid = f"snapmot_{uuid.uuid4().hex[:10]}"
                    fpath = snap_dir / f"{fid}.png"
                    await bridge.capture_image(fpath, studio_id=studio_id)
                    if dual_angle:
                        cam_tag = "3/4" if idx < (n_frames // 2) else "Side"
                        label = f"{cam_tag} {int(phase * 100)}%"
                    else:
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
    console_buffer_reset = False
    run_boundary_confirmed = False
    verification_complete = False
    try:
        st = await bridge.get_studio_state(studio_id=studio_id)
        if not _studio_has_client(st):
            if is_studio_playing_state(st):
                ready = False
                for _ in range(6):
                    await asyncio.sleep(0.5)
                    st2 = await bridge.get_studio_state(studio_id=studio_id)
                    if _studio_has_client(st2):
                        ready = True
                        break
                probe_results["clientReady"] = ready
                if not ready:
                    probe_results["clientError"] = "Studio 已处于运行态但未检测到 Client DataModel（可能是仅 Server 模式或启动中），未强行重启用户会话"
            else:
                try:
                    pre_console = await bridge.get_console_output(studio_id=studio_id)
                    before_console_lines = _extract_console_lines(pre_console)
                    probe_results["preExistingConsoleLines"] = len(before_console_lines)
                    probe_results["baselineAvailable"] = True
                except Exception:
                    before_console_lines = []
                    probe_results["baselineAvailable"] = False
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

        server_probe_requested = bool(server_test_luau.strip())
        client_probe_requested = bool(client_test_luau.strip())
        server_probe_passed: bool | None = None
        client_probe_passed: bool | None = None

        def _probe_result_succeeded(res: Any) -> bool:
            if res is None:
                return False
            if isinstance(res, dict):
                if res.get("ok") is False or res.get("isError") is True or res.get("is_error") is True:
                    return False
                if res.get("error") and res.get("ok") is not True:
                    return False
                return True
            return bool(res)

        if probe_results.get("clientReady"):
            # 2. Optional Server probe
            if server_probe_requested:
                probe_results["serverTest"] = await bridge.execute_luau(
                    server_test_luau, studio_id=studio_id, datamodel_type="Server", timeout=25
                )
                server_probe_passed = _probe_result_succeeded(probe_results["serverTest"])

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
            if client_probe_requested:
                probe_results["clientTest"] = await bridge.execute_luau(
                    client_test_luau, studio_id=studio_id, datamodel_type="Client", timeout=25
                )
                client_probe_passed = _probe_result_succeeded(probe_results["clientTest"])
        else:
            if server_probe_requested:
                server_probe_passed = False
            if client_probe_requested:
                client_probe_passed = False

        requested_probes_passed = (
            (not server_probe_requested or server_probe_passed is True)
            and (not client_probe_requested or client_probe_passed is True)
        )
        probe_results["serverProbePassed"] = server_probe_passed
        probe_results["clientProbePassed"] = client_probe_passed
        probe_results["requestedProbesPassed"] = requested_probes_passed

        if probe_results.get("clientReady"):
            # 6. Burst capture live action frames
            burst_n = 5 if capture_motion else 1
            for i in range(burst_n):
                fpath = snap_dir / f"snapplay_{uuid.uuid4().hex[:10]}.png"
                await bridge.capture_image(fpath, studio_id=studio_id)
                frames.append((f"交互帧 {i + 1}", fpath))
                if i + 1 < burst_n:
                    await asyncio.sleep(0.22)

        raw_console = await bridge.get_console_output(studio_id=studio_id)
        console_ok = True
        console_err = ""
        if raw_console is None:
            console_ok = False
            console_err = "Console output returned None"
        elif isinstance(raw_console, dict):
            if (
                raw_console.get("isError") is True
                or raw_console.get("is_error") is True
                or raw_console.get("ok") is False
            ):
                console_ok = False
                console_err = str(
                    raw_console.get("error") or raw_console.get("message") or "Console output returned error"
                )[:240]
            elif (
                raw_console.get("truncated") is True
                or raw_console.get("incomplete") is True
                or raw_console.get("partial") is True
            ):
                console_ok = False
                console_err = "Console output incomplete or truncated"
            elif raw_console.get("error") and not any(
                k in raw_console and raw_console[k] is not None
                for k in ("lines", "output", "logs", "messages")
            ):
                console_ok = False
                console_err = str(raw_console.get("error"))[:240]
        probe_results["outputAvailable"] = console_ok
        if console_err:
            probe_results["consoleError"] = console_err
        after_lines = _extract_console_lines(raw_console) if console_ok else []
        if not console_ok:
            delta_lines: list[str] = []
            console_buffer_reset = False
            run_boundary_confirmed = False
        elif not started_here:
            delta_lines = [ln for ln in after_lines if "__GC_PLAY_START_" not in ln]
            console_buffer_reset = False
            run_boundary_confirmed = True
        else:
            delta_lines, console_buffer_reset = _diff_console_lines_with_meta(before_console_lines, after_lines)
            baseline_available = bool(probe_results.get("baselineAvailable", False))
            if not baseline_available:
                run_boundary_confirmed = False
            elif not before_console_lines:
                run_boundary_confirmed = True
            elif not console_buffer_reset and len(delta_lines) > 0:
                # Without a unique per-run start marker, a prefix match alone cannot distinguish
                # "appended after old error" from "Output cleared and same error repeated + Server ready".
                # Keep pre-existing error candidates visible and fail closed whenever baseline had errors.
                base_errors, _, _ = _parse_console_diagnostics(before_console_lines)
                if base_errors:
                    run_boundary_confirmed = False
                    delta_lines = list(after_lines)
                else:
                    run_boundary_confirmed = True
            else:
                base_errors, _, _ = _parse_console_diagnostics(before_console_lines)
                after_errors, _, _ = _parse_console_diagnostics(after_lines)
                # Verify fresh live output after a Studio Output clear/reset when the buffer actually
                # contains new lines with zero errors (and no pre-existing error remains in after_lines):
                # - either baseline had zero errors, OR
                # - an explicit server/client probe executed during this run and produced fresh clean output.
                probe_ran_clean = bool(
                    requested_probes_passed
                    and (
                        (server_probe_requested and server_probe_passed is True)
                        or (client_probe_requested and client_probe_passed is True)
                    )
                )
                pre_error_still_present = bool(base_errors) and any(e in after_lines for e in base_errors)
                if (
                    console_buffer_reset
                    and len(after_lines) > 0
                    and len(after_errors) == 0
                    and not pre_error_still_present
                    and (len(base_errors) == 0 or probe_ran_clean)
                ):
                    run_boundary_confirmed = True
                    delta_lines = list(after_lines)
                else:
                    # Output cleared/reset or identical lines with no growth and no start marker:
                    # cannot distinguish old vs repeated error -> preserve candidate errors and fail closed.
                    run_boundary_confirmed = False
                    if not delta_lines and after_lines:
                        delta_lines = list(after_lines)

        baseline_available_final = bool(probe_results.get("baselineAvailable", True)) if started_here else True
        verification_complete = (
            console_ok
            and baseline_available_final
            and run_boundary_confirmed
            and requested_probes_passed
        )
        probe_results["consoleBufferReset"] = console_buffer_reset
        probe_results["runBoundaryConfirmed"] = run_boundary_confirmed
        probe_results["verificationComplete"] = verification_complete
        errors, warnings, tail = _parse_console_diagnostics(delta_lines)
        if not tail and after_lines and console_ok:
            tail = after_lines[-35:]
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

    passed = (
        len(errors) == 0
        and bool(probe_results.get("clientReady", True))
        and bool(probe_results.get("outputAvailable", True))
        and requested_probes_passed
        and verification_complete
    )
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
        "verificationComplete": verification_complete,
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
