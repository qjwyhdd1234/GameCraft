"""Batch 3 (C · M3 Playable Prototype) — Rainy Night Wayfinding & Live Playtest Tuning.

Implements:
- 3-choice core scoping for playable prototypes (never overwhelms with minor knobs)
- Complete self-contained Roblox Luau generator for "Rainy Night Wayfinding":
  Spawn -> Audio Beacon + Lost-Player Hint -> Light Campfire (ProximityPrompt) -> Feedback + One-Click Retry
- Live playtest hot-tuning separating immediate runtime params from deferred next-round structural changes
- Side-by-side movement/camera feel comparison (grounded / responsive / explorer)
- Selective commit: ONLY user-chosen parameters are written back to PlayableConfig.luau
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import time
from typing import Any
import uuid


PLAYABLE_ROOT_NAME = "__GAS_PLAYABLE_RAINY_CAMP__"
PLAYABLE_SERVER_SCRIPT_NAME = "__GAS_RainyCampCore"
PLAYABLE_VIEW_SCRIPT_NAME = "__GAS_RainyCampView"
PLAYABLE_OWNER_ATTR = "GameCraftPlayableSessionId"
PLAYABLE_OP_ATTR = "GameCraftPlayableOpId"
PLAYABLE_REV_ATTR = "GameCraftPlayableRevision"
_LIGHTING_KEYS = ("clockTime", "fogStart", "fogEnd", "fogColor")
_LIGHTING_EPS = 1e-3
_FOG_COLOR_EPS = 1


IMMEDIATE_PLAYTEST_KEYS = frozenset({
    "walkSpeed",
    "jumpPower",
    "cameraFov",
    "fogEnd",
    "beaconRange",
    "lostHintDelaySec",
    "campfireBrightness",
})

DEFERRED_STRUCTURAL_KEYS = frozenset({
    "guidanceStyle",
    "spawnPos",
    "campfirePos",
    "mapSeed",
})

FEEL_VARIANTS: dict[str, dict[str, Any]] = {
    "grounded": {
        "key": "grounded",
        "title": "写实沉稳",
        "tagline": "步幅克制、雾气更近，突出雨夜探索的压迫感",
        "params": {"walkSpeed": 14.0, "jumpPower": 45.0, "cameraFov": 68.0},
    },
    "responsive": {
        "key": "responsive",
        "title": "轻快跟手",
        "tagline": "移动流畅、跳跃利落，适合大众试玩与快速上手",
        "params": {"walkSpeed": 18.0, "jumpPower": 54.0, "cameraFov": 72.0},
    },
    "explorer": {
        "key": "explorer",
        "title": "开阔巡游",
        "tagline": "视野更广、奔跑更快，适合大尺度营地与寻路",
        "params": {"walkSpeed": 21.0, "jumpPower": 58.0, "cameraFov": 76.0},
    },
}

DEFAULT_RAINY_CAMP_PARAMS: dict[str, Any] = {
    "guidanceStyle": "audio_beacon",
    "movementFeel": "responsive",
    "walkSpeed": 18.0,
    "jumpPower": 54.0,
    "cameraFov": 72.0,
    "fogEnd": 78.0,
    "beaconRange": 110.0,
    "lostHintDelaySec": 15.0,
    "campfireBrightness": 3.2,
    "spawnPos": [0.0, 1.0, 70.0],
    "campfirePos": [0.0, 1.0, -20.0],
    "mapSeed": 2026,
}


def build_playable_scoping_questions(idea: str = "") -> list[dict[str, Any]]:
    """Return ONLY the 3 highest-impact design choices before generating a playable prototype."""
    return [
        {
            "key": "guidanceStyle",
            "title": "找路引导方式",
            "default": "audio_beacon",
            "options": [
                {"value": "audio_beacon", "label": "声音信标 + 迷路微弱火光提示（推荐）"},
                {"value": "lantern_trail", "label": "声音信标 + 稀疏雾灯路标"},
                {"value": "pure_sound", "label": "纯听声辨位（高沉浸硬核）"},
            ],
        },
        {
            "key": "movementFeel",
            "title": "角色移动与镜头手感",
            "default": "responsive",
            "options": [
                {"value": k, "label": f"{v['title']}（{v['tagline']}）"}
                for k, v in FEEL_VARIANTS.items()
            ],
        },
        {
            "key": "lostHintDelaySec",
            "title": "迷路多久后给方向提示",
            "default": 15,
            "options": [
                {"value": 12, "label": "12 秒（新手友好）"},
                {"value": 15, "label": "15 秒（平衡推荐）"},
                {"value": 25, "label": "25 秒（鼓励自主摸索）"},
            ],
        },
    ]


def build_hot_tune_playable_luau(patch: dict[str, Any], session_id: str = "", expected=None) -> str:
    return f"""
local HttpService = game:GetService("HttpService")
local Lighting = game:GetService("Lighting")
local root = workspace:FindFirstChild("__GAS_PLAYABLE_RAINY_CAMP__")
if not root then
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = false, error = "Playable root not found"}}) .. "@@END_GAS_JSON@@"
end
local sid = {json.dumps(session_id)}
if sid ~= "" and root:GetAttribute("SessionId") ~= sid then
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok=false,error="session_changed"}}) .. "@@END_GAS_JSON@@"
end
local expected = HttpService:JSONDecode({json.dumps(json.dumps(expected or {}))})
for k,v in pairs(expected) do
    if root:GetAttribute(k) ~= v then
        return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok=false,error="manual_edit",field=k}}) .. "@@END_GAS_JSON@@"
    end
end
local patch = HttpService:JSONDecode({json.dumps(json.dumps(patch))})
for k, v in pairs(patch) do
    root:SetAttribute(k, v)
end
if patch.fogEnd ~= nil then Lighting.FogEnd = tonumber(patch.fogEnd) or Lighting.FogEnd end
if patch.cameraFov ~= nil and workspace.CurrentCamera then workspace.CurrentCamera.FieldOfView = tonumber(patch.cameraFov) or 70 end
local cf = root:FindFirstChild("CampfireGoal")
local pit = cf and cf:FindFirstChild("FirePit")
if pit then
    local snd = pit:FindFirstChild("AudioBeacon")
    if snd and patch.beaconRange ~= nil then
        snd.RollOffMaxDistance = tonumber(patch.beaconRange) or snd.RollOffMaxDistance
        snd:SetAttribute("GameCraftOrigRollOffMaxDistance", snd.RollOffMaxDistance)
    end
    local lt = pit:FindFirstChild("CampfireLight")
    if lt and patch.campfireBrightness ~= nil then
        lt.Brightness = tonumber(patch.campfireBrightness) or lt.Brightness
        lt:SetAttribute("GameCraftOrigBrightness", lt.Brightness)
    end
end
return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, applied = patch}}) .. "@@END_GAS_JSON@@"
"""


def build_read_playable_attrs_luau() -> str:
    return r"""
local HttpService = game:GetService("HttpService")
local root = workspace:FindFirstChild("__GAS_PLAYABLE_RAINY_CAMP__")
if not root then
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = false, error = "Playable root not found"}) .. "@@END_GAS_JSON@@"
end
local attrs = {}
for _, k in ipairs({"walkSpeed", "jumpPower", "cameraFov", "fogEnd", "beaconRange", "lostHintDelaySec", "campfireBrightness", "guidanceStyle"}) do
    attrs[k] = root:GetAttribute(k)
end
return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = true, attrs = attrs}) .. "@@END_GAS_JSON@@"
"""


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def render_playable_config_luau(params: dict[str, Any], committed_keys: list[str]) -> str:
    """Render deterministic PlayableConfig.luau containing ONLY committed parameters."""
    lines = ["-- Auto-generated by GameCraft Playtest Tuning (Selective Commit)", "local PlayableConfig = {"]
    for k in sorted(committed_keys):
        if k not in params:
            continue
        v = params[k]
        if isinstance(v, bool):
            val = "true" if v else "false"
        elif isinstance(v, (int, float)):
            val = str(round(float(v), 3))
        elif isinstance(v, list) and len(v) == 3:
            val = f"Vector3.new({float(v[0])}, {float(v[1])}, {float(v[2])})"
        else:
            val = json.dumps(str(v), ensure_ascii=False)
        lines.append(f"    {k} = {val},")
    lines.extend(["}", "return PlayableConfig"])
    return "\n".join(lines) + "\n"


_CAMP_CORE = """
local players = game:GetService("Players")
local root = workspace:WaitForChild("__GAS_PLAYABLE_RAINY_CAMP__")
local spawnPoint = root:WaitForChild("WayfindingSpawn")
local goal = root:WaitForChild("CampfireGoal")
local pit = goal:WaitForChild("FirePit")
local prompt = pit:WaitForChild("LightCampfirePrompt")
local beacon = pit:WaitForChild("AudioBeacon")
local round = 0
local lit = false

local function message(player, text)
    local gui = player:FindFirstChildOfClass("PlayerGui")
    if not gui then return end
    local panel = gui:FindFirstChild("RainyWayfinding")
    if not panel then
        panel = Instance.new("ScreenGui")
        panel.Name = "RainyWayfinding"
        panel.ResetOnSpawn = false
        local label = Instance.new("TextLabel")
        label.Name = "Hint"
        label.Size = UDim2.fromScale(0.84,0.075)
        label.Position = UDim2.fromScale(0.08,0.06)
        label.BackgroundColor3 = Color3.fromRGB(15,25,47)
        label.BackgroundTransparency = 0.25
        label.TextColor3 = Color3.fromRGB(255,228,174)
        label.TextScaled = true
        label.Parent = panel
        panel.Parent = gui
    end
    panel.Hint.Text = text
end

local function begin(player, character)
    local humanoid = character:WaitForChild("Humanoid", 10)
    if not humanoid or not character:WaitForChild("HumanoidRootPart",10) then return end
    character:PivotTo(spawnPoint.CFrame + Vector3.new(0,4,0))
    humanoid.WalkSpeed = root:GetAttribute("walkSpeed")
    humanoid.UseJumpPower = true
    humanoid.JumpPower = root:GetAttribute("jumpPower")
    message(player, "雨夜迷途 · 听着信号声靠近营地，点燃火堆")
end

local function startRound()
    round += 1
    local token = round
    lit = false
    goal:SetAttribute("Lit", false)
    pit.CampfireLight.Enabled = false
    pit.CampfireFlame.Enabled = false
    prompt.ActionText = "点燃火堆"
    beacon:Play()
    for _,player in ipairs(players:GetPlayers()) do
        if player.Character then task.spawn(begin,player,player.Character) end
    end
    task.delay(root:GetAttribute("lostHintDelaySec"),function()
        if token ~= round or lit then return end
        if root:GetAttribute("guidanceStyle") ~= "pure_sound" then
            pit.CampfireLight.Brightness = 0.65
            pit.CampfireLight.Enabled = true
        end
        for _,player in ipairs(players:GetPlayers()) do
            local character = player.Character
            if character then
                local delta = pit.Position - character:GetPivot().Position
                local bearing = math.abs(delta.X) > math.abs(delta.Z) and (delta.X > 0 and "东" or "西") or (delta.Z > 0 and "南" or "北")
                message(player, "迷路提示 · 营地在" .. bearing .. "侧，约 " .. math.floor(delta.Magnitude) .. " 格。声音越响越近。")
            end
        end
    end)
end

prompt.Triggered:Connect(function(player)
    local character = player.Character
    if not character or (character:GetPivot().Position - pit.Position).Magnitude > prompt.MaxActivationDistance + 2 then return end
    if lit then startRound() return end
    lit = true
    goal:SetAttribute("Lit", true)
    pit.CampfireLight.Brightness = root:GetAttribute("campfireBrightness")
    pit.CampfireLight.Enabled = true
    pit.CampfireFlame.Enabled = true
    beacon:Stop()
    prompt.ActionText = "再玩一局"
    for _,p in ipairs(players:GetPlayers()) do message(p, "火堆已点燃 · 你找到了营地！再次互动可重试。") end
end)
local function connect(player)
    player.CharacterAdded:Connect(function(character) begin(player,character) end)
end
players.PlayerAdded:Connect(connect)
for _,player in ipairs(players:GetPlayers()) do connect(player) end
startRound()
"""

_CAMP_VIEW = """
local root = workspace:WaitForChild("__GAS_PLAYABLE_RAINY_CAMP__")
local function update()
    local cam = workspace.CurrentCamera
    if cam then cam.FieldOfView = root:GetAttribute("cameraFov") end
end
workspace:GetPropertyChangedSignal("CurrentCamera"):Connect(update)
root:GetAttributeChangedSignal("cameraFov"):Connect(update)
update()
"""


def _normalize_lighting(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    def _pick(camel: str, pascal: str) -> Any:
        return raw[camel] if camel in raw else raw.get(pascal)
    ct = _pick("clockTime", "ClockTime")
    fs = _pick("fogStart", "FogStart")
    fe = _pick("fogEnd", "FogEnd")
    fc = _pick("fogColor", "FogColor")
    try:
        ct_f = float(ct)
        fs_f = float(fs)
        fe_f = float(fe)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(ct_f) and math.isfinite(fs_f) and math.isfinite(fe_f)):
        return None
    if not isinstance(fc, (list, tuple)) or len(fc) != 3:
        return None
    try:
        fc_list = [int(round(float(c))) for c in fc]
    except (TypeError, ValueError):
        return None
    if any(c < 0 or c > 255 for c in fc_list):
        return None
    return {
        "clockTime": ct_f,
        "fogStart": fs_f,
        "fogEnd": fe_f,
        "fogColor": fc_list,
    }


def _planned_lighting_from_params(params: dict[str, Any]) -> dict[str, Any]:
    return {
        "clockTime": 0.5,
        "fogStart": 12.0,
        "fogEnd": float(params.get("fogEnd", DEFAULT_RAINY_CAMP_PARAMS["fogEnd"])),
        "fogColor": [16, 22, 34],
    }


def _validate_playtest_baseline(bl: Any) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(bl, dict):
        return None, "baseline_not_dict"
    if bl.get("ok") is not True:
        return None, str(bl.get("error") or "baseline_not_ok")
    if not isinstance(bl.get("wsChildren"), list):
        return None, "baseline_missing_wsChildren"
    for flag in ("hasPlayableRoot", "hasServerScript", "hasViewScript"):
        if not isinstance(bl.get(flag), bool):
            return None, f"baseline_missing_{flag}"
    lighting = _normalize_lighting(bl.get("lighting"))
    if lighting is None:
        return None, "baseline_invalid_lighting"
    normalized = dict(bl)
    normalized["lighting"] = lighting
    normalized["wsChildren"] = [str(x) for x in bl["wsChildren"]]
    normalized["rootOwner"] = str(bl.get("rootOwner") or "")
    normalized["serverScriptOwner"] = str(bl.get("serverScriptOwner") or "")
    normalized["viewScriptOwner"] = str(bl.get("viewScriptOwner") or "")
    return normalized, ""


def _validate_recover_response(res: Any) -> tuple[dict[str, Any] | None, str, str]:
    """Validate recover Luau readback strictly.

    Returns (normalized_dict_or_none, status_if_invalid, error_message).
    """
    if not isinstance(res, dict):
        return None, "execution_unknown", "recover_response_not_dict"
    err = str(res.get("error") or "").strip()
    if err and res.get("ok") is not True:
        low = err.lower()
        st = "execution_unknown" if any(t in low for t in ("timeout", "timed out", "disconnect", "unknown", "lost")) else "failed"
        return None, st, err
    if not isinstance(res.get("ok"), bool):
        return None, "execution_unknown", "recover_missing_ok_flag"
    has_still = isinstance(res.get("stillHasRoot"), bool)
    has_removed = isinstance(res.get("rootRemoved"), bool)
    if not has_still and not has_removed:
        return None, "execution_unknown", "recover_missing_root_readback"
    if not isinstance(res.get("cleaned"), list):
        return None, "execution_unknown", "recover_missing_cleaned"
    if not isinstance(res.get("skipped"), list):
        return None, "execution_unknown", "recover_missing_skipped"
    if not isinstance(res.get("lightingAudit"), dict):
        return None, "execution_unknown", "recover_missing_lightingAudit"
    if not isinstance(res.get("preservedConflicts"), list):
        return None, "execution_unknown", "recover_missing_preservedConflicts"
    still_has_root = bool(res["stillHasRoot"]) if has_still else (not bool(res["rootRemoved"]))
    return {
        "ok": res["ok"],
        "stillHasRoot": still_has_root,
        "rootRemoved": bool(res["rootRemoved"]) if has_removed else False,
        "cleaned": [str(x) for x in res["cleaned"]],
        "skipped": [str(x) for x in res["skipped"]],
        "lightingAudit": dict(res["lightingAudit"]),
        "preservedConflicts": list(res["preservedConflicts"]),
        "scriptAudit": dict(res.get("scriptAudit") or {}) if isinstance(res.get("scriptAudit"), dict) else {},
    }, "", ""


def _lighting_entry_restored(audit: dict[str, Any]) -> bool:
    for meta in audit.values():
        if isinstance(meta, dict) and meta.get("action") == "restored":
            return True
    return False


def build_capture_playtest_baseline_luau() -> str:
    """Capture non-destructive pre-playtest Studio state before deploying a playable fixture."""
    return r"""
local HttpService = game:GetService("HttpService")
local Lighting = game:GetService("Lighting")
local sss = game:GetService("ServerScriptService")
local starter = game:GetService("StarterPlayer").StarterPlayerScripts
local wsChildren = {}
for _, c in ipairs(workspace:GetChildren()) do table.insert(wsChildren, c.Name) end
table.sort(wsChildren)
local root = workspace:FindFirstChild("__GAS_PLAYABLE_RAINY_CAMP__")
local scr = sss:FindFirstChild("__GAS_RainyCampCore")
local vw = starter:FindFirstChild("__GAS_RainyCampView")
local function ownerOf(inst)
    if not inst then return "" end
    local v = inst:GetAttribute("GameCraftPlayableSessionId")
    if v == nil or tostring(v) == "" then v = inst:GetAttribute("SessionId") end
    return v ~= nil and tostring(v) or ""
end
return "@@GAS_JSON@@" .. HttpService:JSONEncode({
    ok = true,
    wsChildren = wsChildren,
    hasPlayableRoot = root ~= nil,
    hasServerScript = scr ~= nil,
    hasViewScript = vw ~= nil,
    rootOwner = ownerOf(root),
    serverScriptOwner = ownerOf(scr),
    viewScriptOwner = ownerOf(vw),
    lighting = {
        clockTime = Lighting.ClockTime,
        fogStart = Lighting.FogStart,
        fogEnd = Lighting.FogEnd,
        fogColor = {math.floor(Lighting.FogColor.R*255+0.5), math.floor(Lighting.FogColor.G*255+0.5), math.floor(Lighting.FogColor.B*255+0.5)},
    },
}) .. "@@END_GAS_JSON@@"
"""


def build_recover_playtest_luau(
    session_id: str,
    baseline: dict[str, Any] | None = None,
    *,
    planned_lighting: dict[str, Any] | None = None,
    post_deploy_lighting: dict[str, Any] | None = None,
    expected_server_source: str | None = None,
    expected_view_source: str | None = None,
) -> str:
    """Safely remove ONLY this session's verified playable fixtures and 3-way restore Lighting."""
    bl_dict = dict(baseline or {})
    bl_norm_lt = _normalize_lighting(bl_dict.get("lighting"))
    if bl_norm_lt is not None:
        bl_dict["lighting"] = bl_norm_lt
    after_lt = _normalize_lighting(post_deploy_lighting) or _normalize_lighting(planned_lighting)
    bl_json = json.dumps(bl_dict, separators=(",", ":"))
    after_json = json.dumps(after_lt, separators=(",", ":")) if after_lt is not None else "null"
    exp_srv = _CAMP_CORE if expected_server_source is None else expected_server_source
    exp_vw = _CAMP_VIEW if expected_view_source is None else expected_view_source
    return (
        'local HttpService = game:GetService("HttpService")\n'
        'local Lighting = game:GetService("Lighting")\n'
        'local sss = game:GetService("ServerScriptService")\n'
        'local starter = game:GetService("StarterPlayer").StarterPlayerScripts\n'
        f'local sid = {json.dumps(str(session_id or ""))}\n'
        f'local bl = HttpService:JSONDecode({json.dumps(bl_json)})\n'
        f'local afterLt = HttpService:JSONDecode({json.dumps(after_json)})\n'
        f'local expServerSrc = {json.dumps(exp_srv, ensure_ascii=False)}\n'
        f'local expViewSrc = {json.dumps(exp_vw, ensure_ascii=False)}\n'
        'local cleaned = {}\n'
        'local skipped = {}\n'
        'local preservedConflicts = {}\n'
        'local lightingAudit = {}\n'
        'local scriptAudit = {}\n'
        'if sid == "" then\n'
        '  local stillHasRoot = workspace:FindFirstChild("__GAS_PLAYABLE_RAINY_CAMP__") ~= nil\n'
        '  return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = false, error = "empty_session_id", rootRemoved = false, stillHasRoot = stillHasRoot, cleaned = cleaned, skipped = {"empty_session_id"}, preservedConflicts = preservedConflicts, lightingAudit = lightingAudit, scriptAudit = scriptAudit}) .. "@@END_GAS_JSON@@"\n'
        'end\n'
        'local rootRemoved = false\n'
        'local foreignRoot = false\n'
        'local root = workspace:FindFirstChild("__GAS_PLAYABLE_RAINY_CAMP__")\n'
        'if root then\n'
        '  local ownerSid = tostring(root:GetAttribute("GameCraftPlayableSessionId") or "")\n'
        '  local legacySid = tostring(root:GetAttribute("SessionId") or "")\n'
        '  local matched = (ownerSid == sid) or (ownerSid == "" and legacySid == sid)\n'
        '  if matched then\n'
        '    local expectedPaths = {\n'
        '      ["PlayableGround"] = "Part",\n'
        '      ["WayfindingSpawn"] = "SpawnLocation",\n'
        '      ["CampfireGoal"] = "Model",\n'
        '      ["CampfireGoal/FirePit"] = "Part",\n'
        '      ["CampfireGoal/FirePit/AudioBeacon"] = "Sound",\n'
        '      ["CampfireGoal/FirePit/CampfireLight"] = "PointLight",\n'
        '      ["CampfireGoal/FirePit/CampfireFlame"] = "Fire",\n'
        '      ["CampfireGoal/FirePit/LightCampfirePrompt"] = "ProximityPrompt",\n'
        '    }\n'
        '    local function relPath(inst)\n'
        '      local parts = {}\n'
        '      local cur = inst\n'
        '      while cur and cur ~= root do\n'
        '        table.insert(parts, 1, cur.Name)\n'
        '        cur = cur.Parent\n'
        '      end\n'
        '      return table.concat(parts, "/")\n'
        '    end\n'
        '    local function vecNear(a, b)\n'
        '      return typeof(a) == "Vector3" and typeof(b) == "Vector3" and (a - b).Magnitude <= 0.01\n'
        '    end\n'
        '    local function angNear(a, b)\n'
        '      local d = math.abs(((a - b + 180) % 360) - 180)\n'
        '      return d <= 0.1\n'
        '    end\n'
        '    local function rotNear(a, b)\n'
        '      return typeof(a) == "Vector3" and typeof(b) == "Vector3"\n'
        '        and angNear(a.X, b.X) and angNear(a.Y, b.Y) and angNear(a.Z, b.Z)\n'
        '    end\n'
        '    local function color3Near(a, b)\n'
        '      return typeof(a) == "Color3" and typeof(b) == "Color3"\n'
        '        and math.abs(a.R - b.R) <= 0.01\n'
        '        and math.abs(a.G - b.G) <= 0.01\n'
        '        and math.abs(a.B - b.B) <= 0.01\n'
        '    end\n'
        '    local function scalarNear(a, b)\n'
        '      return type(a) == "number" and type(b) == "number" and math.abs(a - b) <= 0.01\n'
        '    end\n'
        '    local descConflicts = {}\n'
        '    local seenPaths = {}\n'
        '    if type(root.GetDescendants) == "function" then\n'
        '      for _, desc in ipairs(root:GetDescendants()) do\n'
        '        local rp = relPath(desc)\n'
        '        local seenCount = (seenPaths[rp] or 0) + 1\n'
        '        seenPaths[rp] = seenCount\n'
        '        local expCls = expectedPaths[rp]\n'
        '        local dManaged = desc:GetAttribute("GameCraftPlayableManaged")\n'
        '        local dOwner = tostring(desc:GetAttribute("GameCraftPlayableSessionId") or "")\n'
        '        local dNodeId = tostring(desc:GetAttribute("GameCraftPlayableNodeId") or "")\n'
        '        local dManual = (desc:GetAttribute("GameCraftUserModified") == true) or (desc:GetAttribute("GameCraftManualEdit") == true)\n'
        '        local modifiedFields = {}\n'
        '        if dManual then\n'
        '          table.insert(modifiedFields, "manual_flag")\n'
        '        end\n'
        '        if desc:IsA("BasePart") then\n'
        '          local oPos = desc:GetAttribute("GameCraftOrigPos")\n'
        '          local oRot = desc:GetAttribute("GameCraftOrigRot")\n'
        '          local oSize = desc:GetAttribute("GameCraftOrigSize")\n'
        '          local oColor = desc:GetAttribute("GameCraftOrigColor")\n'
        '          local oMat = desc:GetAttribute("GameCraftOrigMaterial")\n'
        '          local oTrans = desc:GetAttribute("GameCraftOrigTransparency")\n'
        '          local oAnch = desc:GetAttribute("GameCraftOrigAnchored")\n'
        '          local oColl = desc:GetAttribute("GameCraftOrigCanCollide")\n'
        '          if oPos ~= nil and not vecNear(desc.Position, oPos) then table.insert(modifiedFields, "Position") end\n'
        '          if oRot ~= nil and not rotNear(desc.Orientation, oRot) then table.insert(modifiedFields, "Orientation") end\n'
        '          if oSize ~= nil and not vecNear(desc.Size, oSize) then table.insert(modifiedFields, "Size") end\n'
        '          if oColor ~= nil and not color3Near(desc.Color, oColor) then table.insert(modifiedFields, "Color") end\n'
        '          if oMat ~= nil and tostring(desc.Material.Name) ~= tostring(oMat) then table.insert(modifiedFields, "Material") end\n'
        '          if oTrans ~= nil and not scalarNear(desc.Transparency, oTrans) then table.insert(modifiedFields, "Transparency") end\n'
        '          if oAnch ~= nil and desc.Anchored ~= oAnch then table.insert(modifiedFields, "Anchored") end\n'
        '          if oColl ~= nil and desc.CanCollide ~= oColl then table.insert(modifiedFields, "CanCollide") end\n'
        '        elseif desc:IsA("PointLight") then\n'
        '          local oColor = desc:GetAttribute("GameCraftOrigColor")\n'
        '          local oBri = desc:GetAttribute("GameCraftOrigBrightness")\n'
        '          local oRange = desc:GetAttribute("GameCraftOrigRange")\n'
        '          if oColor ~= nil and not color3Near(desc.Color, oColor) then table.insert(modifiedFields, "Color") end\n'
        '          if oBri ~= nil and not scalarNear(desc.Brightness, oBri) then table.insert(modifiedFields, "Brightness") end\n'
        '          if oRange ~= nil and not scalarNear(desc.Range, oRange) then table.insert(modifiedFields, "Range") end\n'
        '        elseif desc:IsA("Sound") then\n'
        '          local oSid = desc:GetAttribute("GameCraftOrigSoundId")\n'
        '          local oVol = desc:GetAttribute("GameCraftOrigVolume")\n'
        '          local oRoll = desc:GetAttribute("GameCraftOrigRollOffMaxDistance")\n'
        '          if oSid ~= nil and tostring(desc.SoundId) ~= tostring(oSid) then table.insert(modifiedFields, "SoundId") end\n'
        '          if oVol ~= nil and not scalarNear(desc.Volume, oVol) then table.insert(modifiedFields, "Volume") end\n'
        '          if oRoll ~= nil and not scalarNear(desc.RollOffMaxDistance, oRoll) then table.insert(modifiedFields, "RollOffMaxDistance") end\n'
        '        elseif desc:IsA("ProximityPrompt") then\n'
        '          local oAct = desc:GetAttribute("GameCraftOrigActionText")\n'
        '          local oHold = desc:GetAttribute("GameCraftOrigHoldDuration")\n'
        '          local oDist = desc:GetAttribute("GameCraftOrigMaxActivationDistance")\n'
        '          if oAct ~= nil and tostring(desc.ActionText) ~= tostring(oAct) then table.insert(modifiedFields, "ActionText") end\n'
        '          if oHold ~= nil and not scalarNear(desc.HoldDuration, oHold) then table.insert(modifiedFields, "HoldDuration") end\n'
        '          if oDist ~= nil and not scalarNear(desc.MaxActivationDistance, oDist) then table.insert(modifiedFields, "MaxActivationDistance") end\n'
        '        end\n'
        '        if expCls == nil then\n'
        '          local rec = {target = "Workspace.__GAS_PLAYABLE_RAINY_CAMP__/" .. rp, reason = "user_added_descendant", className = desc.ClassName}\n'
        '          table.insert(descConflicts, rec)\n'
        '          table.insert(preservedConflicts, rec)\n'
        '        elseif seenCount > 1 then\n'
        '          local rec = {target = "Workspace.__GAS_PLAYABLE_RAINY_CAMP__/" .. rp, reason = "duplicate_managed_descendant", className = desc.ClassName, count = seenCount}\n'
        '          table.insert(descConflicts, rec)\n'
        '          table.insert(preservedConflicts, rec)\n'
        '        elseif desc.ClassName ~= expCls then\n'
        '          local rec = {target = "Workspace.__GAS_PLAYABLE_RAINY_CAMP__/" .. rp, reason = "descendant_class_changed", expectedClass = expCls, className = desc.ClassName}\n'
        '          table.insert(descConflicts, rec)\n'
        '          table.insert(preservedConflicts, rec)\n'
        '        elseif dManaged ~= true or dOwner == "" then\n'
        '          local rec = {target = "Workspace.__GAS_PLAYABLE_RAINY_CAMP__/" .. rp, reason = "unproven_descendant_owner", managed = (dManaged == true), owner = dOwner}\n'
        '          table.insert(descConflicts, rec)\n'
        '          table.insert(preservedConflicts, rec)\n'
        '        elseif dOwner ~= sid then\n'
        '          local rec = {target = "Workspace.__GAS_PLAYABLE_RAINY_CAMP__/" .. rp, reason = "descendant_ownership_mismatch", owner = dOwner}\n'
        '          table.insert(descConflicts, rec)\n'
        '          table.insert(preservedConflicts, rec)\n'
        '        elseif dNodeId ~= "" and dNodeId ~= rp then\n'
        '          local rec = {target = "Workspace.__GAS_PLAYABLE_RAINY_CAMP__/" .. rp, reason = "descendant_node_id_mismatch", expectedNodeId = dNodeId, actualPath = rp}\n'
        '          table.insert(descConflicts, rec)\n'
        '          table.insert(preservedConflicts, rec)\n'
        '        elseif #modifiedFields > 0 then\n'
        '          local rec = {target = "Workspace.__GAS_PLAYABLE_RAINY_CAMP__/" .. rp, reason = "descendant_modified", fields = modifiedFields}\n'
        '          table.insert(descConflicts, rec)\n'
        '          table.insert(preservedConflicts, rec)\n'
        '        end\n'
        '      end\n'
        '    end\n'
        '    if #descConflicts > 0 then\n'
        '      table.insert(skipped, "Workspace.__GAS_PLAYABLE_RAINY_CAMP__:descendant_conflict")\n'
        '    else\n'
        '      root:Destroy()\n'
        '      rootRemoved = true\n'
        '      table.insert(cleaned, "Workspace.__GAS_PLAYABLE_RAINY_CAMP__")\n'
        '    end\n'
        '  else\n'
        '    foreignRoot = true\n'
        '    local owner = (ownerSid ~= "" and ownerSid or legacySid)\n'
        '    table.insert(skipped, "Workspace.__GAS_PLAYABLE_RAINY_CAMP__:session_mismatch")\n'
        '    table.insert(preservedConflicts, {target = "Workspace.__GAS_PLAYABLE_RAINY_CAMP__", reason = (owner == "" and "unproven_owner" or "ownership_mismatch"), owner = owner})\n'
        '  end\n'
        'end\n'
        'local function checkScript(parent, name, preexisted, expectedSrc, label)\n'
        '  local inst = parent:FindFirstChild(name)\n'
        '  if not inst then scriptAudit[label] = {action = "absent"}; return end\n'
        '  if preexisted then scriptAudit[label] = {action = "preserved_preexisting"}; return end\n'
        '  if foreignRoot then\n'
        '    scriptAudit[label] = {action = "skipped_foreign_session"}\n'
        '    return\n'
        '  end\n'
        '  local owner = tostring(inst:GetAttribute("GameCraftPlayableSessionId") or "")\n'
        '  if owner == "" or owner ~= sid then\n'
        '    local reason = (owner == "" and "unproven_owner" or "ownership_mismatch")\n'
        '    scriptAudit[label] = {action = "preserved_conflict", reason = reason, owner = owner}\n'
        '    table.insert(preservedConflicts, {target = label, reason = reason, owner = owner})\n'
        '    return\n'
        '  end\n'
        '  if expectedSrc ~= "" and inst.Source ~= expectedSrc then\n'
        '    scriptAudit[label] = {action = "preserved_manual_edit", reason = "script_modified"}\n'
        '    table.insert(preservedConflicts, {target = label, reason = "script_modified"})\n'
        '    return\n'
        '  end\n'
        '  inst:Destroy()\n'
        '  table.insert(cleaned, label)\n'
        '  scriptAudit[label] = {action = "removed"}\n'
        'end\n'
        'checkScript(sss, "__GAS_RainyCampCore", bl.hasServerScript == true, expServerSrc, "ServerScriptService.__GAS_RainyCampCore")\n'
        'checkScript(starter, "__GAS_RainyCampView", bl.hasViewScript == true, expViewSrc, "StarterPlayerScripts.__GAS_RainyCampView")\n'
        'local function numNear(a, b)\n'
        '  return type(a) == "number" and type(b) == "number" and math.abs(a - b) <= 0.001\n'
        'end\n'
        'local function colorNear(a, b)\n'
        '  return type(a) == "table" and type(b) == "table" and #a == 3 and #b == 3\n'
        '    and math.abs(tonumber(a[1]) - tonumber(b[1])) <= 1\n'
        '    and math.abs(tonumber(a[2]) - tonumber(b[2])) <= 1\n'
        '    and math.abs(tonumber(a[3]) - tonumber(b[3])) <= 1\n'
        'end\n'
        'if type(bl.lighting) == "table" then\n'
        '  local beforeLt = bl.lighting\n'
        '  local curColor = {math.floor(Lighting.FogColor.R*255+0.5), math.floor(Lighting.FogColor.G*255+0.5), math.floor(Lighting.FogColor.B*255+0.5)}\n'
        '  local function mergeNum(field, propName, curVal, setter)\n'
        '    local bVal = tonumber(beforeLt[field])\n'
        '    local aVal = (type(afterLt) == "table" and tonumber(afterLt[field]) or nil)\n'
        '    if bVal == nil then lightingAudit[field] = {action = "skipped_no_before", current = curVal}; return end\n'
        '    if foreignRoot then lightingAudit[field] = {action = "skipped_foreign_session", before = bVal, after = aVal, current = curVal}; return end\n'
        '    if numNear(curVal, bVal) then lightingAudit[field] = {action = "already_restored", before = bVal, after = aVal, current = curVal}; return end\n'
        '    if aVal ~= nil and numNear(curVal, aVal) then\n'
        '      setter(bVal)\n'
        '      lightingAudit[field] = {action = "restored", before = bVal, after = aVal, current = curVal}\n'
        '      return\n'
        '    end\n'
        '    local reason = (aVal == nil and "missing_after_snapshot" or "manual_edit")\n'
        '    lightingAudit[field] = {action = "preserved_manual_edit", before = bVal, after = aVal, current = curVal, reason = reason}\n'
        '    table.insert(preservedConflicts, {target = "Lighting." .. propName, field = field, before = bVal, after = aVal, current = curVal, reason = reason})\n'
        '  end\n'
        '  mergeNum("clockTime", "ClockTime", Lighting.ClockTime, function(v) Lighting.ClockTime = v end)\n'
        '  mergeNum("fogStart", "FogStart", Lighting.FogStart, function(v) Lighting.FogStart = v end)\n'
        '  mergeNum("fogEnd", "FogEnd", Lighting.FogEnd, function(v) Lighting.FogEnd = v end)\n'
        '  local bCol = beforeLt.fogColor\n'
        '  local aCol = (type(afterLt) == "table" and afterLt.fogColor or nil)\n'
        '  if type(bCol) ~= "table" or #bCol ~= 3 then\n'
        '    lightingAudit.fogColor = {action = "skipped_no_before", current = curColor}\n'
        '  elseif foreignRoot then\n'
        '    lightingAudit.fogColor = {action = "skipped_foreign_session", before = bCol, after = aCol, current = curColor}\n'
        '  elseif colorNear(curColor, bCol) then\n'
        '    lightingAudit.fogColor = {action = "already_restored", before = bCol, after = aCol, current = curColor}\n'
        '  elseif aCol ~= nil and colorNear(curColor, aCol) then\n'
        '    Lighting.FogColor = Color3.fromRGB(tonumber(bCol[1]) or 128, tonumber(bCol[2]) or 128, tonumber(bCol[3]) or 128)\n'
        '    lightingAudit.fogColor = {action = "restored", before = bCol, after = aCol, current = curColor}\n'
        '  else\n'
        '    local reason = (aCol == nil and "missing_after_snapshot" or "manual_edit")\n'
        '    lightingAudit.fogColor = {action = "preserved_manual_edit", before = bCol, after = aCol, current = curColor, reason = reason}\n'
        '    table.insert(preservedConflicts, {target = "Lighting.FogColor", field = "fogColor", before = bCol, after = aCol, current = curColor, reason = reason})\n'
        '  end\n'
        'end\n'
        'local stillHasRoot = workspace:FindFirstChild("__GAS_PLAYABLE_RAINY_CAMP__") ~= nil\n'
        'return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = (#skipped == 0), rootRemoved = rootRemoved, stillHasRoot = stillHasRoot, cleaned = cleaned, skipped = skipped, preservedConflicts = preservedConflicts, lightingAudit = lightingAudit, scriptAudit = scriptAudit}) .. "@@END_GAS_JSON@@"\n'
    )


def build_rainy_night_wayfinding_luau(
    params: dict[str, Any],
    session_id: str = "",
    *,
    op_id: str = "",
    revision: int = 1,
) -> str:
    """Idempotently build a playable Rainy Night Wayfinding prototype in Roblox Studio."""
    cfg = dict(DEFAULT_RAINY_CAMP_PARAMS)
    cfg.update(params or {})
    sp, cp = cfg["spawnPos"], cfg["campfirePos"]
    return f"""
local HttpService = game:GetService("HttpService")
local Lighting = game:GetService("Lighting")
local ws = workspace
local rootName = "__GAS_PLAYABLE_RAINY_CAMP__"
local old = ws:FindFirstChild(rootName)
local sss = game:GetService("ServerScriptService")
local starter = game:GetService("StarterPlayer").StarterPlayerScripts
local scrName, viewName = "__GAS_RainyCampCore", "__GAS_RainyCampView"
local sid = {json.dumps(session_id)}
local opId = {json.dumps(str(op_id or ""))}
local rev = {int(revision)}
local oldScr, oldView = sss:FindFirstChild(scrName), starter:FindFirstChild(viewName)
local serverSource = {json.dumps(_CAMP_CORE, ensure_ascii=False)}
local viewSource = {json.dumps(_CAMP_VIEW, ensure_ascii=False)}
local function owns(inst)
    if not inst or sid == "" then return false end
    local o = tostring(inst:GetAttribute("GameCraftPlayableSessionId") or "")
    local l = tostring(inst:GetAttribute("SessionId") or "")
    return (o == sid) or (o == "" and l == sid)
end
local function snapLighting()
    return {{
        clockTime = Lighting.ClockTime,
        fogStart = Lighting.FogStart,
        fogEnd = Lighting.FogEnd,
        fogColor = {{math.floor(Lighting.FogColor.R*255+0.5), math.floor(Lighting.FogColor.G*255+0.5), math.floor(Lighting.FogColor.B*255+0.5)}},
    }}
end
if old or oldScr or oldView then
    if sid == "" or not old or not owns(old) or not oldScr or not oldView
        or oldScr.Source ~= serverSource or oldView.Source ~= viewSource
        or (oldScr:GetAttribute("GameCraftPlayableSessionId") ~= nil and oldScr:GetAttribute("GameCraftPlayableSessionId") ~= sid)
        or (oldView:GetAttribute("GameCraftPlayableSessionId") ~= nil and oldView:GetAttribute("GameCraftPlayableSessionId") ~= sid)
        or not old:FindFirstChild("CampfireGoal") or not old:FindFirstChild("WayfindingSpawn") then
        return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok=false,error="existing_scene_conflict"}}) .. "@@END_GAS_JSON@@"
    end
end
local root = old or Instance.new("Folder")
root:SetAttribute("SessionId", sid)
root:SetAttribute("GameCraftPlayableSessionId", sid)
root:SetAttribute("GameCraftPlayableOpId", opId)
root:SetAttribute("GameCraftPlayableRevision", rev)
root.Name = rootName
for k, v in pairs({{walkSpeed={float(cfg['walkSpeed'])}, jumpPower={float(cfg['jumpPower'])}, cameraFov={float(cfg['cameraFov'])}, fogEnd={float(cfg['fogEnd'])}, beaconRange={float(cfg['beaconRange'])}, lostHintDelaySec={float(cfg['lostHintDelaySec'])}, campfireBrightness={float(cfg['campfireBrightness'])}, guidanceStyle={json.dumps(str(cfg['guidanceStyle']), ensure_ascii=False)}}}) do
    root:SetAttribute(k, v)
end
if old then
    local pit = old.CampfireGoal:FindFirstChild("FirePit")
    if not pit or not pit:FindFirstChild("AudioBeacon") or not pit:FindFirstChild("CampfireLight") then
        return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok=false,error="incomplete_scene"}}) .. "@@END_GAS_JSON@@"
    end
    oldScr:SetAttribute("GameCraftPlayableSessionId", sid)
    oldScr:SetAttribute("GameCraftPlayableOpId", opId)
    oldScr:SetAttribute("GameCraftPlayableRevision", rev)
    oldView:SetAttribute("GameCraftPlayableSessionId", sid)
    oldView:SetAttribute("GameCraftPlayableOpId", opId)
    oldView:SetAttribute("GameCraftPlayableRevision", rev)
    old.WayfindingSpawn.Position = Vector3.new({float(sp[0])}, {float(sp[1])}, {float(sp[2])})
    old.WayfindingSpawn:SetAttribute("GameCraftOrigPos", old.WayfindingSpawn.Position)
    pit.Position = Vector3.new({float(cp[0])}, {float(cp[1])}, {float(cp[2])})
    pit:SetAttribute("GameCraftOrigPos", pit.Position)
    pit.AudioBeacon.RollOffMaxDistance = root:GetAttribute("beaconRange")
    pit.AudioBeacon:SetAttribute("GameCraftOrigRollOffMaxDistance", pit.AudioBeacon.RollOffMaxDistance)
    pit.CampfireLight.Brightness = root:GetAttribute("campfireBrightness")
    pit.CampfireLight:SetAttribute("GameCraftOrigBrightness", pit.CampfireLight.Brightness)
    Lighting.FogEnd = root:GetAttribute("fogEnd")
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok=true,root=root:GetFullName(),updated=true,postDeployLighting=snapLighting(),ownedRootName=rootName,ownedScripts={{scrName,viewName}},opId=opId,revision=rev}}) .. "@@END_GAS_JSON@@"
end
root.Parent = ws
Lighting.ClockTime = 0.5
Lighting.FogColor = Color3.fromRGB(16, 22, 34)
Lighting.FogStart = 12
Lighting.FogEnd = {float(cfg['fogEnd'])}
local ground = Instance.new("Part")
ground.Name = "PlayableGround"
ground.Anchored = true
ground.Size = Vector3.new(180, 2, 180)
ground.Position = Vector3.new(0, -1, 20)
ground.Color = Color3.fromRGB(36, 48, 38)
ground.Material = Enum.Material.Grass
ground:SetAttribute("GameCraftPlayableSessionId", sid)
ground:SetAttribute("GameCraftPlayableManaged", true)
ground:SetAttribute("GameCraftPlayableNodeId", "PlayableGround")
ground:SetAttribute("GameCraftOrigPos", ground.Position)
ground:SetAttribute("GameCraftOrigRot", ground.Orientation)
ground:SetAttribute("GameCraftOrigSize", ground.Size)
ground:SetAttribute("GameCraftOrigColor", ground.Color)
ground:SetAttribute("GameCraftOrigMaterial", ground.Material.Name)
ground:SetAttribute("GameCraftOrigTransparency", ground.Transparency)
ground:SetAttribute("GameCraftOrigAnchored", ground.Anchored)
ground:SetAttribute("GameCraftOrigCanCollide", ground.CanCollide)
ground.Parent = root
local spawn = Instance.new("SpawnLocation")
spawn.Name = "WayfindingSpawn"
spawn.Anchored = true
spawn.Size = Vector3.new(8, 1, 8)
spawn.Position = Vector3.new({float(sp[0])}, {float(sp[1])}, {float(sp[2])})
spawn.Neutral = true
spawn:SetAttribute("GameCraftPlayableSessionId", sid)
spawn:SetAttribute("GameCraftPlayableManaged", true)
spawn:SetAttribute("GameCraftPlayableNodeId", "WayfindingSpawn")
spawn:SetAttribute("GameCraftOrigPos", spawn.Position)
spawn:SetAttribute("GameCraftOrigRot", spawn.Orientation)
spawn:SetAttribute("GameCraftOrigSize", spawn.Size)
spawn:SetAttribute("GameCraftOrigColor", spawn.Color)
spawn:SetAttribute("GameCraftOrigMaterial", spawn.Material.Name)
spawn:SetAttribute("GameCraftOrigTransparency", spawn.Transparency)
spawn:SetAttribute("GameCraftOrigAnchored", spawn.Anchored)
spawn:SetAttribute("GameCraftOrigCanCollide", spawn.CanCollide)
spawn.Parent = root
local campfire = Instance.new("Model")
campfire.Name = "CampfireGoal"
campfire:SetAttribute("GameCraftObjectId", "gc_playable_campfire")
campfire:SetAttribute("Lit", false)
campfire:SetAttribute("GameCraftPlayableSessionId", sid)
campfire:SetAttribute("GameCraftPlayableManaged", true)
campfire:SetAttribute("GameCraftPlayableNodeId", "CampfireGoal")
campfire.Parent = root
local pit = Instance.new("Part")
pit.Name = "FirePit"
pit.Anchored = true
pit.Size = Vector3.new(4.5, 1.2, 4.5)
pit.Position = Vector3.new({float(cp[0])}, {float(cp[1])}, {float(cp[2])})
pit.Color = Color3.fromRGB(72, 58, 48)
pit.Material = Enum.Material.Rock
pit:SetAttribute("GameCraftPlayableSessionId", sid)
pit:SetAttribute("GameCraftPlayableManaged", true)
pit:SetAttribute("GameCraftPlayableNodeId", "CampfireGoal/FirePit")
pit:SetAttribute("GameCraftOrigPos", pit.Position)
pit:SetAttribute("GameCraftOrigRot", pit.Orientation)
pit:SetAttribute("GameCraftOrigSize", pit.Size)
pit:SetAttribute("GameCraftOrigColor", pit.Color)
pit:SetAttribute("GameCraftOrigMaterial", pit.Material.Name)
pit:SetAttribute("GameCraftOrigTransparency", pit.Transparency)
pit:SetAttribute("GameCraftOrigAnchored", pit.Anchored)
pit:SetAttribute("GameCraftOrigCanCollide", pit.CanCollide)
pit.Parent = campfire
campfire.PrimaryPart = pit
local beacon = Instance.new("Sound")
beacon.Name = "AudioBeacon"
beacon.SoundId = "rbxasset://sounds/volume_slider.ogg"
beacon.RollOffMode = Enum.RollOffMode.Linear
beacon.RollOffMinDistance = 6
beacon.Looped = true
beacon.Volume = 0.65
beacon.RollOffMaxDistance = {float(cfg['beaconRange'])}
beacon:SetAttribute("GameCraftPlayableSessionId", sid)
beacon:SetAttribute("GameCraftPlayableManaged", true)
beacon:SetAttribute("GameCraftPlayableNodeId", "CampfireGoal/FirePit/AudioBeacon")
beacon:SetAttribute("GameCraftOrigSoundId", beacon.SoundId)
beacon:SetAttribute("GameCraftOrigVolume", beacon.Volume)
beacon:SetAttribute("GameCraftOrigRollOffMaxDistance", beacon.RollOffMaxDistance)
beacon.Parent = pit
local fireLight = Instance.new("PointLight")
fireLight.Name = "CampfireLight"
fireLight.Color = Color3.fromRGB(255, 148, 66)
fireLight.Brightness = {float(cfg['campfireBrightness'])}
fireLight.Range = 28
fireLight.Enabled = false
fireLight:SetAttribute("GameCraftPlayableSessionId", sid)
fireLight:SetAttribute("GameCraftPlayableManaged", true)
fireLight:SetAttribute("GameCraftPlayableNodeId", "CampfireGoal/FirePit/CampfireLight")
fireLight:SetAttribute("GameCraftOrigColor", fireLight.Color)
fireLight:SetAttribute("GameCraftOrigBrightness", fireLight.Brightness)
fireLight:SetAttribute("GameCraftOrigRange", fireLight.Range)
fireLight.Parent = pit
local fireFx = Instance.new("Fire")
fireFx.Name = "CampfireFlame"
fireFx.Enabled = false
fireFx:SetAttribute("GameCraftPlayableSessionId", sid)
fireFx:SetAttribute("GameCraftPlayableManaged", true)
fireFx:SetAttribute("GameCraftPlayableNodeId", "CampfireGoal/FirePit/CampfireFlame")
fireFx.Parent = pit
local prompt = Instance.new("ProximityPrompt")
prompt.Name = "LightCampfirePrompt"
prompt.ActionText = "点燃火堆"
prompt.ObjectText = "雨夜营地火堆"
prompt.HoldDuration = 0.4
prompt.MaxActivationDistance = 12
prompt:SetAttribute("GameCraftPlayableSessionId", sid)
prompt:SetAttribute("GameCraftPlayableManaged", true)
prompt:SetAttribute("GameCraftPlayableNodeId", "CampfireGoal/FirePit/LightCampfirePrompt")
prompt:SetAttribute("GameCraftOrigActionText", prompt.ActionText)
prompt:SetAttribute("GameCraftOrigHoldDuration", prompt.HoldDuration)
prompt:SetAttribute("GameCraftOrigMaxActivationDistance", prompt.MaxActivationDistance)
prompt.Parent = pit
local scr = Instance.new("Script")
scr.Name = scrName
scr:SetAttribute("GameCraftPlayableSessionId", sid)
scr:SetAttribute("GameCraftPlayableOpId", opId)
scr:SetAttribute("GameCraftPlayableRevision", rev)
scr.Source = serverSource
scr.Parent = sss
local view = Instance.new("LocalScript")
view.Name = viewName
view:SetAttribute("GameCraftPlayableSessionId", sid)
view:SetAttribute("GameCraftPlayableOpId", opId)
view:SetAttribute("GameCraftPlayableRevision", rev)
view.Source = viewSource
view.Parent = starter
return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, root = root:GetFullName(), spawn = spawn:GetFullName(), campfire = campfire:GetFullName(), prompt = prompt:GetFullName(), script = scr:GetFullName(), postDeployLighting = snapLighting(), ownedRootName = rootName, ownedScripts = {{scrName, viewName}}, opId = opId, revision = rev}}) .. "@@END_GAS_JSON@@"
"""


class PlaytestTuningManager:
    """Manages playable prototype sessions, live immediate vs. deferred tuning, feel comparison & selective commit."""

    def __init__(self, data_dir: Path, max_sessions: int = 30) -> None:
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "playtest_sessions.json"
        self.max_sessions = max_sessions
        self._state = self._load()

    def _load(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("sessions"), list):
                    return raw
            except Exception:
                pass
        return {"version": 1, "sessions": []}

    @staticmethod
    def _is_session_protected(sess: dict[str, Any]) -> bool:
        """Return True for any active, unconfirmed, conflicted, or pending-recovery session."""
        if sess.get("playtestActive"):
            return True
        dep = str(sess.get("deployStatus") or "")
        if dep in ("deploying", "execution_unknown", "deployed"):
            return True
        rec = str(sess.get("recoveryStatus") or "")
        if rec in ("waiting_reconnect", "execution_unknown", "failed", "partially_recovered", "conflict_preserved"):
            return True
        st = str(sess.get("status") or "")
        if st in ("deployed", "deploying", "execution_unknown", "conflict_preserved", "partially_recovered"):
            return True
        return False

    def _save(self) -> None:
        sessions = list(self._state.get("sessions") or [])
        protected_ids = {id(s) for s in sessions if self._is_session_protected(s)}
        prunable_count = len(sessions) - len(protected_ids)
        keep_prunable = max(0, self.max_sessions - len(protected_ids))
        drop_prunable = max(0, prunable_count - keep_prunable)
        kept: list[dict[str, Any]] = []
        for s in sessions:
            if id(s) in protected_ids:
                kept.append(s)
            elif drop_prunable > 0:
                drop_prunable -= 1
            else:
                kept.append(s)
        self._state["sessions"] = kept
        _atomic_write_json(self.path, self._state)

    @staticmethod
    def list_templates():
        return [{"templateId": "rainy_night_wayfinding", "name": "雨夜找路可玩样板",
                 "summary": "根据声音寻找营地，点燃火堆，支持提示和重新开始"}]

    def list_sessions(self) -> list[dict[str, Any]]:
        sessions = list(self._state.get("sessions") or [])
        protected_ids = {id(s) for s in sessions if self._is_session_protected(s)}
        keep_ids = set(protected_ids)
        remaining = max(0, 20 - len(keep_ids))
        if remaining > 0:
            for s in reversed(sessions):
                if id(s) not in keep_ids:
                    keep_ids.add(id(s))
                    remaining -= 1
                    if remaining <= 0:
                        break
        visible = [s for s in sessions if id(s) in keep_ids]
        return list(reversed(visible))

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        for s in self._state["sessions"]:
            if s.get("sessionId") == session_id:
                return s
        return None

    def create_session(
        self,
        *,
        template_id: str = "rainy_night_wayfinding",
        idea: str = "",
        choices: dict[str, Any] | None = None,
        studio_id: str = "",
        project_id: str = "",
        source_session_id: str = "",
    ) -> dict[str, Any]:
        cfg = dict(DEFAULT_RAINY_CAMP_PARAMS)
        if template_id != "rainy_night_wayfinding":
            return {"ok": False, "error": "unknown_template"}
        source_sess = None
        if source_session_id:
            source_sess = self.get_session(source_session_id)
            if not source_sess:
                return {"ok": False, "error": f"source_session_not_found: {source_session_id}"}
            template_id = str(source_sess.get("templateId") or template_id)
            cfg = dict(source_sess.get("draftParams") or cfg)
            idea = idea or str(source_sess.get("idea") or "")
        ch = dict(choices or {})
        feel_key = str(ch.get("movementFeel") or cfg["movementFeel"])
        if feel_key in FEEL_VARIANTS:
            cfg.update(FEEL_VARIANTS[feel_key]["params"])
            cfg["movementFeel"] = feel_key
        for k, v in ch.items():
            if k in cfg:
                cfg[k] = v
        now = int(time.time())
        sess = {
            "sessionId": f"play_{uuid.uuid4().hex[:10]}", "templateId": template_id,
            "idea": idea or "雨夜找路：从出生点靠声音找到营地并点燃火堆",
            "studioId": studio_id, "targetStudioId": studio_id, "targetProjectId": project_id,
            "status": "created", "deployStatus": "created",
            "isIsolatedCopy": True,
            "overwritesOriginal": False,
            "sourceTemplateId": template_id,
            "sourceSessionId": str(source_session_id or ""),
            "sourceProjectId": str(source_sess.get("targetProjectId") or "") if source_sess else "",
            "baselineParams": dict(cfg), "committedParams": dict(cfg), "draftParams": dict(cfg),
            "pendingNextRound": {}, "pendingLiveSync": {}, "syncStatus": "local_draft",
            "activeFeelVariant": feel_key, "observations": [], "createdAt": now, "updatedAt": now,
        }
        self._state["sessions"].append(sess)
        self._save()
        return {"ok": True, "session": dict(sess)}

    def create_isolated_copy(
        self,
        source_session_id: str,
        *,
        project_id: str = "",
        studio_id: str = "",
        idea: str = "",
        choices: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create an isolated editable copy from an existing playable session without mutating the source."""
        return self.create_session(
            source_session_id=source_session_id,
            project_id=project_id,
            studio_id=studio_id,
            idea=idea,
            choices=choices,
        )

    async def _require_studio(self, bridge: Any, expected_studio_id: str = "") -> tuple[str | None, str]:
        studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.06)
        if len(studios) != 1:
            return None, f"Expected 1 connected Roblox Studio, found {len(studios)}"
        st = studios[0]
        sid = str(st["id"])
        mode = str(st.get("mode") or "")
        if mode and mode not in ("Edit",):
            return None, f"Connected studio {sid} is in mode {mode}, expected Edit"
        if expected_studio_id and sid != expected_studio_id:
            return None, f"Connected studio {sid} differs from session studio {expected_studio_id}"
        return sid, ""

    async def _capture_verified_baseline(self, bridge: Any, studio_id: str) -> tuple[dict[str, Any] | None, str]:
        try:
            raw = await bridge.execute_luau(build_capture_playtest_baseline_luau(), studio_id=studio_id, timeout=8.0)
        except Exception as exc:
            return None, f"{type(exc).__name__}: {exc}"
        return _validate_playtest_baseline(raw)

    async def deploy_playable(
        self,
        bridge: Any,
        session_id: str,
        *,
        project_id: str = "",
        expected_studio_id: str = "",
    ) -> dict[str, Any]:
        from .creation_flow import build_operation_envelope

        sess = self.get_session(session_id)
        if not sess:
            return {"ok": False, "error": f"Session not found: {session_id}", "deployStatus": "not_found", "studioDeployCalls": 0}
        sess_project = str(sess.get("targetProjectId") or "")
        if project_id and sess_project and project_id != sess_project:
            return {
                "ok": False,
                "sessionId": session_id,
                "deployStatus": str(sess.get("deployStatus") or "created"),
                "error": f"project_mismatch: expected {sess_project}, got {project_id}",
                "studioDeployCalls": 0,
            }
        sess_studio = str(sess.get("targetStudioId") or sess.get("studioId") or "")
        if expected_studio_id and sess_studio and expected_studio_id != sess_studio:
            return {
                "ok": False,
                "sessionId": session_id,
                "deployStatus": str(sess.get("deployStatus") or "created"),
                "error": f"studio_mismatch: expected {sess_studio}, got {expected_studio_id}",
                "studioDeployCalls": 0,
            }
        req_studio = expected_studio_id or sess_studio
        if bridge is None:
            return {
                "ok": False,
                "sessionId": session_id,
                "deployStatus": str(sess.get("deployStatus") or "created"),
                "error": "Studio 未连接，无法部署试玩样板。",
                "studioDeployCalls": 0,
            }
        sid, err = await self._require_studio(bridge, req_studio)
        if not sid:
            return {
                "ok": False,
                "sessionId": session_id,
                "deployStatus": str(sess.get("deployStatus") or "created"),
                "error": err,
                "studioDeployCalls": 0,
            }

        # Crash/restart reconciliation: never blindly re-deploy or overwrite prePlaytestBaseline
        cur_deploy_status = str(sess.get("deployStatus") or "")
        if cur_deploy_status in ("deploying", "execution_unknown"):
            live_bl, bl_err = await self._capture_verified_baseline(bridge, sid)
            if live_bl is None:
                return {
                    "ok": False,
                    "sessionId": session_id,
                    "studioId": sid,
                    "deployStatus": "execution_unknown",
                    "reconciliationNeeded": True,
                    "error": f"deploy_reconcile_failed: {bl_err}",
                    "hasPrePlaytestBaseline": bool(sess.get("prePlaytestBaseline")),
                    "studioDeployCalls": 0,
                }
            if live_bl["hasPlayableRoot"] and live_bl["rootOwner"] == session_id:
                sess["deployStatus"] = "deployed"
                sess["status"] = "deployed"
                sess["playtestActive"] = True
                # NEVER treat live post-disconnect scene state as AI's confirmed write:
                # store separately so 3-way recovery compares against confirmed write or plannedLighting.
                sess["reconciledObservedLighting"] = live_bl["lighting"]
                sess["postDeployLightingConfirmed"] = bool(sess.get("postDeployLighting"))
                sess["deployedAt"] = int(sess.get("deployedAt") or time.time())
                sess["updatedAt"] = int(time.time())
                self._save()
                return {
                    "ok": True,
                    "sessionId": session_id,
                    "studioId": sid,
                    "deployStatus": "deployed",
                    "reconciled": True,
                    "redeployed": False,
                    "hasPrePlaytestBaseline": bool(sess.get("prePlaytestBaseline")),
                    "postDeployLighting": sess.get("postDeployLighting"),
                    "postDeployLightingConfirmed": bool(sess.get("postDeployLighting")),
                    "reconciledObservedLighting": live_bl["lighting"],
                    "studioDeployCalls": 0,
                    "envelope": build_operation_envelope(
                        engine_session_id=sid,
                        target_ids=[PLAYABLE_ROOT_NAME],
                        operation_id=str(sess.get("deployOperationId") or session_id),
                    ),
                }
            if live_bl["hasPlayableRoot"]:
                return {
                    "ok": False,
                    "sessionId": session_id,
                    "studioId": sid,
                    "deployStatus": "execution_unknown",
                    "reconciliationNeeded": True,
                    "error": "existing_scene_conflict",
                    "hasPrePlaytestBaseline": bool(sess.get("prePlaytestBaseline")),
                    "studioDeployCalls": 0,
                }
            # Root absent: safe to mark aborted so explicit retry can run fresh deploy
            sess["deployStatus"] = "aborted"
            sess["playtestActive"] = False
            sess["updatedAt"] = int(time.time())
            self._save()
            return {
                "ok": False,
                "sessionId": session_id,
                "studioId": sid,
                "deployStatus": "aborted",
                "reconciled": True,
                "redeployed": False,
                "error": "previous_deploy_not_applied_retry_safe",
                "hasPrePlaytestBaseline": bool(sess.get("prePlaytestBaseline")),
                "studioDeployCalls": 0,
            }

        # Determine whether we must capture a fresh pre-playtest baseline.
        # Prior confirmed zero-write aborts MUST re-capture so user edits made after the abort are preserved.
        need_capture = (
            not sess.get("prePlaytestBaseline")
            or (
                not sess.get("playtestActive")
                and (
                    str(sess.get("status") or "") in ("recovered", "conflict_preserved")
                    or str(sess.get("deployStatus") or "") in ("aborted", "created", "never_deployed")
                )
            )
        )
        fresh_baseline: dict[str, Any] | None = None
        if need_capture:
            bl_norm, bl_err = await self._capture_verified_baseline(bridge, sid)
            if bl_norm is None:
                sess["deployStatus"] = "aborted"
                sess["lastDeployError"] = f"baseline_capture_failed: {bl_err}"
                sess["updatedAt"] = int(time.time())
                try:
                    self._save()
                except Exception:
                    pass
                return {
                    "ok": False,
                    "sessionId": session_id,
                    "studioId": sid,
                    "deployStatus": "aborted",
                    "error": f"baseline_capture_failed: {bl_err}",
                    "hasPrePlaytestBaseline": False,
                    "studioDeployCalls": 0,
                }
            # Re-verify target studio did not change during capture
            sid2, err2 = await self._require_studio(bridge, sid)
            if not sid2:
                sess["deployStatus"] = "aborted"
                sess["lastDeployError"] = f"target_changed_during_capture: {err2}"
                sess["updatedAt"] = int(time.time())
                try:
                    self._save()
                except Exception:
                    pass
                return {
                    "ok": False,
                    "sessionId": session_id,
                    "studioId": sid,
                    "deployStatus": "aborted",
                    "error": f"target_changed_during_capture: {err2}",
                    "hasPrePlaytestBaseline": False,
                    "studioDeployCalls": 0,
                }
            fresh_baseline = bl_norm

        merged = dict(sess["draftParams"])
        merged.update(sess.get("pendingNextRound") or {})
        planned_lighting = _planned_lighting_from_params(merged)
        op_id = f"dep_{uuid.uuid4().hex[:10]}"
        rev = int(sess.get("deployRevision") or 0) + 1

        # Pre-persist target, original baseline, plannedLighting & deployOperationId BEFORE writing Studio
        prev_snapshot = dict(sess)
        if fresh_baseline is not None:
            sess["prePlaytestBaseline"] = fresh_baseline
        sess["plannedLighting"] = planned_lighting
        sess["studioId"] = sid
        sess["targetStudioId"] = sid
        if project_id:
            sess["targetProjectId"] = str(project_id)
        sess["deployOperationId"] = op_id
        sess["deployRevision"] = rev
        sess["deployStatus"] = "deploying"
        sess["ownedRootName"] = PLAYABLE_ROOT_NAME
        sess["ownedScripts"] = [PLAYABLE_SERVER_SCRIPT_NAME, PLAYABLE_VIEW_SCRIPT_NAME]
        sess["updatedAt"] = int(time.time())
        try:
            self._save()
        except Exception as exc:
            sess.clear()
            sess.update(prev_snapshot)
            return {
                "ok": False,
                "sessionId": session_id,
                "studioId": sid,
                "deployStatus": "aborted",
                "error": f"baseline_persist_failed: {type(exc).__name__}: {exc}",
                "hasPrePlaytestBaseline": bool(sess.get("prePlaytestBaseline")),
                "studioDeployCalls": 0,
            }

        try:
            res = await bridge.execute_luau(
                build_rainy_night_wayfinding_luau(merged, session_id, op_id=op_id, revision=rev),
                studio_id=sid,
                timeout=16.0,
            )
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            sess["deployStatus"] = "execution_unknown"
            sess["lastDeployError"] = err_msg
            sess["updatedAt"] = int(time.time())
            try:
                self._save()
            except Exception:
                pass
            return {
                "ok": False,
                "sessionId": session_id,
                "studioId": sid,
                "deployStatus": "execution_unknown",
                "error": err_msg,
                "hasPrePlaytestBaseline": bool(sess.get("prePlaytestBaseline")),
                "studioDeployCalls": 1,
            }

        if not isinstance(res, dict) or res.get("ok") is not True:
            err_msg = str((res or {}).get("error") or "Deploy failed") if isinstance(res, dict) else "Deploy response invalid"
            low = err_msg.lower()
            if not isinstance(res, dict) or "ok" not in res or any(t in low for t in ("timeout", "timed out", "disconnect", "unknown", "lost")):
                fail_status = "execution_unknown"
            elif sess.get("playtestActive"):
                fail_status = "deployed"
            else:
                fail_status = "aborted"
            if fail_status == "aborted" and not sess.get("playtestActive"):
                sess.pop("postDeployLighting", None)
                sess["postDeployLightingConfirmed"] = False
            sess["deployStatus"] = fail_status
            sess["lastDeployError"] = err_msg
            sess["updatedAt"] = int(time.time())
            self._save()
            return {
                "ok": False,
                "sessionId": session_id,
                "studioId": sid,
                "deployStatus": fail_status,
                "error": err_msg,
                "hasPrePlaytestBaseline": bool(sess.get("prePlaytestBaseline")),
                "studioDeployCalls": 1,
            }

        post_lighting = _normalize_lighting(res.get("postDeployLighting"))
        if post_lighting is None:
            if res.get("updated") and isinstance(sess.get("postDeployLighting"), dict):
                post_lighting = dict(sess["postDeployLighting"])
                post_lighting["fogEnd"] = float(merged.get("fogEnd", post_lighting.get("fogEnd", DEFAULT_RAINY_CAMP_PARAMS["fogEnd"])))
            else:
                post_lighting = dict(planned_lighting)
        sess["draftParams"] = merged
        sess["pendingNextRound"] = {}
        sess["postDeployLighting"] = post_lighting
        sess["postDeployLightingConfirmed"] = True
        sess["status"] = "deployed"
        sess["deployStatus"] = "deployed"
        sess["playtestActive"] = True
        sess["deployedAt"] = int(time.time())
        sess["lastDeployError"] = ""
        sess["updatedAt"] = int(time.time())
        self._save()
        return {
            "ok": True,
            "sessionId": session_id,
            "studioId": sid,
            "deployStatus": "deployed",
            "deployOperationId": op_id,
            "deployRevision": rev,
            "result": res,
            "postDeployLighting": post_lighting,
            "postDeployLightingConfirmed": True,
            "ownedRootName": PLAYABLE_ROOT_NAME,
            "ownedScripts": [PLAYABLE_SERVER_SCRIPT_NAME, PLAYABLE_VIEW_SCRIPT_NAME],
            "hasPrePlaytestBaseline": bool(sess.get("prePlaytestBaseline")),
            "studioDeployCalls": 1,
            "envelope": build_operation_envelope(
                engine_session_id=sid,
                target_ids=[PLAYABLE_ROOT_NAME],
                operation_id=op_id,
            ),
        }

    async def recover_session(
        self,
        session_id: str,
        bridge: Any = None,
        *,
        project_id: str = "",
        expected_studio_id: str = "",
    ) -> dict[str, Any]:
        """Safely exit & clean up a playable test session without touching any user objects."""
        from .creation_flow import build_operation_envelope

        sess = self.get_session(session_id)
        if not sess:
            return {"ok": False, "error": f"Session not found: {session_id}", "recoveryStatus": "not_found", "readbackVerified": False, "studioCalls": 0}

        deploy_status = str(sess.get("deployStatus") or "")
        was_never_deployed = (
            deploy_status in ("created", "aborted", "never_deployed")
            and not sess.get("playtestActive")
            and not sess.get("deployedAt")
        ) or (
            not deploy_status
            and not sess.get("playtestActive")
            and not sess.get("deployedAt")
            and str(sess.get("status") or "") in ("created", "aborted", "never_deployed")
        )
        if was_never_deployed:
            return {
                "ok": True,
                "sessionId": session_id,
                "recoveryStatus": "never_deployed",
                "cleaned": [],
                "skipped": [],
                "preservedConflicts": [],
                "lightingAudit": {},
                "readbackVerified": True,
                "studioCalls": 0,
                "envelope": build_operation_envelope(
                    engine_session_id=str(sess.get("studioId") or ""),
                    operation_id=f"recover_{session_id}",
                ),
            }

        if (
            str(sess.get("status") or "") == "recovered"
            and str(sess.get("recoveryStatus") or "recovered") in ("recovered", "already_clean")
            and sess.get("readbackVerified") is True
            and not sess.get("playtestActive")
            and deploy_status not in ("deploying", "execution_unknown")
        ):
            return {
                "ok": True,
                "sessionId": session_id,
                "recoveryStatus": "already_clean",
                "cleaned": [],
                "skipped": [],
                "preservedConflicts": [],
                "lightingAudit": {},
                "readbackVerified": True,
                "studioCalls": 0,
                "envelope": build_operation_envelope(
                    engine_session_id=str(sess.get("studioId") or ""),
                    operation_id=f"recover_{session_id}",
                ),
            }

        sess_project = str(sess.get("targetProjectId") or "")
        if project_id and sess_project and project_id != sess_project:
            return {
                "ok": False,
                "sessionId": session_id,
                "recoveryStatus": "failed",
                "error": f"project_mismatch: expected {sess_project}, got {project_id}",
                "cleaned": [],
                "skipped": [],
                "preservedConflicts": [],
                "lightingAudit": {},
                "readbackVerified": False,
                "studioCalls": 0,
                "envelope": build_operation_envelope(
                    engine_session_id=str(sess.get("studioId") or ""),
                    operation_id=f"recover_{session_id}",
                ),
            }
        sess_studio = str(sess.get("targetStudioId") or sess.get("studioId") or "")
        if expected_studio_id and sess_studio and expected_studio_id != sess_studio:
            return {
                "ok": False,
                "sessionId": session_id,
                "recoveryStatus": "failed",
                "error": f"studio_mismatch: expected {sess_studio}, got {expected_studio_id}",
                "cleaned": [],
                "skipped": [],
                "preservedConflicts": [],
                "lightingAudit": {},
                "readbackVerified": False,
                "studioCalls": 0,
                "envelope": build_operation_envelope(
                    engine_session_id=sess_studio,
                    operation_id=f"recover_{session_id}",
                ),
            }

        if bridge is None:
            sess["recoveryStatus"] = "waiting_reconnect"
            sess["readbackVerified"] = False
            sess["updatedAt"] = int(time.time())
            self._save()
            return {
                "ok": False,
                "sessionId": session_id,
                "recoveryStatus": "waiting_reconnect",
                "error": "Studio 未连接，暂缓实机试玩清理；连接原 Studio 后可再次调用 recover。",
                "cleaned": [],
                "skipped": [],
                "preservedConflicts": [],
                "lightingAudit": {},
                "readbackVerified": False,
                "studioCalls": 0,
                "envelope": build_operation_envelope(
                    engine_session_id=sess_studio,
                    operation_id=f"recover_{session_id}",
                ),
            }

        req_studio = expected_studio_id or sess_studio
        try:
            studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.06)
        except Exception as exc:
            sess["recoveryStatus"] = "waiting_reconnect"
            sess["readbackVerified"] = False
            sess["updatedAt"] = int(time.time())
            self._save()
            return {
                "ok": False,
                "sessionId": session_id,
                "recoveryStatus": "waiting_reconnect",
                "error": f"list_studios_failed: {type(exc).__name__}: {exc}",
                "cleaned": [],
                "skipped": [],
                "preservedConflicts": [],
                "lightingAudit": {},
                "readbackVerified": False,
                "studioCalls": 0,
                "envelope": build_operation_envelope(
                    engine_session_id=sess_studio,
                    operation_id=f"recover_{session_id}",
                ),
            }

        if len(studios) == 0:
            sess["recoveryStatus"] = "waiting_reconnect"
            sess["readbackVerified"] = False
            sess["updatedAt"] = int(time.time())
            self._save()
            return {
                "ok": False,
                "sessionId": session_id,
                "recoveryStatus": "waiting_reconnect",
                "error": "Expected 1 connected Roblox Studio, found 0",
                "cleaned": [],
                "skipped": [],
                "preservedConflicts": [],
                "lightingAudit": {},
                "readbackVerified": False,
                "studioCalls": 0,
                "envelope": build_operation_envelope(
                    engine_session_id=sess_studio,
                    operation_id=f"recover_{session_id}",
                ),
            }
        if len(studios) != 1:
            return {
                "ok": False,
                "sessionId": session_id,
                "recoveryStatus": "failed",
                "error": f"Expected 1 connected Roblox Studio, found {len(studios)}",
                "cleaned": [],
                "skipped": [],
                "preservedConflicts": [],
                "lightingAudit": {},
                "readbackVerified": False,
                "studioCalls": 0,
                "envelope": build_operation_envelope(
                    engine_session_id=sess_studio,
                    operation_id=f"recover_{session_id}",
                ),
            }
        sid = str(studios[0]["id"])
        if req_studio and sid != req_studio:
            return {
                "ok": False,
                "sessionId": session_id,
                "recoveryStatus": "failed",
                "error": f"studio_mismatch: Connected studio {sid} differs from session studio {req_studio}",
                "cleaned": [],
                "skipped": [],
                "preservedConflicts": [],
                "lightingAudit": {},
                "readbackVerified": False,
                "studioCalls": 0,
                "envelope": build_operation_envelope(
                    engine_session_id=req_studio,
                    operation_id=f"recover_{session_id}",
                ),
            }

        baseline = sess.get("prePlaytestBaseline") or {}
        planned_lt = sess.get("plannedLighting")
        post_lt = sess.get("postDeployLighting")
        luau = build_recover_playtest_luau(
            session_id,
            baseline,
            planned_lighting=planned_lt,
            post_deploy_lighting=post_lt,
        )
        try:
            raw_res = await bridge.execute_luau(luau, studio_id=sid, timeout=12.0)
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            sess["recoveryStatus"] = "execution_unknown"
            sess["readbackVerified"] = False
            sess["lastRecoveryError"] = err_msg
            sess["updatedAt"] = int(time.time())
            self._save()
            return {
                "ok": False,
                "sessionId": session_id,
                "studioId": sid,
                "recoveryStatus": "execution_unknown",
                "error": err_msg,
                "cleaned": [],
                "skipped": [],
                "preservedConflicts": [],
                "lightingAudit": {},
                "readbackVerified": False,
                "studioCalls": 1,
                "envelope": build_operation_envelope(
                    engine_session_id=sid,
                    operation_id=f"recover_{session_id}",
                ),
            }

        parsed, inv_status, inv_err = _validate_recover_response(raw_res)
        if parsed is None:
            sess["recoveryStatus"] = inv_status
            sess["readbackVerified"] = False
            sess["lastRecoveryError"] = inv_err
            sess["updatedAt"] = int(time.time())
            self._save()
            return {
                "ok": False,
                "sessionId": session_id,
                "studioId": sid,
                "recoveryStatus": inv_status,
                "error": inv_err,
                "cleaned": [],
                "skipped": [],
                "preservedConflicts": [],
                "lightingAudit": {},
                "readbackVerified": False,
                "studioCalls": 1,
                "envelope": build_operation_envelope(
                    engine_session_id=sid,
                    operation_id=f"recover_{session_id}",
                ),
            }

        cleaned = parsed["cleaned"]
        skipped = parsed["skipped"]
        still_has_root = parsed["stillHasRoot"]
        preserved_conflicts = parsed["preservedConflicts"]
        lighting_audit = parsed["lightingAudit"]
        script_audit = parsed["scriptAudit"]

        if not parsed["ok"] or skipped or still_has_root:
            status = "partially_recovered" if (cleaned or skipped or still_has_root) else "failed"
            ok = False
            readback_ok = False
            sess["status"] = status
            sess["recoveryStatus"] = status
            sess["readbackVerified"] = False
            sess["lastRecoveryError"] = str((raw_res or {}).get("error") or ("leftover_or_skipped" if status == "partially_recovered" else "recover_failed"))
            sess["preservedConflicts"] = preserved_conflicts
            sess["updatedAt"] = int(time.time())
            self._save()
        elif preserved_conflicts:
            status = "conflict_preserved"
            ok = True
            readback_ok = True
            sess["status"] = "conflict_preserved"
            sess["recoveryStatus"] = "conflict_preserved"
            sess["deployStatus"] = "recovered"
            sess["playtestActive"] = False
            sess["readbackVerified"] = True
            sess["preservedConflicts"] = preserved_conflicts
            sess["lastRecoveryError"] = ""
            sess["recoveredAt"] = int(time.time())
            sess["updatedAt"] = int(time.time())
            self._save()
        else:
            restored_any = _lighting_entry_restored(lighting_audit)
            status = "recovered" if (cleaned or restored_any) else "already_clean"
            ok = True
            readback_ok = True
            sess["status"] = "recovered"
            sess["recoveryStatus"] = status
            sess["deployStatus"] = "recovered"
            sess["playtestActive"] = False
            sess["readbackVerified"] = True
            sess["preservedConflicts"] = []
            sess["lastRecoveryError"] = ""
            sess["recoveredAt"] = int(time.time())
            sess["updatedAt"] = int(time.time())
            self._save()

        return {
            "ok": ok,
            "sessionId": session_id,
            "studioId": sid,
            "recoveryStatus": status,
            "cleaned": cleaned,
            "skipped": skipped,
            "preservedConflicts": preserved_conflicts,
            "lightingAudit": lighting_audit,
            "scriptAudit": script_audit,
            "stillHasRoot": still_has_root,
            "readbackVerified": readback_ok,
            "studioCalls": 1,
            "envelope": build_operation_envelope(
                engine_session_id=sid,
                target_ids=cleaned or [PLAYABLE_ROOT_NAME],
                operation_id=f"recover_{session_id}",
            ),
        }

    async def tune_live_feel(self, bridge: Any, session_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        sess = self.get_session(session_id)
        if not sess:
            return {"ok": False, "error": f"Session not found: {session_id}"}
        immediate = {k: v for k, v in (patch or {}).items() if k in IMMEDIATE_PLAYTEST_KEYS}
        deferred = {k: v for k, v in (patch or {}).items() if k in DEFERRED_STRUCTURAL_KEYS}
        unknown = [k for k in (patch or {}) if k not in IMMEDIATE_PLAYTEST_KEYS and k not in DEFERRED_STRUCTURAL_KEYS]
        if not immediate and not deferred:
            return {"ok": False, "error": "No valid playable parameters provided", "unknownKeys": unknown}
        readback_attrs: dict[str, Any] = {}
        if immediate:
            if bridge is None:
                sid, err = None, "Studio 未连接，已保留本地草稿等待重连同步。"
            else:
                try:
                    sid, err = await self._require_studio(bridge, str(sess.get("studioId") or ""))
                except Exception as exc:
                    sid, err = None, f"studio_disconnected: {type(exc).__name__}: {exc}"
            if not sid:
                low_err = str(err or "").lower()
                is_disconnected = (
                    bridge is None
                    or "found 0" in low_err
                    or "studio_disconnected" in low_err
                    or "未连接" in low_err
                )
                if is_disconnected:
                    sess["draftParams"].update(immediate)
                    pending_sync = dict(sess.get("pendingLiveSync") or {})
                    pending_sync.update(immediate)
                    sess["pendingLiveSync"] = pending_sync
                    sess["syncStatus"] = "draft_preserved_disconnected"
                    if deferred:
                        sess["pendingNextRound"].update(deferred)
                    sess["updatedAt"] = int(time.time())
                    self._save()
                    return {
                        "ok": False,
                        "error": err,
                        "studioApplied": False,
                        "draftPreserved": True,
                        "syncStatus": "draft_preserved_disconnected",
                        "preservedDraftKeys": list(immediate.keys()),
                        "appliedImmediately": {},
                        "deferredNextRound": deferred,
                        "unknownKeys": unknown,
                    }
                return {"ok": False, "error": err, "studioApplied": False, "draftPreserved": False}
            res = await bridge.execute_luau(build_hot_tune_playable_luau(immediate, session_id, {k: sess["draftParams"][k] for k in immediate}), studio_id=sid, timeout=10.0)
            if not isinstance(res, dict) or res.get("ok") is not True:
                return {"ok": False, "error": str((res or {}).get("error") or "Hot-tune failed"), "studioApplied": False}
            rb = await bridge.execute_luau(build_read_playable_attrs_luau(), studio_id=sid, timeout=8.0)
            readback_attrs = (rb or {}).get("attrs") if isinstance(rb, dict) and rb.get("ok") else {}
            mismatches = [k for k, v in immediate.items() if k not in readback_attrs or abs(float(readback_attrs[k]) - float(v)) > 0.05]
            if mismatches:
                return {"ok": False, "error": "Live readback mismatch", "mismatches": mismatches, "studioApplied": False}
            sess["draftParams"].update(immediate)
            pending_sync = dict(sess.get("pendingLiveSync") or {})
            for k in immediate:
                pending_sync.pop(k, None)
            sess["pendingLiveSync"] = pending_sync
            sess["syncStatus"] = "synced" if not pending_sync else "partial_sync"
            if "fogEnd" in immediate and isinstance(sess.get("postDeployLighting"), dict):
                sess["postDeployLighting"]["fogEnd"] = float(immediate["fogEnd"])
        if deferred:
            sess["pendingNextRound"].update(deferred)
        sess["updatedAt"] = int(time.time())
        self._save()
        return {"ok": True, "sessionId": session_id, "studioApplied": bool(immediate), "appliedImmediately": immediate, "deferredNextRound": deferred, "unknownKeys": unknown, "readback": readback_attrs}

    async def compare_feel_variant(self, bridge: Any, session_id: str, variant_key: str) -> dict[str, Any]:
        v = FEEL_VARIANTS.get(str(variant_key or "").strip().lower())
        if not v:
            return {"ok": False, "error": f"Unknown feel variant: {variant_key}", "available": list(FEEL_VARIANTS.keys())}
        res = await self.tune_live_feel(bridge, session_id, dict(v["params"]))
        if res.get("ok"):
            sess = self.get_session(session_id)
            if sess:
                sess["activeFeelVariant"] = v["key"]
                self._save()
            res["variant"] = v
        return res

    def commit_selected_params(self, session_id: str, keys: list[str], *, output_dir: Path | None = None) -> dict[str, Any]:
        sess = self.get_session(session_id)
        if not sess:
            return {"ok": False, "error": f"Session not found: {session_id}"}
        valid_keys = [k for k in dict.fromkeys(keys) if k in sess["draftParams"] or k in sess.get("pendingNextRound", {})]
        if not valid_keys:
            return {"ok": False, "error": "No valid parameter keys selected for commit"}
        committed_updates: dict[str, Any] = {}
        for k in valid_keys:
            val = sess["pendingNextRound"][k] if k in sess.get("pendingNextRound", {}) else sess["draftParams"][k]
            sess["committedParams"][k] = val
            committed_updates[k] = val
        discarded_trial_keys = [k for k, v in sess["draftParams"].items() if k not in valid_keys and sess["committedParams"].get(k) != v]
        luau_text = render_playable_config_luau(sess["committedParams"], list(sess["committedParams"].keys()))
        out_root = Path(output_dir) if output_dir else (self.data_dir / "playable_configs")
        out_root.mkdir(parents=True, exist_ok=True)
        cfg_file = out_root / f"PlayableConfig_{session_id}.luau"
        cfg_file.write_text(luau_text, encoding="utf-8")
        sess["draftParams"] = dict(sess["committedParams"])
        sess["pendingNextRound"] = {}
        sess["lastConfigPath"] = str(cfg_file)
        sess["updatedAt"] = int(time.time())
        self._save()
        return {"ok": True, "sessionId": session_id, "committedKeys": valid_keys, "committedUpdates": committed_updates, "discardedTrialKeys": discarded_trial_keys, "configPath": str(cfg_file), "luau": luau_text}

    async def commit_live_selection(self, bridge: Any, session_id: str, keys: list[str]) -> dict[str, Any]:
        sess = self.get_session(session_id)
        if not sess or not any(k in sess["draftParams"] for k in keys):
            return {"ok": False, "error": "请选择要保存的参数。"}
        changed = [k for k, v in sess["draftParams"].items() if v != sess["committedParams"].get(k) and k not in keys]
        discarded = changed + [k for k in sess["pendingNextRound"] if k not in keys and k not in changed]
        restore = {k: sess["committedParams"][k] for k in changed if k in IMMEDIATE_PLAYTEST_KEYS}
        if restore:
            res = await self.tune_live_feel(bridge, session_id, restore)
            if not res["ok"]:
                return res
        result = self.commit_selected_params(session_id, keys)
        return {**result, "discardedTrialKeys": discarded, "restoredLiveKeys": list(restore)}

    async def discard_uncommitted(self, bridge: Any, session_id: str) -> dict[str, Any]:
        sess = self.get_session(session_id)
        if not sess:
            return {"ok": False, "error": f"Session not found: {session_id}"}
        restore = {k: sess["committedParams"][k] for k in IMMEDIATE_PLAYTEST_KEYS if k in sess["committedParams"]}
        res = await self.tune_live_feel(bridge, session_id, restore)
        if res.get("ok"):
            sess["draftParams"] = dict(sess["committedParams"])
            sess["pendingNextRound"] = {}
            self._save()
        return res

    def record_observation(self, session_id: str, *, understood_goal_sec: float | None = None, completed: bool = False, retries: int = 0, notes: str = "") -> dict[str, Any]:
        sess = self.get_session(session_id)
        if not sess:
            return {"ok": False, "error": f"Session not found: {session_id}"}
        obs = {"understoodGoalSec": understood_goal_sec, "completed": bool(completed), "retries": int(retries), "notes": str(notes or ""), "at": int(time.time())}
        sess["observations"].append(obs)
        sess["updatedAt"] = int(time.time())
        self._save()
        return {"ok": True, "observation": obs, "totalObservations": len(sess["observations"])}
