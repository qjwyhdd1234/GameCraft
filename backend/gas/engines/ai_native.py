"""AI-Native Game Engine Execution Plane.

Replaces human-imitation workflows (blind pixel guessing, dragging objects one-by-one,
manual flying checks) with primitives optimized for how AI excels:
1. Scene Spatial Graph Export (exact AABBs, terrain heightfield grid, open free-space zones)
2. Declarative Batch Scene Patch Compiler (single ChangeHistoryService transaction with
   deterministic raycast grounding, collision avoidance, and Poisson biome scatter)
3. Quantitative Visual Metrics vs Reference (perceptual Lab Delta-E, sky/ground luminance &
   saturation deltas + actionable numeric tuning instructions)
4. Unified AI Evidence Packet (deterministic geometry assertions + visual metrics + console errors)
"""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from .studio_bridge import StudioBridge


# ---------------------------------------------------------------------------
# 1. Scene Spatial Graph Export (AI reads math & topology, not guesswork)
# ---------------------------------------------------------------------------
def build_scene_graph_luau(
    *,
    focus_center: list[float] | None = None,
    focus_radius: float = 280.0,
    max_objects: int = 80,
    grid_n: int = 10,
) -> str:
    fc_lua = (
        f"Vector3.new({float(focus_center[0]):.2f}, {float(focus_center[1]):.2f}, {float(focus_center[2]):.2f})"
        if focus_center and len(focus_center) >= 3
        else "nil"
    )
    return f"""
local HttpService = game:GetService("HttpService")
local Lighting = game:GetService("Lighting")
local Workspace = game:GetService("Workspace")
local Terrain = Workspace:FindFirstChildOfClass("Terrain")

local function round1(n) return math.floor(n * 10 + 0.5) / 10 end
local function vecArr(v) return {{round1(v.X), round1(v.Y), round1(v.Z)}} end
local function hexColor(c)
  if not c then return "" end
  return string.format("#%02x%02x%02x", math.clamp(math.floor(c.R*255+0.5),0,255), math.clamp(math.floor(c.G*255+0.5),0,255), math.clamp(math.floor(c.B*255+0.5),0,255))
end

local focusCenter = {fc_lua}
local focusRadius = {float(focus_radius):.1f}
local maxObjects = {int(max(15, min(180, max_objects)))}
local gridN = {int(max(3, min(20, grid_n)))}

local cam = Workspace.CurrentCamera
if not focusCenter then
  if cam then
    focusCenter = cam.Focus and cam.Focus.Position or cam.CFrame.Position
  else
    focusCenter = Vector3.new(0, 0, 0)
  end
end

local occupied = {{}}
local minX, minY, minZ = 1e9, 1e9, 1e9
local maxX, maxY, maxZ = -1e9, -1e9, -1e9

local function considerContainer(inst, depth)
  if inst:IsA("Terrain") or inst:IsA("Camera") or inst.Name == "__GAS_ISOLATE_STAGE__" or inst.Name == "__GameCraftIsolationStage" or inst.Name == "__DreamcraftIsolationStage" then return end
  if inst:IsA("Folder") and depth < 2 then
    for _, ch in ipairs(inst:GetChildren()) do considerContainer(ch, depth + 1) end
    return
  end
  local okB, cf, sz = false, nil, nil
  local partCount = 0
  local matName = ""
  if inst:IsA("Model") then
    okB, cf, sz = pcall(function() return inst:GetBoundingBox() end)
    for _, d in ipairs(inst:GetDescendants()) do
      if d:IsA("BasePart") then
        partCount += 1
        if matName == "" then matName = d.Material.Name end
      end
    end
  elseif inst:IsA("BasePart") and inst.Size.Magnitude >= 2.5 then
    okB, cf, sz = true, inst.CFrame, inst.Size
    partCount = 1
    matName = inst.Material.Name
  end
  if not okB or not cf or not sz or partCount == 0 then return end
  local pos = cf.Position
  local dist = (Vector3.new(pos.X, 0, pos.Z) - Vector3.new(focusCenter.X, 0, focusCenter.Z)).Magnitude
  if dist > focusRadius then return end
  local half = sz * 0.5
  local bmin = pos - half
  local bmax = pos + half
  if bmin.X < minX then minX = bmin.X end
  if bmin.Y < minY then minY = bmin.Y end
  if bmin.Z < minZ then minZ = bmin.Z end
  if bmax.X > maxX then maxX = bmax.X end
  if bmax.Y > maxY then maxY = bmax.Y end
  if bmax.Z > maxZ then maxZ = bmax.Z end
  local vol = sz.X * sz.Y * sz.Z
  table.insert(occupied, {{
    name = inst.Name,
    fullName = inst:GetFullName(),
    className = inst.ClassName,
    center = vecArr(pos),
    size = vecArr(sz),
    min = vecArr(bmin),
    max = vecArr(bmax),
    partCount = partCount,
    material = matName,
    _vol = vol,
    _dist = dist,
  }})
end

for _, child in ipairs(Workspace:GetChildren()) do
  considerContainer(child, 0)
end

table.sort(occupied, function(a, b) return (a._vol or 0) > (b._vol or 0) end)
local trimmed = {{}}
for i = 1, math.min(#occupied, maxObjects) do
  local item = occupied[i]
  item._vol = nil
  item._dist = nil
  table.insert(trimmed, item)
end

if minX > maxX then
  minX, maxX = focusCenter.X - 80, focusCenter.X + 80
  minY, maxY = focusCenter.Y - 10, focusCenter.Y + 40
  minZ, maxZ = focusCenter.Z - 80, focusCenter.Z + 80
end

-- Sample terrain heightfield + detect open non-colliding zones
local rayParams = RaycastParams.new()
rayParams.FilterType = Enum.RaycastFilterType.Include
if Terrain then
  rayParams.FilterDescendantsInstances = {{Terrain}}
else
  rayParams.FilterType = Enum.RaycastFilterType.Exclude
  rayParams.FilterDescendantsInstances = {{}}
end

local spanX = math.max(24, math.min(260, maxX - minX))
local spanZ = math.max(24, math.min(260, maxZ - minZ))
local startX = (minX + maxX) * 0.5 - spanX * 0.5
local startZ = (minZ + maxZ) * 0.5 - spanZ * 0.5

local heightGrid = {{}}
local openZones = {{}}
local elevMinY, elevMaxY = 1e9, -1e9
local steepCells, flatCells = 0, 0
for gx = 0, gridN - 1 do
  for gz = 0, gridN - 1 do
    local x = startX + (gx / math.max(1, gridN - 1)) * spanX
    local z = startZ + (gz / math.max(1, gridN - 1)) * spanZ
    local hit = Workspace:Raycast(Vector3.new(x, maxY + 120, z), Vector3.new(0, -600, 0), rayParams)
    if hit then
      local slopeDeg = math.deg(math.acos(math.clamp(hit.Normal.Y, -1, 1)))
      if hit.Position.Y < elevMinY then elevMinY = hit.Position.Y end
      if hit.Position.Y > elevMaxY then elevMaxY = hit.Position.Y end
      if slopeDeg > 30 then steepCells += 1 elseif slopeDeg <= 14 then flatCells += 1 end
      local cell = {{
        gx = gx,
        gz = gz,
        x = round1(x),
        y = round1(hit.Position.Y),
        z = round1(z),
        slopeDeg = round1(slopeDeg),
        material = hit.Material.Name,
      }}
      table.insert(heightGrid, cell)

      -- Check if cell is clear of existing buildings (padding 6 studs)
      local blocked = false
      for _, ob in ipairs(trimmed) do
        if x >= (ob.min[1] - 6) and x <= (ob.max[1] + 6) and z >= (ob.min[3] - 6) and z <= (ob.max[3] + 6) then
          blocked = true
          break
        end
      end
      if not blocked and slopeDeg <= 28 and hit.Material ~= Enum.Material.Water then
        table.insert(openZones, cell)
      end
    end
  end
end

-- Multi-hit penetrating vertical raycasts to detect bridges, overhangs, multi-story floors & clearances
local function probeVerticalStack(px, pz)
  local layers = {{}}
  local curY = maxY + 140
  local minStopY = math.min(minY, elevMinY < 1e8 and elevMinY or 0) - 80
  local ignored = {{}}
  for _ = 1, 6 do
    local rpAll = RaycastParams.new()
    rpAll.FilterType = Enum.RaycastFilterType.Exclude
    rpAll.FilterDescendantsInstances = ignored
    local h = Workspace:Raycast(Vector3.new(px, curY, pz), Vector3.new(0, minStopY - curY, 0), rpAll)
    if not h then break end
    local instName = h.Instance and h.Instance.Name or "Terrain"
    local isTerrain = h.Instance and h.Instance:IsA("Terrain") or false
    local yVal = round1(h.Position.Y)
    local prev = layers[#layers]
    local clearance = prev and round1(prev.y - yVal) or nil
    table.insert(layers, {{
      y = yVal,
      surface = instName,
      material = h.Material.Name,
      isTerrain = isTerrain,
      slopeDeg = round1(math.deg(math.acos(math.clamp(h.Normal.Y, -1, 1)))),
      clearanceAbove = clearance,
      walkableClearance = clearance == nil or clearance >= 6.0,
    }})
    if not isTerrain and h.Instance then
      table.insert(ignored, h.Instance)
    end
    curY = h.Position.Y - 1.2
    if curY <= minStopY then break end
  end
  return layers
end

local verticalProbes = {{}}
local probeCoords = {{
  {{tag = "center", x = (minX + maxX) * 0.5, z = (minZ + maxZ) * 0.5}},
  {{tag = "nw", x = startX + spanX * 0.25, z = startZ + spanZ * 0.25}},
  {{tag = "ne", x = startX + spanX * 0.75, z = startZ + spanZ * 0.25}},
  {{tag = "sw", x = startX + spanX * 0.25, z = startZ + spanZ * 0.75}},
  {{tag = "se", x = startX + spanX * 0.75, z = startZ + spanZ * 0.75}},
}}
for i = 1, math.min(#trimmed, 12) do
  local ob = trimmed[i]
  if ob.size[2] >= 6 or ob.size[1] >= 12 or ob.size[3] >= 12 then
    table.insert(probeCoords, {{tag = ob.name, x = ob.center[1], z = ob.center[3]}})
  end
end
local multiLevelCount = 0
for _, pc in ipairs(probeCoords) do
  local stack = probeVerticalStack(pc.x, pc.z)
  if #stack >= 2 then multiLevelCount += 1 end
  table.insert(verticalProbes, {{
    tag = pc.tag,
    x = round1(pc.x),
    z = round1(pc.z),
    layerCount = #stack,
    layers = stack,
  }})
end

local elevationSummary = {{
  gridN = gridN,
  minY = elevMinY < 1e8 and round1(elevMinY) or 0,
  maxY = elevMaxY > -1e8 and round1(elevMaxY) or 0,
  deltaY = (elevMinY < 1e8 and elevMaxY > -1e8) and round1(elevMaxY - elevMinY) or 0,
  steepCellRatio = #heightGrid > 0 and round1((steepCells / #heightGrid) * 100) or 0,
  flatCellRatio = #heightGrid > 0 and round1((flatCells / #heightGrid) * 100) or 0,
  multiLevelZones = multiLevelCount,
}}

local atm = Lighting:FindFirstChildOfClass("Atmosphere")
local cc = Lighting:FindFirstChildOfClass("ColorCorrectionEffect")
local lightingInfo = {{
  clockTime = round1(Lighting.ClockTime),
  brightness = round1(Lighting.Brightness),
  ambient = hexColor(Lighting.Ambient),
  outdoorAmbient = hexColor(Lighting.OutdoorAmbient),
  exposure = round1(Lighting.ExposureCompensation),
  atmosphereDensity = atm and round1(atm.Density) or 0,
  atmosphereColor = atm and hexColor(atm.Color) or "",
  atmosphereHaze = atm and round1(atm.Haze) or 0,
  ccSaturation = cc and round1(cc.Saturation) or 0,
  ccContrast = cc and round1(cc.Contrast) or 0,
  ccTint = cc and hexColor(cc.TintColor) or "",
}}

local result = {{
  ok = true,
  focusCenter = vecArr(focusCenter),
  bounds = {{
    min = {{round1(minX), round1(minY), round1(minZ)}},
    max = {{round1(maxX), round1(maxY), round1(maxZ)}},
  }},
  lighting = lightingInfo,
  occupiedCount = #trimmed,
  occupiedBoxes = trimmed,
  terrainSamplesCount = #heightGrid,
  terrainHeightGrid = heightGrid,
  elevationSummary = elevationSummary,
  verticalProbes = verticalProbes,
  openZonesCount = #openZones,
  openZones = openZones,
}}
local _payload = "GAMECRAFT_SCENE_GRAPH:" .. HttpService:JSONEncode(result)
return _payload
"""


def _collect_strings(obj: Any, out: list[str], depth: int = 0) -> None:
    if depth > 6:
        return
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for k in ("output", "result", "stdout", "return_value", "text", "content"):
            if k in obj:
                _collect_strings(obj[k], out, depth + 1)
        for k, v in obj.items():
            if k not in ("output", "result", "stdout", "return_value", "text", "content"):
                _collect_strings(v, out, depth + 1)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _collect_strings(item, out, depth + 1)


def _extract_tagged_json(raw: Any, tag: str) -> dict[str, Any]:
    candidates: list[str] = []
    _collect_strings(raw, candidates)
    for text in candidates:
        idx = text.rfind(tag)
        if idx == -1:
            continue
        sub = text[idx + len(tag) :].strip()
        end_brace = sub.rfind("}")
        if end_brace != -1:
            try:
                parsed = json.loads(sub[: end_brace + 1])
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass
        # Try line-by-line JSON decode in case trailing logs follow the tag line
        first_line = sub.splitlines()[0].strip() if sub else ""
        if first_line:
            try:
                parsed = json.loads(first_line)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass
    if isinstance(raw, dict) and ("occupiedBoxes" in raw or "appliedOps" in raw or "floatingCount" in raw):
        return raw
    raw_preview = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
    return {"ok": False, "error": f"Failed to parse {tag} payload", "raw": raw_preview[:400]}


def render_elevation_contour_and_profiles(
    graph: dict[str, Any],
    out_path: Path,
) -> Path | None:
    """Render a top-down elevation contour heatmap + X/Z elevation cross-section curves for AI vertical reasoning."""
    grid = graph.get("terrainHeightGrid") or []
    if len(grid) < 4:
        return None
    xs = sorted({float(c["x"]) for c in grid if "x" in c and "y" in c and "z" in c})
    zs = sorted({float(c["z"]) for c in grid if "x" in c and "y" in c and "z" in c})
    if len(xs) < 2 or len(zs) < 2:
        return None

    nx, nz = len(xs), len(zs)
    x_idx = {v: i for i, v in enumerate(xs)}
    z_idx = {v: i for i, v in enumerate(zs)}
    y_mat = np.full((nz, nx), np.nan, dtype=np.float32)
    s_mat = np.zeros((nz, nx), dtype=np.float32)
    for c in grid:
        ix = x_idx.get(float(c["x"]))
        iz = z_idx.get(float(c["z"]))
        if ix is not None and iz is not None:
            y_mat[iz, ix] = float(c["y"])
            s_mat[iz, ix] = float(c.get("slopeDeg") or 0.0)

    valid_vals = y_mat[~np.isnan(y_mat)]
    if valid_vals.size == 0:
        return None
    min_y = float(valid_vals.min())
    max_y = float(valid_vals.max())
    span_y = max(1.0, max_y - min_y)
    filled = np.where(np.isnan(y_mat), min_y, y_mat)
    norm = np.clip((filled - min_y) / span_y, 0.0, 1.0)

    # Color ramp: low blue-green -> mid green-amber -> high warm brown-white; mark steep cells (>30deg) in red tint
    r_c = np.clip(45 + 210 * np.maximum(0.0, norm * 1.4 - 0.25), 0, 255)
    g_c = np.clip(90 + 150 * (1.0 - np.abs(norm - 0.45) * 1.6), 0, 255)
    b_c = np.clip(175 * (1.0 - norm * 1.15) + 45, 0, 255)
    steep_mask = s_mat > 30.0
    r_c = np.where(steep_mask, np.minimum(255, r_c * 0.5 + 125), r_c)
    g_c = np.where(steep_mask, g_c * 0.45, g_c)
    b_c = np.where(steep_mask, b_c * 0.45, b_c)

    map_rgb = np.stack([r_c, g_c, b_c], axis=-1).astype(np.uint8)
    map_im = Image.fromarray(map_rgb, mode="RGB").resize((420, 420), Image.Resampling.BILINEAR)

    canvas = Image.new("RGB", (760, 480), (16, 20, 28))
    draw = ImageDraw.Draw(canvas)
    summ = graph.get("elevationSummary") or {}
    header = (
        f"ELEVATION CONTOUR & VERTICAL PROFILES | "
        f"Y: {min_y:.1f}..{max_y:.1f} (dY={max_y - min_y:.1f} studs) | "
        f"Multi-Level Zones: {summ.get('multiLevelZones', 0)}"
    )
    draw.rectangle([0, 0, 760, 36], fill=(24, 30, 42))
    draw.text((12, 10), header[:92], fill=(235, 242, 255))

    mx0, my0 = 16, 48
    canvas.paste(map_im, (mx0, my0))
    draw.rectangle([mx0, my0, mx0 + 420, my0 + 420], outline=(80, 96, 122), width=2)

    # Overlay occupied buildings & multi-level markers
    min_x, max_x = xs[0], xs[-1]
    min_z, max_z = zs[0], zs[-1]
    span_x = max(1.0, max_x - min_x)
    span_z = max(1.0, max_z - min_z)

    def _to_px(wx: float, wz: float) -> tuple[int, int]:
        u = max(0.0, min(1.0, (wx - min_x) / span_x))
        v = max(0.0, min(1.0, (wz - min_z) / span_z))
        return mx0 + int(round(u * 419)), my0 + int(round(v * 419))

    for ob in (graph.get("occupiedBoxes") or [])[:30]:
        bmin = ob.get("min")
        bmax = ob.get("max")
        if isinstance(bmin, list) and isinstance(bmax, list) and len(bmin) >= 3 and len(bmax) >= 3:
            p1 = _to_px(float(bmin[0]), float(bmin[2]))
            p2 = _to_px(float(bmax[0]), float(bmax[2]))
            draw.rectangle([min(p1[0], p2[0]), min(p1[1], p2[1]), max(p1[0], p2[0]), max(p1[1], p2[1])], outline=(255, 224, 102), width=2)

    for vp in (graph.get("verticalProbes") or [])[:16]:
        if int(vp.get("layerCount") or 0) >= 2:
            px, pz = _to_px(float(vp["x"]), float(vp["z"]))
            draw.ellipse([px - 5, pz - 5, px + 5, pz + 5], fill=(96, 220, 255), outline=(15, 20, 30))
            draw.text((px + 7, pz - 6), f"L{vp['layerCount']}", fill=(255, 255, 255))

    # Draw X cross-section (mid Z) and Z cross-section (mid X) on the right side
    def _draw_profile(title: str, vals: np.ndarray, box_x: int, box_y: int, bw: int, bh: int, color: tuple[int, int, int]) -> None:
        draw.rectangle([box_x, box_y, box_x + bw, box_y + bh], fill=(24, 30, 42), outline=(66, 80, 104))
        draw.text((box_x + 8, box_y + 6), title, fill=(215, 228, 248))
        pts: list[tuple[int, int]] = []
        n = len(vals)
        for i, v in enumerate(vals):
            px = box_x + 14 + int(round((i / max(1, n - 1)) * (bw - 28)))
            py = box_y + bh - 18 - int(round(((float(v) - min_y) / span_y) * (bh - 48)))
            pts.append((px, py))
        if len(pts) >= 2:
            poly = [(pts[0][0], box_y + bh - 18)] + pts + [(pts[-1][0], box_y + bh - 18)]
            draw.polygon(poly, fill=(color[0] // 3, color[1] // 3, color[2] // 3))
            draw.line(pts, fill=color, width=3)
        draw.text((box_x + 8, box_y + bh - 16), f"min {min_y:.1f}  |  max {max_y:.1f} studs", fill=(150, 168, 195))

    mid_z = nz // 2
    mid_x = nx // 2
    _draw_profile("X Cross-Section (West -> East)", filled[mid_z, :], 452, 48, 292, 195, (90, 225, 165))
    _draw_profile("Z Cross-Section (North -> South)", filled[:, mid_x], 452, 260, 292, 208, (110, 185, 255))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="PNG")
    return out_path


async def export_scene_spatial_graph(
    studio_bridge: StudioBridge,
    *,
    focus_center: list[float] | None = None,
    focus_radius: float = 280.0,
    max_objects: int = 80,
    grid_n: int = 10,
    out_contour_path: Path | None = None,
) -> dict[str, Any]:
    luau = build_scene_graph_luau(
        focus_center=focus_center,
        focus_radius=focus_radius,
        max_objects=max_objects,
        grid_n=grid_n,
    )
    raw = await studio_bridge.execute_luau(luau, timeout=30.0)
    parsed = _extract_tagged_json(raw, "GAMECRAFT_SCENE_GRAPH:")
    if parsed.get("ok") and out_contour_path is not None:
        try:
            saved = await asyncio.to_thread(render_elevation_contour_and_profiles, parsed, out_contour_path)
            if saved is not None:
                parsed["elevationContourPath"] = str(saved)
        except Exception:
            pass
    return parsed


# ---------------------------------------------------------------------------
# 2. Declarative Batch Scene Patch Compiler (Atomic, Auto-Ground, Poisson)
# ---------------------------------------------------------------------------
def _validate_scatter_clear_targets(patch: dict[str, Any]) -> None:
    """Reject ambiguous destructive targets before dispatch, including in a mixed patch."""
    ops = patch.get("ops")
    if not isinstance(ops, (list, tuple)):
        return
    for index, op in enumerate(ops, 1):
        if not isinstance(op, dict) or op.get("op") not in ("scatter_clusters", "scatter_poisson"):
            continue
        if op.get("clearFolder") is not True or "parentFolder" not in op:
            continue  # The compiler supplies a dedicated nested folder when omitted.
        path = op["parentFolder"]
        parts = path.split(".") if isinstance(path, str) else []
        if parts and parts[0] == "game":
            parts.pop(0)
        if len(parts) < 2 or any(not p or p.strip() != p or p.lower() == "game" for p in parts):
            raise ValueError(f"ops[{index}].parentFolder must identify a folder below a service to clear it.")


def compile_scene_patch_luau(patch: dict[str, Any]) -> str:
    """Compile a declarative JSON Scene Patch into a single atomic ChangeHistoryService Luau script."""
    if not isinstance(patch, dict):
        raise ValueError("patch must be a JSON object")
    _validate_scatter_clear_targets(patch)
    patch_json = json.dumps(patch, ensure_ascii=False)
    # Safely embed JSON as a Lua long-bracket string with unique level
    eq = "====="
    while f"]{eq}]" in patch_json:
        eq += "="

    return f"""
local ChangeHistoryService = game:GetService("ChangeHistoryService")
local HttpService = game:GetService("HttpService")
local Lighting = game:GetService("Lighting")
local Workspace = game:GetService("Workspace")
local Terrain = Workspace:FindFirstChildOfClass("Terrain")

local patch = HttpService:JSONDecode([{eq}[{patch_json}]{eq}])
local label = tostring(patch.label or "GameCraft Declarative Scene Patch")
local rec = ChangeHistoryService:TryBeginRecording("GameCraftPatch_" .. tostring(os.clock()), label)

local stats = {{
  ok = true,
  label = label,
  appliedOps = 0,
  placedCount = 0,
  groundedCount = 0,
  restyledCount = 0,
  skippedCollisions = 0,
  errors = {{}},
}}

local function resolvePath(pathStr)
  if type(pathStr) ~= "string" or pathStr == "" then return nil end
  local cur = game
  for seg in string.gmatch(pathStr, "[^%.]+") do
    if seg == "game" then
      cur = game
    else
      local okF, nxt = pcall(function() return cur:FindFirstChild(seg) end)
      if not okF or not nxt then
        if cur == game then
          local okS, svc = pcall(function() return game:GetService(seg) end)
          nxt = okS and svc or nil
        end
      end
      if not nxt then return nil end
      cur = nxt
    end
  end
  return cur
end

local function parseColor(val)
  if type(val) == "string" and string.sub(val, 1, 1) == "#" and #val == 7 then
    local r = tonumber(string.sub(val, 2, 3), 16) or 255
    local g = tonumber(string.sub(val, 4, 5), 16) or 255
    local b = tonumber(string.sub(val, 6, 7), 16) or 255
    return Color3.fromRGB(r, g, b)
  elseif type(val) == "table" and #val >= 3 then
    local a, b, c = tonumber(val[1]) or 0, tonumber(val[2]) or 0, tonumber(val[3]) or 0
    if a <= 1 and b <= 1 and c <= 1 then return Color3.new(a, b, c) end
    return Color3.fromRGB(a, b, c)
  end
  return nil
end

local function raycastGround(x, z, startY, ignoreList, targetY)
  -- Multi-layer support: when targetY is provided, probe from just above targetY so 1st-floor / under-bridge props never snap to roof!
  if targetY ~= nil then
    local rpL = RaycastParams.new()
    rpL.FilterType = Enum.RaycastFilterType.Exclude
    rpL.FilterDescendantsInstances = ignoreList or {{}}
    local hL = Workspace:Raycast(Vector3.new(x, tonumber(targetY) + 8, z), Vector3.new(0, -180, 0), rpL)
    if hL then return hL end
  end
  local rp = RaycastParams.new()
  if Terrain then
    rp.FilterType = Enum.RaycastFilterType.Include
    rp.FilterDescendantsInstances = {{Terrain}}
    local h = Workspace:Raycast(Vector3.new(x, startY or 450, z), Vector3.new(0, -1200, 0), rp)
    if h then return h end
  end
  rp.FilterType = Enum.RaycastFilterType.Exclude
  rp.FilterDescendantsInstances = ignoreList or {{}}
  return Workspace:Raycast(Vector3.new(x, startY or 450, z), Vector3.new(0, -1200, 0), rp)
end

-- 5-point (center + 4 bottom corners) grounding prevents one corner floating on slopes; optionally adds foundation plinth on steep slopes.
local function groundInstance(inst, sinkOffset, targetY, maxSlopeDeg, autoFoundation)
  local sink = tonumber(sinkOffset) or 0.08
  local cf, sz = nil, nil
  if inst:IsA("Model") then
    local okB, bcf, bsz = pcall(function() return inst:GetBoundingBox() end)
    if not okB or not bcf or not bsz then return false, 0 end
    cf, sz = bcf, bsz
  elseif inst:IsA("BasePart") then
    cf, sz = inst.CFrame, inst.Size
  else
    return false, 0
  end

  local hx = math.min(sz.X * 0.42, 40)
  local hz = math.min(sz.Z * 0.42, 40)
  local probeOffsets = {{
    Vector3.new(0, 0, 0),
    Vector3.new(-hx, 0, -hz),
    Vector3.new(hx, 0, -hz),
    Vector3.new(-hx, 0, hz),
    Vector3.new(hx, 0, hz),
  }}
  local startY = cf.Position.Y + sz.Y + 40
  local minHitY, maxHitY, maxSlope = 1e9, -1e9, 0
  local hitCount = 0
  for _, off in ipairs(probeOffsets) do
    local wp = cf.Position + off
    local h = raycastGround(wp.X, wp.Z, startY, {{inst}}, targetY)
    if h then
      hitCount += 1
      if h.Position.Y < minHitY then minHitY = h.Position.Y end
      if h.Position.Y > maxHitY then maxHitY = h.Position.Y end
      local sl = math.deg(math.acos(math.clamp(h.Normal.Y, -1, 1)))
      if sl > maxSlope then maxSlope = sl end
    end
  end
  if hitCount == 0 then return false, 0 end

  local bottomY = cf.Position.Y - sz.Y * 0.5
  local dy = (minHitY - sink) - bottomY
  if inst:IsA("Model") then
    inst:PivotTo(inst:GetPivot() + Vector3.new(0, dy, 0))
  else
    inst.CFrame = inst.CFrame + Vector3.new(0, dy, 0)
  end

  -- Optional stone foundation skirt when ground delta across footprint is steep (> 1.5 studs)
  local slopeDelta = maxHitY - minHitY
  if autoFoundation and inst:IsA("Model") and slopeDelta >= 1.5 and sz.X >= 6 and sz.Z >= 6 then
    local existing = inst:FindFirstChild("_AutoFoundationPlinth")
    if existing then existing:Destroy() end
    local plinth = Instance.new("Part")
    plinth.Name = "_AutoFoundationPlinth"
    plinth.Anchored = true
    plinth.Material = Enum.Material.Cobblestone
    plinth.Color = Color3.fromRGB(108, 104, 98)
    local ph = math.min(24, slopeDelta + 2.5)
    plinth.Size = Vector3.new(sz.X * 0.96, ph, sz.Z * 0.96)
    plinth.CFrame = CFrame.new(cf.Position.X, (minHitY - sink) - ph * 0.5 + 0.6, cf.Position.Z)
    plinth.Parent = inst
  end
  return true, maxSlope
end

local function pointSegmentDistSq2D(px, pz, ax, az, bx, bz)
  local vx, vz = bx - ax, bz - az
  local wx, wz = px - ax, pz - az
  local lenSq = vx * vx + vz * vz
  local t = 0
  if lenSq > 1e-6 then
    t = math.clamp((wx * vx + wz * vz) / lenSq, 0, 1)
  end
  local cx, cz = ax + t * vx, az + t * vz
  local dx, dz = px - cx, pz - cz
  return dx * dx + dz * dz
end

local function hitsRoadCorridors(x, z, corridors)
  if type(corridors) ~= "table" then return false end
  for _, seg in ipairs(corridors) do
    if type(seg) == "table" and #seg >= 5 then
      local halfW = (tonumber(seg[5]) or 10) * 0.5
      local d2 = pointSegmentDistSq2D(x, z, tonumber(seg[1]) or 0, tonumber(seg[2]) or 0, tonumber(seg[3]) or 0, tonumber(seg[4]) or 0)
      if d2 <= halfW * halfW then return true end
    end
  end
  return false
end

local function collectOccupiedBoxes(excludeFolder)
  local boxes = {{}}
  for _, child in ipairs(Workspace:GetChildren()) do
    if child ~= excludeFolder and not child:IsA("Terrain") and not child:IsA("Camera") then
      local list = child:IsA("Folder") and child:GetChildren() or {{child}}
      for _, inst in ipairs(list) do
        if inst:IsA("Model") then
          local okB, cf, sz = pcall(function() return inst:GetBoundingBox() end)
          if okB and cf and sz and sz.X < 220 and sz.Z < 220 then
            table.insert(boxes, {{min = cf.Position - sz*0.5, max = cf.Position + sz*0.5}})
          end
        elseif inst:IsA("BasePart") and inst.Size.Magnitude >= 4 and inst.Size.X < 220 then
          table.insert(boxes, {{min = inst.Position - inst.Size*0.5, max = inst.Position + inst.Size*0.5}})
        end
      end
    end
  end
  return boxes
end

local function hitsOccupied(x, z, pad, boxes)
  for _, b in ipairs(boxes) do
    if x >= (b.min.X - pad) and x <= (b.max.X + pad) and z >= (b.min.Z - pad) and z <= (b.max.Z + pad) then
      return true
    end
  end
  return false
end

local function ensureFolder(pathStr, forClear)
  if type(pathStr) ~= "string" or pathStr == "" then
    if forClear then error("Expected a nested parentFolder") end
    return Workspace
  end
  local cur = Workspace
  if forClear then
    -- Never fall back to a similarly named Workspace path for a missing service.
    local root, rest = string.match(string.gsub(pathStr, "^game%.", ""), "^([^.]+)%.(.+)$")
    if not root then error("Expected a nested parentFolder") end
    cur = string.lower(root) == "workspace" and Workspace or resolvePath(root)
    if not cur or cur == game then error("Unknown parentFolder root") end
    pathStr = rest
  else
    local existing = resolvePath(pathStr)
    if existing then return existing end
  end
  for seg in string.gmatch(pathStr, "[^%.]+") do
    if forClear or (seg ~= "game" and seg ~= "Workspace") then
      local nxt = cur:FindFirstChild(seg)
      if not nxt then
        nxt = Instance.new("Folder")
        nxt.Name = seg
        nxt.Parent = cur
      end
      cur = nxt
    end
  end
  return cur
end

local function clearScatterFolder(folder)
  if not folder or folder == game or folder == Workspace or folder.Parent == game
      or not folder:IsA("Folder") or not folder:IsDescendantOf(game) then
    error("Refusing to clear a service or non-folder parentFolder")
  end
  folder:ClearAllChildren()
end

local okAll, errAll = pcall(function()
  -- 1) Declarative Lighting / Atmosphere / ColorCorrection patch
  if type(patch.lighting) == "table" then
    local L = patch.lighting
    if L.clockTime ~= nil then Lighting.ClockTime = tonumber(L.clockTime) end
    if L.brightness ~= nil then Lighting.Brightness = tonumber(L.brightness) end
    if L.exposure ~= nil then Lighting.ExposureCompensation = tonumber(L.exposure) end
    if L.ambient ~= nil then local c = parseColor(L.ambient); if c then Lighting.Ambient = c end end
    if L.outdoorAmbient ~= nil then local c = parseColor(L.outdoorAmbient); if c then Lighting.OutdoorAmbient = c end end
    if L.atmosphereDensity ~= nil or L.atmosphereColor ~= nil or L.atmosphereHaze ~= nil then
      local atm = Lighting:FindFirstChildOfClass("Atmosphere") or Instance.new("Atmosphere", Lighting)
      if L.atmosphereDensity ~= nil then atm.Density = tonumber(L.atmosphereDensity) end
      if L.atmosphereHaze ~= nil then atm.Haze = tonumber(L.atmosphereHaze) end
      if L.atmosphereColor ~= nil then local c = parseColor(L.atmosphereColor); if c then atm.Color = c end end
    end
    if L.ccSaturation ~= nil or L.ccContrast ~= nil or L.ccTint ~= nil then
      local cc = Lighting:FindFirstChildOfClass("ColorCorrectionEffect") or Instance.new("ColorCorrectionEffect", Lighting)
      if L.ccSaturation ~= nil then cc.Saturation = tonumber(L.ccSaturation) end
      if L.ccContrast ~= nil then cc.Contrast = tonumber(L.ccContrast) end
      if L.ccTint ~= nil then local c = parseColor(L.ccTint); if c then cc.TintColor = c end end
    end
    stats.appliedOps += 1
  end

  -- 2) Declarative Spatial Ops
  local ops = type(patch.ops) == "table" and patch.ops or {{}}
  for idx, op in ipairs(ops) do
    local kind = tostring(op.op or "")
    if kind == "ground_align" then
      local target = resolvePath(op.targetPath)
      if target then
        local targets = op.childrenOnly and target:GetChildren() or {{target}}
        for _, item in ipairs(targets) do
          if groundInstance(item, op.sinkOffset, op.targetY, op.maxSlopeDeg, op.autoFoundation == true) then stats.groundedCount += 1 end
        end
        stats.appliedOps += 1
      else
        table.insert(stats.errors, "op[" .. idx .. "] target not found: " .. tostring(op.targetPath))
      end
    elseif kind == "move_transform" then
      local target = resolvePath(op.targetPath)
      if target and (target:IsA("Model") or target:IsA("BasePart")) then
        local curPivot = target:IsA("Model") and target:GetPivot() or target.CFrame
        local pos = curPivot.Position
        if type(op.position) == "table" and #op.position >= 3 then
          pos = Vector3.new(tonumber(op.position[1]) or pos.X, tonumber(op.position[2]) or pos.Y, tonumber(op.position[3]) or pos.Z)
        elseif type(op.offset) == "table" and #op.offset >= 3 then
          pos = pos + Vector3.new(tonumber(op.offset[1]) or 0, tonumber(op.offset[2]) or 0, tonumber(op.offset[3]) or 0)
        end
        local yawNum = tonumber(op.yawDeg)
        local rot = yawNum ~= nil and CFrame.Angles(0, math.rad(yawNum), 0) or (curPivot - curPivot.Position)
        if target:IsA("Model") then target:PivotTo(CFrame.new(pos) * rot) else target.CFrame = CFrame.new(pos) * rot end
        if op.autoGround ~= false then
          if groundInstance(target, op.sinkOffset, op.targetY, op.maxSlopeDeg, op.autoFoundation == true) then stats.groundedCount += 1 end
        end
        stats.appliedOps += 1
      else
        table.insert(stats.errors, "op[" .. idx .. "] target not found or not Model/BasePart: " .. tostring(op.targetPath))
      end
    elseif kind == "restyle" then
      local target = resolvePath(op.targetPath)
      if target then
        local col = parseColor(op.color)
        local mat = nil
        if op.material then
          local okM, resolvedMat = pcall(function() return Enum.Material[tostring(op.material)] end)
          if okM and resolvedMat then
            mat = resolvedMat
          else
            table.insert(stats.errors, "op[" .. idx .. "] invalid material: " .. tostring(op.material))
          end
        end
        local function applyPart(p)
          if not p:IsA("BasePart") then return end
          if op.nameContains and not string.find(string.lower(p.Name), string.lower(tostring(op.nameContains)), 1, true) then return end
          if col then p.Color = col end
          if mat then p.Material = mat end
          if op.transparency ~= nil then p.Transparency = tonumber(op.transparency) end
          if op.castShadow ~= nil then p.CastShadow = (op.castShadow == true) end
          stats.restyledCount += 1
        end
        applyPart(target)
        for _, d in ipairs(target:GetDescendants()) do applyPart(d) end
        stats.appliedOps += 1
      else
        table.insert(stats.errors, "op[" .. idx .. "] target not found: " .. tostring(op.targetPath))
      end
    elseif kind == "place_clone" then
      local tpl = resolvePath(op.templatePath)
      if tpl then
        local parentF = ensureFolder(op.parentFolder or "Workspace.GameCraftPlaced")
        local boxes = (op.avoidExisting ~= false) and collectOccupiedBoxes(parentF) or {{}}
        local px = tonumber(op.x) or 0
        local pz = tonumber(op.z) or 0
        local pad = tonumber(op.avoidPadding) or 4.0
        local corridors = op.roadCorridors or patch.roadCorridors
        if ((op.avoidExisting ~= false) and hitsOccupied(px, pz, pad, boxes)) or hitsRoadCorridors(px, pz, corridors) then
          stats.skippedCollisions += 1
        else
          local clone = tpl:Clone()
          if op.name then clone.Name = tostring(op.name) end
          clone.Parent = parentF
          if op.scale and clone:IsA("Model") then pcall(function() clone:ScaleTo(tonumber(op.scale)) end) end
          local yawDegVal = tonumber(op.yawDeg)
          if yawDegVal == nil and type(op.facePoint) == "table" and #op.facePoint >= 2 then
            local fx = tonumber(op.facePoint[1]) or px
            local fz = (#op.facePoint >= 3 and tonumber(op.facePoint[3])) or tonumber(op.facePoint[2]) or pz
            yawDegVal = math.deg(math.atan2(fx - px, fz - pz))
          end
          local yaw = math.rad(yawDegVal or 0)
          local targetCF = CFrame.new(px, tonumber(op.targetY or op.y) or 50, pz) * CFrame.Angles(0, yaw, 0)
          if clone:IsA("Model") then clone:PivotTo(targetCF) elseif clone:IsA("BasePart") then clone.CFrame = targetCF end
          if op.autoGround ~= false then
            if groundInstance(clone, op.sinkOffset, op.targetY, op.maxSlopeDeg, op.autoFoundation == true) then stats.groundedCount += 1 end
          end
          stats.placedCount += 1
        end
        stats.appliedOps += 1
      else
        table.insert(stats.errors, "op[" .. idx .. "] template not found: " .. tostring(op.templatePath))
      end
    elseif kind == "scatter_clusters" then
      -- 3-Tier Ecological Cluster Placement: 1 Hero + 1-2 Mid Companions + 2-4 Base Ground Cover (avoids buildings & roads!)
      local heroTpl = resolvePath(op.heroTemplatePath or op.templatePath)
      local midTpl = resolvePath(op.midTemplatePath or op.heroTemplatePath or op.templatePath)
      local baseTpl = resolvePath(op.groundCoverTemplatePath or "")
      if not heroTpl then
        table.insert(stats.errors, "op[" .. idx .. "] heroTemplatePath not found for scatter_clusters")
      else
        local parentF = ensureFolder(op.parentFolder or "Workspace.GameCraftEcoClusters", op.clearFolder == true)
        if op.clearFolder == true then clearScatterFolder(parentF) end
        local boxes = (op.avoidExisting ~= false) and collectOccupiedBoxes(parentF) or {{}}
        local corridors = op.roadCorridors or patch.roadCorridors
        local ctr = type(op.center) == "table" and op.center or {{0, 0}}
        local cx = tonumber(ctr[1]) or 0
        local cz = (#ctr >= 3 and tonumber(ctr[3])) or tonumber(ctr[2]) or 0
        local radius = tonumber(op.radius) or 75
        local clusterCount = math.min(40, math.max(1, tonumber(op.clusterCount) or 8))
        local minSp = math.max(8.0, tonumber(op.minSpacing) or 18.0)
        local maxSlope = tonumber(op.maxSlopeDeg) or 28
        local pad = tonumber(op.avoidPadding) or 5.0
        local rng = Random.new(tonumber(op.seed) or 2026)
        local centers = {{}}
        local function spawnOne(tplObj, x, z, sc, sink, disableQuery)
          local h = raycastGround(x, z, 450, {{parentF}}, op.targetY)
          if not h or h.Material == Enum.Material.Water then return false end
          local sl = math.deg(math.acos(math.clamp(h.Normal.Y, -1, 1)))
          if sl > maxSlope then return false end
          local cl = tplObj:Clone()
          cl.Parent = parentF
          if cl:IsA("Model") then pcall(function() cl:ScaleTo(sc) end) end
          local cf = CFrame.new(x, h.Position.Y, z) * CFrame.Angles(0, rng:NextNumber(0, math.pi * 2), 0)
          if cl:IsA("Model") then cl:PivotTo(cf) elseif cl:IsA("BasePart") then cl.CFrame = cf end
          groundInstance(cl, sink, op.targetY, maxSlope, false)
          if disableQuery then
            for _, d in ipairs(cl:GetDescendants()) do
              if d:IsA("BasePart") then d.CanCollide = false; d.CanTouch = false; d.CanQuery = false end
            end
          end
          stats.placedCount += 1
          stats.groundedCount += 1
          return true
        end
        for _ = 1, clusterCount * 14 do
          if #centers >= clusterCount then break end
          local ang = rng:NextNumber(0, math.pi * 2)
          local rad = radius * math.sqrt(rng:NextNumber(0, 1))
          local hx, hz = cx + math.cos(ang) * rad, cz + math.sin(ang) * rad
          local okPos = not hitsRoadCorridors(hx, hz, corridors) and not ((op.avoidExisting ~= false) and hitsOccupied(hx, hz, pad, boxes))
          if okPos then
            for _, p in ipairs(centers) do
              if ((hx - p[1])^2 + (hz - p[2])^2) < (minSp * minSp) then okPos = false; break end
            end
          end
          if okPos and spawnOne(heroTpl, hx, hz, rng:NextNumber(0.95, 1.18), op.sinkOffset or 0.15, false) then
            table.insert(centers, {{hx, hz}})
            if midTpl then
              local nMid = rng:NextInteger(1, 2)
              for _m = 1, nMid do
                local ma = rng:NextNumber(0, math.pi * 2)
                local mr = rng:NextNumber(4.5, 9.5)
                local mx, mz = hx + math.cos(ma) * mr, hz + math.sin(ma) * mr
                if not hitsRoadCorridors(mx, mz, corridors) then
                  spawnOne(midTpl, mx, mz, rng:NextNumber(0.62, 0.86), 0.12, false)
                end
              end
            end
            if baseTpl then
              local nBase = rng:NextInteger(2, 4)
              for _b = 1, nBase do
                local ba = rng:NextNumber(0, math.pi * 2)
                local br = rng:NextNumber(1.6, 5.2)
                local bx, bz = hx + math.cos(ba) * br, hz + math.sin(ba) * br
                if not hitsRoadCorridors(bx, bz, corridors) then
                  spawnOne(baseTpl, bx, bz, rng:NextNumber(0.75, 1.15), 0.1, true)
                end
              end
            end
          end
        end
        stats.appliedOps += 1
      end
    elseif kind == "scatter_poisson" then
      local tplList = {{}}
      if type(op.templatePaths) == "table" then
        for _, tp in ipairs(op.templatePaths) do
          local r = resolvePath(tp)
          if r then table.insert(tplList, r) end
        end
      elseif op.templatePath then
        local r = resolvePath(op.templatePath)
        if r then table.insert(tplList, r) end
      end
      if #tplList == 0 then
        table.insert(stats.errors, "op[" .. idx .. "] no valid templates for scatter_poisson")
      else
        local parentF = ensureFolder(op.parentFolder or "Workspace.GameCraftBiomeScatter", op.clearFolder == true)
        if op.clearFolder == true then clearScatterFolder(parentF) end
        local boxes = (op.avoidExisting ~= false) and collectOccupiedBoxes(parentF) or {{}}
        local ctr = type(op.center) == "table" and op.center or {{0, 0}}
        local cx = tonumber(ctr[1]) or 0
        local cz = (#ctr >= 3 and tonumber(ctr[3])) or tonumber(ctr[2]) or 0
        local radius = tonumber(op.radius) or 60
        local targetCount = math.min(250, math.max(1, tonumber(op.count) or 25))
        local minSp = math.max(1.5, tonumber(op.minSpacing) or 6.0)
        local maxSlope = tonumber(op.maxSlopeDeg) or 30
        local scaleMin = tonumber(op.scaleMin) or 0.85
        local scaleMax = tonumber(op.scaleMax) or 1.2
        local pad = tonumber(op.avoidPadding) or 3.5
        local tint = parseColor(op.colorTint)
        local rng = Random.new(tonumber(op.seed) or 1337)
        local placedPts = {{}}
        local attempts = targetCount * 12

        for _ = 1, attempts do
          if #placedPts >= targetCount then break end
          local ang = rng:NextNumber(0, math.pi * 2)
          local rad = radius * math.sqrt(rng:NextNumber(0, 1))
          local x = cx + math.cos(ang) * rad
          local z = cz + math.sin(ang) * rad
          local tooClose = false
          for _, p in ipairs(placedPts) do
            if ((x - p[1])^2 + (z - p[2])^2) < (minSp * minSp) then tooClose = true; break end
          end
          if not tooClose then
            local corridors = op.roadCorridors or patch.roadCorridors
            if ((op.avoidExisting ~= false) and hitsOccupied(x, z, pad, boxes)) or hitsRoadCorridors(x, z, corridors) then
              stats.skippedCollisions += 1
            else
              local hit = raycastGround(x, z, 450, {{parentF}}, op.targetY)
              if hit and hit.Material ~= Enum.Material.Water then
                local slope = math.deg(math.acos(math.clamp(hit.Normal.Y, -1, 1)))
                if slope <= maxSlope then
                  local tpl = tplList[rng:NextInteger(1, #tplList)]
                  local cl = tpl:Clone()
                  cl.Parent = parentF
                  local sc = rng:NextNumber(scaleMin, scaleMax)
                  if cl:IsA("Model") then pcall(function() cl:ScaleTo(sc) end) end
                  local cf = CFrame.new(x, hit.Position.Y, z) * CFrame.Angles(0, rng:NextNumber(0, math.pi * 2), 0)
                  if cl:IsA("Model") then cl:PivotTo(cf) elseif cl:IsA("BasePart") then cl.CFrame = cf end
                  groundInstance(cl, op.sinkOffset or 0.08, op.targetY, maxSlope, false)
                  if tint then
                    for _, d in ipairs(cl:GetDescendants()) do
                      if d:IsA("BasePart") then d.Color = d.Color:Lerp(tint, 0.35) end
                    end
                  end
                  table.insert(placedPts, {{x, z}})
                  stats.placedCount += 1
                  stats.groundedCount += 1
                end
              end
            end
          end
        end
        stats.appliedOps += 1
      end
    end
  end
end)

if not okAll then
  stats.ok = false
  table.insert(stats.errors, tostring(errAll))
  if rec then ChangeHistoryService:FinishRecording(rec, Enum.FinishRecordingOperation.Cancel) end
else
  if rec then ChangeHistoryService:FinishRecording(rec, Enum.FinishRecordingOperation.Commit) end
end
local _payload = "GAMECRAFT_SCENE_PATCH:" .. HttpService:JSONEncode(stats)
return _payload
"""


async def apply_declarative_scene_patch(
    studio_bridge: StudioBridge,
    patch: dict[str, Any],
) -> dict[str, Any]:
    luau = compile_scene_patch_luau(patch)
    raw = await studio_bridge.execute_luau(luau, timeout=45.0)
    return _extract_tagged_json(raw, "GAMECRAFT_SCENE_PATCH:")


# ---------------------------------------------------------------------------
# 3. Quantitative Visual Metrics vs Reference (Delta-E + Luminance + Saturation)
# ---------------------------------------------------------------------------
def _rgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    """Convert sRGB [0..255] array (..., 3) to CIE Lab for perceptual Delta-E calculation."""
    arr = np.clip(rgb.astype(np.float64) / 255.0, 0.0, 1.0)
    lin = np.where(arr <= 0.04045, arr / 12.92, ((arr + 0.055) / 1.055) ** 2.4)
    # sRGB -> XYZ (D65)
    x = lin[..., 0] * 0.4124564 + lin[..., 1] * 0.3575761 + lin[..., 2] * 0.1804375
    y = lin[..., 0] * 0.2126729 + lin[..., 1] * 0.7151522 + lin[..., 2] * 0.0721750
    z = lin[..., 0] * 0.0193339 + lin[..., 1] * 0.1191920 + lin[..., 2] * 0.9503041
    x /= 0.95047
    y /= 1.00000
    z /= 1.08883

    eps = 0.008856
    kappa = 903.3
    fx = np.where(x > eps, np.cbrt(x), (kappa * x + 16.0) / 116.0)
    fy = np.where(y > eps, np.cbrt(y), (kappa * y + 16.0) / 116.0)
    fz = np.where(z > eps, np.cbrt(z), (kappa * z + 16.0) / 116.0)
    L = 116.0 * fy - 16.0
    a = 500.0 * (fx - fy)
    b = 200.0 * (fy - fz)
    return np.stack([L, a, b], axis=-1)


def _mean_hex(rgb_region: np.ndarray) -> str:
    m = np.clip(np.round(rgb_region.reshape(-1, 3).mean(axis=0)), 0, 255).astype(int)
    return f"#{m[0]:02x}{m[1]:02x}{m[2]:02x}"


def _image_band_stats(path: Path) -> dict[str, Any]:
    with Image.open(path) as im:
        rgb = np.asarray(im.convert("RGB").resize((160, 90), Image.Resampling.BILINEAR), dtype=np.float64)
    h = rgb.shape[0]
    sky = rgb[: int(h * 0.30), :, :]
    mid = rgb[int(h * 0.30) : int(h * 0.68), :, :]
    ground = rgb[int(h * 0.68) :, :, :]

    lum = (0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]).mean()
    mx = rgb.max(axis=-1)
    mn = rgb.min(axis=-1)
    sat = np.where(mx > 1e-3, (mx - mn) / np.maximum(mx, 1e-3), 0.0).mean()

    sky_lum = float((0.2126 * sky[..., 0] + 0.7152 * sky[..., 1] + 0.0722 * sky[..., 2]).mean())
    mid_lum = float((0.2126 * mid[..., 0] + 0.7152 * mid[..., 1] + 0.0722 * mid[..., 2]).mean())
    gnd_lum = float((0.2126 * ground[..., 0] + 0.7152 * ground[..., 1] + 0.0722 * ground[..., 2]).mean())

    return {
        "meanLuminance": round(float(lum), 1),
        "meanSaturation": round(float(sat), 3),
        "skyLum": round(sky_lum, 1),
        "midLum": round(mid_lum, 1),
        "groundLum": round(gnd_lum, 1),
        "skyRgb": sky.reshape(-1, 3).mean(axis=0),
        "midRgb": mid.reshape(-1, 3).mean(axis=0),
        "groundRgb": ground.reshape(-1, 3).mean(axis=0),
        "skyHex": _mean_hex(sky),
        "midHex": _mean_hex(mid),
        "groundHex": _mean_hex(ground),
    }


def compute_visual_metrics_vs_reference(
    actual_image: Path,
    reference_image: Path | None,
) -> dict[str, Any]:
    """Compute perceptual Lab Delta-E, brightness & saturation deltas for AI-native tuning."""
    if not actual_image or not actual_image.is_file():
        return {"ok": False, "reason": "actual_image missing"}
    act = _image_band_stats(actual_image)
    out: dict[str, Any] = {
        "ok": True,
        "actual": {
            "luminance": act["meanLuminance"],
            "saturation": act["meanSaturation"],
            "skyHex": act["skyHex"],
            "midHex": act["midHex"],
            "groundHex": act["groundHex"],
        },
        "hasReference": False,
        "tuningHints": [],
    }
    if not reference_image or not reference_image.is_file():
        if act["meanLuminance"] < 55:
            out["tuningHints"].append(f"画面整体偏暗（亮度 {act['meanLuminance']}/255），建议提高照明亮度或曝光补偿")
        elif act["meanLuminance"] > 220:
            out["tuningHints"].append(f"画面整体过曝（亮度 {act['meanLuminance']}/255），建议降低 Bloom 或 Brightness")
        return out

    ref = _image_band_stats(reference_image)
    sky_de = float(np.linalg.norm(_rgb_to_lab(act["skyRgb"]) - _rgb_to_lab(ref["skyRgb"])))
    mid_de = float(np.linalg.norm(_rgb_to_lab(act["midRgb"]) - _rgb_to_lab(ref["midRgb"])))
    gnd_de = float(np.linalg.norm(_rgb_to_lab(act["groundRgb"]) - _rgb_to_lab(ref["groundRgb"])))
    overall_de = round((sky_de * 0.30 + mid_de * 0.35 + gnd_de * 0.35), 1)
    lum_delta = round(act["meanLuminance"] - ref["meanLuminance"], 1)
    sat_delta = round(act["meanSaturation"] - ref["meanSaturation"], 3)

    sky_lum_d = round(act["skyLum"] - ref["skyLum"], 1)
    mid_lum_d = round(act["midLum"] - ref["midLum"], 1)
    gnd_lum_d = round(act["groundLum"] - ref["groundLum"], 1)

    hints: list[str] = []
    if lum_delta < -14:
        hints.append(f"实机比效果图偏暗（整体亮度差 {lum_delta}；天空 {sky_lum_d:+.1f} / 中景 {mid_lum_d:+.1f} / 地面 {gnd_lum_d:+.1f}），建议提高 Lighting.Brightness 或 ExposureCompensation")
    elif lum_delta > 18:
        hints.append(f"实机比效果图偏亮/过曝（整体亮度差 +{lum_delta}；天空 {sky_lum_d:+.1f} / 中景 {mid_lum_d:+.1f} / 地面 {gnd_lum_d:+.1f}），建议略降 Brightness 或 Exposure")
    if sat_delta < -0.08:
        hints.append(f"实机比效果图偏灰淡（饱和度差 {sat_delta}），建议提高 ColorCorrection.Saturation 或植被/地面色彩饱和度")
    elif sat_delta > 0.12:
        hints.append(f"实机比效果图过饱和（饱和度差 +{sat_delta}），建议适度柔和主色调")
    if sky_de > 18:
        hints.append(f"天空与雾效色偏较大（ΔE={round(sky_de, 1)}：实机 {act['skyHex']} vs 效果图 {ref['skyHex']}），建议对齐 Atmosphere.Color/Decay")
    if mid_de > 20:
        hints.append(f"中景主地标区色调偏离效果图（ΔE={round(mid_de, 1)}：实机 {act['midHex']} vs 效果图 {ref['midHex']}，亮度差 {mid_lum_d:+.1f}），建议核对地标材质与补光")
    if gnd_de > 18:
        hints.append(f"地面与草地主色偏离效果图（ΔE={round(gnd_de, 1)}：实机 {act['groundHex']} vs 效果图 {ref['groundHex']}），建议校准地形/草地主色")

    out.update(
        {
            "hasReference": True,
            "reference": {
                "luminance": ref["meanLuminance"],
                "saturation": ref["meanSaturation"],
                "skyHex": ref["skyHex"],
                "midHex": ref["midHex"],
                "groundHex": ref["groundHex"],
            },
            "delta": {
                "overallDeltaE": overall_de,
                "skyDeltaE": round(sky_de, 1),
                "midDeltaE": round(mid_de, 1),
                "groundDeltaE": round(gnd_de, 1),
                "luminanceDelta": lum_delta,
                "skyLuminanceDelta": sky_lum_d,
                "midLuminanceDelta": mid_lum_d,
                "groundLuminanceDelta": gnd_lum_d,
                "saturationDelta": sat_delta,
            },
            "matchScore": max(0.0, min(10.0, round(10.0 - overall_de / 6.5, 1))),
            "tuningHints": hints,
        }
    )
    return out


# ---------------------------------------------------------------------------
# 4. Deterministic Geometry Assertions + Unified AI Evidence Packet
# ---------------------------------------------------------------------------
GEOMETRY_ASSERTIONS_LUAU = """
local HttpService = game:GetService("HttpService")
local Workspace = game:GetService("Workspace")

local floating = {}
local greyWhitebox = {}
local overlaps = {}
local topBoxes = {}

local function rayDown(pos, ignoreInst)
  local rp = RaycastParams.new()
  rp.FilterType = Enum.RaycastFilterType.Exclude
  rp.FilterDescendantsInstances = {ignoreInst}
  return Workspace:Raycast(pos + Vector3.new(0, 2, 0), Vector3.new(0, -120, 0), rp)
end

for _, child in ipairs(Workspace:GetChildren()) do
  if not child:IsA("Terrain") and not child:IsA("Camera") and child.Name ~= "__GAS_ISOLATE_STAGE__" and child.Name ~= "__GameCraftIsolationStage" and child.Name ~= "__DreamcraftIsolationStage" then
    local list = child:IsA("Folder") and child:GetChildren() or {child}
    for _, inst in ipairs(list) do
      if inst:IsA("Model") then
        local okB, cf, sz = pcall(function() return inst:GetBoundingBox() end)
        if okB and cf and sz and sz.Magnitude >= 2 and sz.X < 180 and sz.Z < 180 then
          local bottomY = cf.Position.Y - sz.Y * 0.5
          local hit = rayDown(Vector3.new(cf.Position.X, bottomY + 1, cf.Position.Z), inst)
          if hit then
            local gap = bottomY - hit.Position.Y
            if gap > 0.75 then
              table.insert(floating, {name = inst.Name, fullName = inst:GetFullName(), gapStuds = math.floor(gap*100+0.5)/100})
            end
          end
          table.insert(topBoxes, {name = inst.Name, fullName = inst:GetFullName(), min = cf.Position - sz*0.5, max = cf.Position + sz*0.5, vol = sz.X*sz.Y*sz.Z})
        end
        -- Check grey plastic whitebox blocks
        for _, d in ipairs(inst:GetDescendants()) do
          if d:IsA("BasePart") and d.Material == Enum.Material.Plastic and d.Size.Magnitude >= 8 then
            local c = d.Color
            if math.abs(c.R - c.G) < 0.05 and math.abs(c.G - c.B) < 0.05 and c.R > 0.45 and c.R < 0.75 then
              table.insert(greyWhitebox, d:GetFullName())
              if #greyWhitebox >= 15 then break end
            end
          end
        end
      end
    end
  end
end

-- Check major interpenetration overlaps (shrink by 1.2 studs to ignore touching edges)
for i = 1, math.min(#topBoxes, 60) do
  local a = topBoxes[i]
  for j = i + 1, math.min(#topBoxes, 60) do
    local b = topBoxes[j]
    local ox = math.min(a.max.X, b.max.X) - math.max(a.min.X, b.min.X)
    local oy = math.min(a.max.Y, b.max.Y) - math.max(a.min.Y, b.min.Y)
    local oz = math.min(a.max.Z, b.max.Z) - math.max(a.min.Z, b.min.Z)
    if ox > 1.5 and oy > 1.5 and oz > 1.5 then
      local interVol = ox * oy * oz
      local minVol = math.max(1, math.min(a.vol, b.vol))
      if (interVol / minVol) > 0.25 then
        table.insert(overlaps, {a = a.fullName, b = b.fullName, ratio = math.floor((interVol/minVol)*100)/100})
        if #overlaps >= 12 then break end
      end
    end
  end
  if #overlaps >= 12 then break end
end

local _payload = "GAMECRAFT_GEOM_ASSERT:" .. HttpService:JSONEncode({
  ok = true,
  floatingCount = #floating,
  floatingSample = {table.unpack(floating, 1, math.min(10, #floating))},
  greyWhiteboxCount = #greyWhitebox,
  greyWhiteboxSample = greyWhitebox,
  overlapCount = #overlaps,
  overlapSample = overlaps,
  checkedModels = #topBoxes,
})
return _payload
"""


async def build_ai_evidence_packet(
    studio_bridge: StudioBridge | None,
    *,
    actual_image: Path | None = None,
    reference_image: Path | None = None,
    changed_files: list[str] | None = None,
    console_errors: list[str] | None = None,
    run_studio_assertions: bool = True,
) -> dict[str, Any]:
    """Collect a single machine-readable Evidence Packet (geometry + ΔE metrics + console errors)."""
    packet: dict[str, Any] = {
        "ok": True,
        "geometryAssertions": None,
        "visualMetrics": None,
        "consoleErrors": list(console_errors or []),
        "changedFiles": list(changed_files or []),
        "proofImagePath": str(actual_image) if actual_image and actual_image.is_file() else "",
        "actionableIssues": [],
    }

    if run_studio_assertions and studio_bridge is not None:
        try:
            studios = await studio_bridge.list_studios(poll_attempts=1, poll_delay=0.1)
            if studios:
                raw = await studio_bridge.execute_luau(GEOMETRY_ASSERTIONS_LUAU, timeout=25.0)
                geom = _extract_tagged_json(raw, "GAMECRAFT_GEOM_ASSERT:")
                packet["geometryAssertions"] = geom
                if geom.get("floatingCount", 0) > 0:
                    names = ", ".join(x.get("name", "") for x in (geom.get("floatingSample") or [])[:5])
                    packet["actionableIssues"].append(
                        f"发现 {geom['floatingCount']} 个悬空模型（{names}），可用 studio_apply_scene_patch(op='ground_align') 一键贴地"
                    )
                if geom.get("overlapCount", 0) > 0:
                    packet["actionableIssues"].append(f"发现 {geom['overlapCount']} 对明显穿模重叠模型，需调整坐标避让")
                if geom.get("greyWhiteboxCount", 0) > 0:
                    packet["actionableIssues"].append(f"发现 {geom['greyWhiteboxCount']} 处未上色灰白模部件，需替换 PBR 材质")
        except Exception:
            pass

    if actual_image and actual_image.is_file():
        vm = await asyncio.to_thread(compute_visual_metrics_vs_reference, actual_image, reference_image)
        packet["visualMetrics"] = vm
        for h in vm.get("tuningHints") or []:
            packet["actionableIssues"].append(h)

    for err in packet["consoleErrors"][:5]:
        packet["actionableIssues"].append(f"运行期报错：{err}")

    packet["allClear"] = len(packet["actionableIssues"]) == 0
    return packet
