"""Tier-0 sub-second deterministic Studio micro-operation executor (delete/move/rotate/scale/visibility/color/ground).

Executes unambiguous single-target edits directly against Roblox Studio via ChangeHistoryService
when the user has pinned an exact Spatial Pick, avoiding 15-40s LLM round-trips and costing 0 tokens.
Falls back cleanly to the LLM Micro-Fast Lane whenever intent or target is ambiguous.
"""

from __future__ import annotations

import json
import math
import re
import time
from typing import Any

from ..engines.studio_bridge import StudioBridge, _luau_long_quote

_COMPOUND_GUARD_RE = re.compile(
    r"(顺便|并且|而且|同时|然后|再把|还要|以及|重构|重新做|建图|搭建|脚本|玩法|UI|动画|特效|效果图|检查|排查|分析|为什么|如果|否则|或者)",
    re.IGNORECASE,
)

_DELETE_RE = re.compile(
    r"^(?:请|帮我|把)?(?:这个|这处|整个|整棵|整座|这块|这一块|选中的|框选的|该)?(?:模型|部件|零件|物体|部分|元素)?(?:直接|立刻|马上)?(?:删掉|删除|移除|去掉|干掉|清掉)(?:它|这个|这个部件|这个零件|这个模型|整个模型|吧|一下)?[。！!？?]*$",
    re.IGNORECASE,
)
_DELETE_PREFIX_RE = re.compile(
    r"^(?:请|帮我)?(?:直接)?(?:删掉|删除|移除|去掉|干掉|清掉)(?:这个|这处|整个|整棵|整座|这块|这一块|选中的|框选的|该)?(?:模型|部件|零件|物体|部分|元素)?(?:吧|一下)?[。！!？?]*$",
    re.IGNORECASE,
)
_HIDE_RE = re.compile(
    r"^(?:请|帮我|把)?(?:这个|这处|整个|整棵|整座|这块|这一块|选中的|该)?(?:模型|部件|零件|物体)?(?:直接)?(隐藏|藏起来|显示|取消隐藏|显现)(?:它|这个|吧|一下)?[。！!？?]*$",
    re.IGNORECASE,
)
_GROUND_RE = re.compile(
    r"^(?:请|帮我|把)?(?:这个|这处|整个|整棵|整座|这块|这一块|选中的|该)?(?:模型|部件|零件|物体)?(?:精确|直接)?(?:贴地|落到地面|落位|贴合地面|贴地对齐)(?:吧|一下)?[。！!？?]*$",
    re.IGNORECASE,
)
_MOVE_DIR_RE = re.compile(
    r"(?:往|向|朝)?(上|下|左|右|前|后|东|西|南|北)(?:面|边|方)?(?:移|挪|移动|挪动|抬|抬高|升高|降|降低|平移|推进|拉近|推远)?(?:动)?\s*([+-]?\d+(?:\.\d+)?)\s*(?:格|studs?|米|单位)?",
    re.IGNORECASE,
)
_MOVE_COORD_RE = re.compile(
    r"(?:移到|移动到|挪到|放到|定位到)\s*[\(（]?\s*([+-]?\d+(?:\.\d+)?)\s*[,，\s]\s*([+-]?\d+(?:\.\d+)?)\s*[,，\s]\s*([+-]?\d+(?:\.\d+)?)\s*[\)）]?",
    re.IGNORECASE,
)
_ROTATE_RE = re.compile(
    r"(顺时针|逆时针)?(?:旋转|转动|转一下|转)\s*([+-]?\d+(?:\.\d+)?)\s*(?:度|°|deg)?",
    re.IGNORECASE,
)
_SCALE_RE = re.compile(
    r"(放大|缩小)(?:到|为)?\s*(\d+(?:\.\d+)?)\s*(?:倍|x|%)?",
    re.IGNORECASE,
)
_COLOR_HEX_RE = re.compile(r"(?:改色|颜色|换色|改成|换成).*?(#[0-9a-fA-F]{6})", re.IGNORECASE)
_COLOR_WORD_MAP: dict[str, str] = {
    "红色": "#DC2626", "红": "#DC2626",
    "绿色": "#22C55E", "绿": "#22C55E",
    "蓝色": "#3B82F6", "蓝": "#3B82F6",
    "黄色": "#FACC15", "黄": "#FACC15",
    "橙色": "#F97316", "橙": "#F97316",
    "紫色": "#A855F7", "紫": "#A855F7",
    "粉色": "#EC4899", "粉": "#EC4899",
    "白色": "#F8FAFC", "白": "#F8FAFC",
    "黑色": "#1E293B", "黑": "#1E293B",
    "灰色": "#94A3B8", "灰": "#94A3B8",
    "棕色": "#92400E", "褐色": "#78350F", "木色": "#A16207",
    "金色": "#EAB308", "青色": "#06B6D4",
}
_COLOR_WORD_RE = re.compile(
    r"(?:颜色|改色|换色|改成|换成)\s*(?:成|为)?\s*(" + "|".join(_COLOR_WORD_MAP.keys()) + r")",
    re.IGNORECASE,
)


def _pick_target_paths(
    picks: list[dict[str, Any]],
    focused_part_paths: list[str] | None,
    *,
    prefer_part: bool,
) -> list[str]:
    """Resolve exact Roblox Instance fullName(s) from pinned Spatial Pick(s)."""
    if focused_part_paths:
        return [str(p) for p in focused_part_paths if str(p).startswith("Workspace.")]
    targets: list[str] = []
    for p in picks:
        anchor = p.get("anchor") or {}
        if anchor.get("kind") != "roblox_studio":
            continue
        primary = anchor.get("primary") or {}
        hit = primary.get("hitInstance") or {}
        owner = primary.get("ownerModel") or {}
        hit_fn = str(hit.get("fullName") or "")
        owner_fn = str(owner.get("fullName") or "")
        chosen = (hit_fn or owner_fn) if prefer_part else (owner_fn or hit_fn)
        if chosen.startswith("Workspace.") and chosen not in targets:
            targets.append(chosen)
    return targets


def parse_direct_studio_micro_op(
    user_text: str,
    picks: list[dict[str, Any]],
    focused_part_paths: list[str] | None = None,
    *,
    camera: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Parse an unambiguous atomic Studio micro-edit on pinned Spatial Pick(s), or return None."""
    txt = (user_text or "").strip()
    if not txt or len(txt) > 56 or not picks:
        return None
    if not any((p.get("anchor") or {}).get("kind") == "roblox_studio" for p in picks):
        return None
    if _COMPOUND_GUARD_RE.search(txt):
        return None

    prefer_part = bool(focused_part_paths) or any(k in txt for k in ("部件", "零件", "这块", "这一块", "子部件"))
    if any(k in txt for k in ("整个模型", "整棵", "整座", "整体")) and not focused_part_paths:
        prefer_part = False

    targets = _pick_target_paths(picks, focused_part_paths, prefer_part=prefer_part)
    if not targets:
        return None

    # 1. Delete
    if _DELETE_RE.match(txt) or _DELETE_PREFIX_RE.match(txt):
        return {"op": "delete", "targets": targets, "label": f"删除 {len(targets)} 个目标"}

    # 2. Hide / Show
    m_hide = _HIDE_RE.match(txt)
    if m_hide:
        verb = m_hide.group(1)
        hidden = verb in ("隐藏", "藏起来")
        return {"op": "visibility", "targets": targets, "hidden": hidden, "label": ("隐藏" if hidden else "显示") + f" {len(targets)} 个目标"}

    # 3. Ground to surface
    if _GROUND_RE.match(txt):
        return {"op": "ground", "targets": targets, "label": f"贴地落位 {len(targets)} 个目标"}

    # 4. Move to exact coordinate
    m_coord = _MOVE_COORD_RE.search(txt)
    if m_coord:
        pos = [float(m_coord.group(1)), float(m_coord.group(2)), float(m_coord.group(3))]
        return {"op": "move_to", "targets": targets, "pos": pos, "label": f"移动到 ({pos[0]}, {pos[1]}, {pos[2]})"}

    # 5. Directional nudge (supports multi-axis like "往左移 3 格往上移 1 格")
    dir_matches = list(_MOVE_DIR_RE.finditer(txt))
    if dir_matches and any(k in txt for k in ("移", "挪", "抬", "降", "升", "推", "拉")):
        cam = camera if isinstance(camera, dict) else {}
        cam_right = cam.get("right") if isinstance(cam.get("right"), list) and len(cam.get("right")) == 3 else [1.0, 0.0, 0.0]
        cam_look = cam.get("look") if isinstance(cam.get("look"), list) and len(cam.get("look")) == 3 else [0.0, 0.0, -1.0]
        # Flatten right/look onto XZ plane for intuitive horizontal movement
        rx, rz = float(cam_right[0]), float(cam_right[2])
        rlen = math.hypot(rx, rz) or 1.0
        rx, rz = rx / rlen, rz / rlen
        fx, fz = float(cam_look[0]), float(cam_look[2])
        flen = math.hypot(fx, fz) or 1.0
        fx, fz = fx / flen, fz / flen

        dx, dy, dz = 0.0, 0.0, 0.0
        for m in dir_matches:
            d = m.group(1)
            amt = float(m.group(2))
            if d == "上":
                dy += amt
            elif d == "下":
                dy -= amt
            elif d == "右":
                dx += rx * amt
                dz += rz * amt
            elif d == "左":
                dx -= rx * amt
                dz -= rz * amt
            elif d == "前":
                dx += fx * amt
                dz += fz * amt
            elif d == "后":
                dx -= fx * amt
                dz -= fz * amt
            elif d == "东":
                dx += amt
            elif d == "西":
                dx -= amt
            elif d == "南":
                dz += amt
            elif d == "北":
                dz -= amt
        delta = [round(dx, 3), round(dy, 3), round(dz, 3)]
        if any(abs(v) > 1e-4 for v in delta):
            return {"op": "move_by", "targets": targets, "delta": delta, "label": f"平移 ({delta[0]:+.2f}, {delta[1]:+.2f}, {delta[2]:+.2f})"}

    # 6. Rotate around Y axis
    m_rot = _ROTATE_RE.search(txt)
    if m_rot:
        sign = -1.0 if (m_rot.group(1) or "") == "顺时针" else 1.0
        deg = sign * float(m_rot.group(2))
        return {"op": "rotate_y", "targets": targets, "degrees": deg, "label": f"Y 轴旋转 {deg:+.1f}°"}

    # 7. Uniform scale
    m_scale = _SCALE_RE.search(txt)
    if m_scale:
        verb = m_scale.group(1)
        val = float(m_scale.group(2))
        if "%" in txt and val > 2:
            val = val / 100.0
        if verb == "缩小" and val > 1.0:
            factor = round(1.0 / val, 4)
        else:
            factor = val
        if 0.05 <= factor <= 20.0:
            return {"op": "scale", "targets": targets, "factor": factor, "label": f"缩放 ×{factor}"}

    # 8. Recolor
    m_hex = _COLOR_HEX_RE.search(txt)
    if m_hex:
        hx = m_hex.group(1).upper()
        return {"op": "color", "targets": targets, "hex": hx, "label": f"改色 {hx}"}
    m_cw = _COLOR_WORD_RE.search(txt)
    if m_cw:
        hx = _COLOR_WORD_MAP[m_cw.group(1)]
        return {"op": "color", "targets": targets, "hex": hx, "label": f"改色 {m_cw.group(1)} ({hx})"}

    return None


def _build_micro_op_luau(spec: dict[str, Any]) -> str:
    payload_json = json.dumps(spec, ensure_ascii=False)
    quoted_payload = _luau_long_quote(payload_json)
    return f"""
local HttpService = game:GetService("HttpService")
local ChangeHistoryService = game:GetService("ChangeHistoryService")
local spec = HttpService:JSONDecode({quoted_payload})

local function findByFullName(fullName)
    local cur = game
    for seg in string.gmatch(fullName, "[^%.]+") do
        if seg == "Workspace" and cur == game then
            cur = workspace
        else
            cur = cur:FindFirstChild(seg)
        end
        if not cur then return nil end
    end
    return cur
end

local function hexToColor3(hex)
    hex = hex:gsub("#", "")
    local r = tonumber(hex:sub(1, 2), 16) or 255
    local g = tonumber(hex:sub(3, 4), 16) or 255
    local b = tonumber(hex:sub(5, 6), 16) or 255
    return Color3.fromRGB(r, g, b)
end

local rec = ChangeHistoryService:TryBeginRecording("DreamcraftMicroOp_" .. tostring(spec.op))
local ok, results = pcall(function()
    local out = {{}}
    for _, path in ipairs(spec.targets or {{}}) do
        local inst = findByFullName(path)
        if not inst then
            table.insert(out, {{ path = path, ok = false, error = "未找到实例" }})
        else
            local op = spec.op
            if op == "delete" then
                local name = inst.Name
                inst:Destroy()
                table.insert(out, {{ path = path, name = name, ok = true, action = "deleted" }})
            elseif op == "visibility" then
                local hide = spec.hidden == true
                local count = 0
                local function applyVis(obj)
                    if obj:IsA("BasePart") then
                        obj.Transparency = hide and 1 or 0
                        obj.CanCollide = not hide
                        count += 1
                    end
                end
                applyVis(inst)
                for _, d in ipairs(inst:GetDescendants()) do applyVis(d) end
                table.insert(out, {{ path = path, ok = true, parts = count, hidden = hide }})
            elseif op == "move_by" then
                local d = spec.delta
                local offset = Vector3.new(d[1], d[2], d[3])
                if inst:IsA("Model") then
                    local before = inst:GetPivot()
                    inst:PivotTo(before + offset)
                    local after = inst:GetPivot().Position
                    table.insert(out, {{ path = path, ok = true, pos = {{ math.floor(after.X*100+0.5)/100, math.floor(after.Y*100+0.5)/100, math.floor(after.Z*100+0.5)/100 }} }})
                elseif inst:IsA("BasePart") then
                    inst.CFrame = inst.CFrame + offset
                    local after = inst.Position
                    table.insert(out, {{ path = path, ok = true, pos = {{ math.floor(after.X*100+0.5)/100, math.floor(after.Y*100+0.5)/100, math.floor(after.Z*100+0.5)/100 }} }})
                else
                    table.insert(out, {{ path = path, ok = false, error = "对象不支持移动: " .. inst.ClassName }})
                end
            elseif op == "move_to" then
                local p = spec.pos
                local tgt = Vector3.new(p[1], p[2], p[3])
                if inst:IsA("Model") then
                    local cur = inst:GetPivot()
                    inst:PivotTo(CFrame.new(tgt) * (cur - cur.Position))
                    table.insert(out, {{ path = path, ok = true, pos = p }})
                elseif inst:IsA("BasePart") then
                    inst.CFrame = CFrame.new(tgt) * (inst.CFrame - inst.Position)
                    table.insert(out, {{ path = path, ok = true, pos = p }})
                else
                    table.insert(out, {{ path = path, ok = false, error = "对象不支持定位" }})
                end
            elseif op == "rotate_y" then
                local rad = math.rad(spec.degrees or 0)
                if inst:IsA("Model") then
                    inst:PivotTo(inst:GetPivot() * CFrame.Angles(0, rad, 0))
                    table.insert(out, {{ path = path, ok = true, degrees = spec.degrees }})
                elseif inst:IsA("BasePart") then
                    inst.CFrame = inst.CFrame * CFrame.Angles(0, rad, 0)
                    table.insert(out, {{ path = path, ok = true, degrees = spec.degrees }})
                else
                    table.insert(out, {{ path = path, ok = false, error = "对象不支持旋转" }})
                end
            elseif op == "scale" then
                local f = tonumber(spec.factor) or 1
                if inst:IsA("Model") then
                    inst:ScaleTo(inst:GetScale() * f)
                    table.insert(out, {{ path = path, ok = true, factor = f }})
                elseif inst:IsA("BasePart") then
                    inst.Size = inst.Size * f
                    table.insert(out, {{ path = path, ok = true, factor = f }})
                else
                    table.insert(out, {{ path = path, ok = false, error = "对象不支持缩放" }})
                end
            elseif op == "color" then
                local c3 = hexToColor3(spec.hex or "#FFFFFF")
                local count = 0
                if inst:IsA("BasePart") then inst.Color = c3; count += 1 end
                for _, d in ipairs(inst:GetDescendants()) do
                    if d:IsA("BasePart") then d.Color = c3; count += 1 end
                end
                table.insert(out, {{ path = path, ok = true, parts = count, hex = spec.hex }})
            elseif op == "ground" then
                local cf, sz
                if inst:IsA("Model") then cf, sz = inst:GetBoundingBox()
                elseif inst:IsA("BasePart") then cf, sz = inst.CFrame, inst.Size end
                if cf and sz then
                    local params = RaycastParams.new()
                    params.FilterType = Enum.RaycastFilterType.Exclude
                    params.FilterDescendantsInstances = {{ inst }}
                    local origin = Vector3.new(cf.Position.X, cf.Position.Y + sz.Y * 0.5 + 10, cf.Position.Z)
                    local hit = workspace:Raycast(origin, Vector3.new(0, -500, 0), params)
                    if hit then
                        local curBottom = cf.Position.Y - sz.Y * 0.5
                        local dy = hit.Position.Y - curBottom
                        local offset = Vector3.new(0, dy, 0)
                        if inst:IsA("Model") then inst:PivotTo(inst:GetPivot() + offset)
                        else inst.CFrame = inst.CFrame + offset end
                        table.insert(out, {{ path = path, ok = true, deltaY = math.floor(dy*100+0.5)/100 }})
                    else
                        table.insert(out, {{ path = path, ok = false, error = "下方 500 studs 内未探测到地面" }})
                    end
                else
                    table.insert(out, {{ path = path, ok = false, error = "对象无包围盒" }})
                end
            end
        end
    end
    return out
end)

if rec then
    ChangeHistoryService:FinishRecording(rec, ok and Enum.FinishRecordingOperation.Commit or Enum.FinishRecordingOperation.Cancel)
end

return HttpService:JSONEncode({{ ok = ok, op = spec.op, results = ok and results or {{}}, error = (not ok) and tostring(results) or "" }})
"""


async def execute_direct_studio_micro_op(
    bridge: StudioBridge,
    spec: dict[str, Any],
) -> dict[str, Any]:
    """Execute a parsed micro-op directly inside connected Roblox Studio."""
    t0 = time.perf_counter()
    luau = _build_micro_op_luau(spec)
    raw = await bridge.execute_luau(luau, timeout=15.0)
    parsed: dict[str, Any] = {}
    if isinstance(raw, dict):
        parsed = raw
    elif isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = {"ok": False, "error": raw[:200]}
    else:
        parsed = {"ok": False, "error": str(raw)[:200]}
    dur = round(time.perf_counter() - t0, 2)
    raw_results = parsed.get("results")
    results = raw_results if isinstance(raw_results, list) else []
    fallback_err = raw_results if isinstance(raw_results, str) else ""
    succeeded = [r for r in results if isinstance(r, dict) and r.get("ok")]
    failed = [r for r in results if isinstance(r, dict) and not r.get("ok")]
    return {
        "ok": bool(parsed.get("ok")) and len(succeeded) > 0 and len(failed) == 0,
        "op": spec["op"],
        "label": spec["label"],
        "targets": spec["targets"],
        "results": results,
        "succeeded": succeeded,
        "failed": failed,
        "durationSec": dur,
        "error": parsed.get("error") or fallback_err or (failed[0].get("error") if failed else ""),
    }
