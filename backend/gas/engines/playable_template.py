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
from pathlib import Path
import time
from typing import Any
import uuid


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
    if snd and patch.beaconRange ~= nil then snd.RollOffMaxDistance = tonumber(patch.beaconRange) or snd.RollOffMaxDistance end
    local lt = pit:FindFirstChild("CampfireLight")
    if lt and patch.campfireBrightness ~= nil then lt.Brightness = tonumber(patch.campfireBrightness) or lt.Brightness end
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
return "@@GAS_JSON@@" .. HttpService:JSONEncode({
    ok = true,
    wsChildren = wsChildren,
    hasPlayableRoot = workspace:FindFirstChild("__GAS_PLAYABLE_RAINY_CAMP__") ~= nil,
    hasServerScript = sss:FindFirstChild("__GAS_RainyCampCore") ~= nil,
    hasViewScript = starter:FindFirstChild("__GAS_RainyCampView") ~= nil,
    lighting = {
        clockTime = Lighting.ClockTime,
        fogStart = Lighting.FogStart,
        fogEnd = Lighting.FogEnd,
        fogColor = {math.floor(Lighting.FogColor.R*255+0.5), math.floor(Lighting.FogColor.G*255+0.5), math.floor(Lighting.FogColor.B*255+0.5)},
    },
}) .. "@@END_GAS_JSON@@"
"""


def build_recover_playtest_luau(session_id: str, baseline: dict[str, Any] | None = None) -> str:
    """Safely remove ONLY this session's temporary playable fixtures and restore Lighting baseline."""
    bl_json = json.dumps(baseline or {}, separators=(",", ":"))
    return (
        'local HttpService = game:GetService("HttpService")\n'
        'local Lighting = game:GetService("Lighting")\n'
        'local sss = game:GetService("ServerScriptService")\n'
        'local starter = game:GetService("StarterPlayer").StarterPlayerScripts\n'
        f'local sid = {json.dumps(str(session_id or ""))}\n'
        f'local bl = HttpService:JSONDecode({json.dumps(bl_json)})\n'
        'local cleaned = {}\n'
        'local skipped = {}\n'
        'local root = workspace:FindFirstChild("__GAS_PLAYABLE_RAINY_CAMP__")\n'
        'if root then\n'
        '  local rsid = tostring(root:GetAttribute("SessionId") or "")\n'
        '  if sid == "" or rsid == sid then\n'
        '    root:Destroy()\n'
        '    table.insert(cleaned, "Workspace.__GAS_PLAYABLE_RAINY_CAMP__")\n'
        '  else\n'
        '    table.insert(skipped, "Workspace.__GAS_PLAYABLE_RAINY_CAMP__:session_mismatch")\n'
        '  end\n'
        'end\n'
        'if #skipped == 0 then\n'
        '  if not bl.hasServerScript then\n'
        '    local scr = sss:FindFirstChild("__GAS_RainyCampCore")\n'
        '    if scr then scr:Destroy(); table.insert(cleaned, "ServerScriptService.__GAS_RainyCampCore") end\n'
        '  end\n'
        '  if not bl.hasViewScript then\n'
        '    local vw = starter:FindFirstChild("__GAS_RainyCampView")\n'
        '    if vw then vw:Destroy(); table.insert(cleaned, "StarterPlayerScripts.__GAS_RainyCampView") end\n'
        '  end\n'
        '  if type(bl.lighting) == "table" then\n'
        '    local lt = bl.lighting\n'
        '    if lt.clockTime ~= nil then Lighting.ClockTime = tonumber(lt.clockTime) or Lighting.ClockTime end\n'
        '    if lt.fogStart ~= nil then Lighting.FogStart = tonumber(lt.fogStart) or Lighting.FogStart end\n'
        '    if lt.fogEnd ~= nil then Lighting.FogEnd = tonumber(lt.fogEnd) or Lighting.FogEnd end\n'
        '    if type(lt.fogColor) == "table" and #lt.fogColor == 3 then\n'
        '      Lighting.FogColor = Color3.fromRGB(tonumber(lt.fogColor[1]) or 128, tonumber(lt.fogColor[2]) or 128, tonumber(lt.fogColor[3]) or 128)\n'
        '    end\n'
        '  end\n'
        'end\n'
        'local stillHasRoot = workspace:FindFirstChild("__GAS_PLAYABLE_RAINY_CAMP__") ~= nil\n'
        'return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = (#skipped == 0), cleaned = cleaned, skipped = skipped, stillHasRoot = stillHasRoot}) .. "@@END_GAS_JSON@@"\n'
    )


def build_rainy_night_wayfinding_luau(params: dict[str, Any], session_id: str = "") -> str:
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
local oldScr, oldView = sss:FindFirstChild(scrName), starter:FindFirstChild(viewName)
local serverSource = {json.dumps(_CAMP_CORE, ensure_ascii=False)}
local viewSource = {json.dumps(_CAMP_VIEW, ensure_ascii=False)}
if old or oldScr or oldView then
    if sid == "" or not old or old:GetAttribute("SessionId") ~= sid or not oldScr or not oldView
        or oldScr.Source ~= serverSource or oldView.Source ~= viewSource
        or not old:FindFirstChild("CampfireGoal") or not old:FindFirstChild("WayfindingSpawn") then
        return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok=false,error="existing_scene_conflict"}}) .. "@@END_GAS_JSON@@"
    end
end
local root = old or Instance.new("Folder")
root:SetAttribute("SessionId", sid)
root.Name = rootName
for k, v in pairs({{walkSpeed={float(cfg['walkSpeed'])}, jumpPower={float(cfg['jumpPower'])}, cameraFov={float(cfg['cameraFov'])}, fogEnd={float(cfg['fogEnd'])}, beaconRange={float(cfg['beaconRange'])}, lostHintDelaySec={float(cfg['lostHintDelaySec'])}, campfireBrightness={float(cfg['campfireBrightness'])}, guidanceStyle={json.dumps(str(cfg['guidanceStyle']), ensure_ascii=False)}}}) do
    root:SetAttribute(k, v)
end
if old then
    local pit = old.CampfireGoal:FindFirstChild("FirePit")
    if not pit or not pit:FindFirstChild("AudioBeacon") or not pit:FindFirstChild("CampfireLight") then
        return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok=false,error="incomplete_scene"}}) .. "@@END_GAS_JSON@@"
    end
    old.WayfindingSpawn.Position = Vector3.new({float(sp[0])}, {float(sp[1])}, {float(sp[2])})
    pit.Position = Vector3.new({float(cp[0])}, {float(cp[1])}, {float(cp[2])})
    pit.AudioBeacon.RollOffMaxDistance = root:GetAttribute("beaconRange")
    pit.CampfireLight.Brightness = root:GetAttribute("campfireBrightness")
    Lighting.FogEnd = root:GetAttribute("fogEnd")
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok=true,root=root:GetFullName(),updated=true}}) .. "@@END_GAS_JSON@@"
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
ground.Parent = root
local spawn = Instance.new("SpawnLocation")
spawn.Name = "WayfindingSpawn"
spawn.Anchored = true
spawn.Size = Vector3.new(8, 1, 8)
spawn.Position = Vector3.new({float(sp[0])}, {float(sp[1])}, {float(sp[2])})
spawn.Neutral = true
spawn.Parent = root
local campfire = Instance.new("Model")
campfire.Name = "CampfireGoal"
campfire:SetAttribute("GameCraftObjectId", "gc_playable_campfire")
campfire:SetAttribute("Lit", false)
campfire.Parent = root
local pit = Instance.new("Part")
pit.Name = "FirePit"
pit.Anchored = true
pit.Size = Vector3.new(4.5, 1.2, 4.5)
pit.Position = Vector3.new({float(cp[0])}, {float(cp[1])}, {float(cp[2])})
pit.Color = Color3.fromRGB(72, 58, 48)
pit.Material = Enum.Material.Rock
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
beacon.Parent = pit
local fireLight = Instance.new("PointLight")
fireLight.Name = "CampfireLight"
fireLight.Color = Color3.fromRGB(255, 148, 66)
fireLight.Brightness = {float(cfg['campfireBrightness'])}
fireLight.Range = 28
fireLight.Enabled = false
fireLight.Parent = pit
local fireFx = Instance.new("Fire")
fireFx.Name = "CampfireFlame"
fireFx.Enabled = false
fireFx.Parent = pit
local prompt = Instance.new("ProximityPrompt")
prompt.Name = "LightCampfirePrompt"
prompt.ActionText = "点燃火堆"
prompt.ObjectText = "雨夜营地火堆"
prompt.HoldDuration = 0.4
prompt.MaxActivationDistance = 12
prompt.Parent = pit
local scr = Instance.new("Script")
scr.Name = scrName
scr.Source = serverSource
scr.Parent = sss
local view = Instance.new("LocalScript")
view.Name = viewName
view.Source = viewSource
view.Parent = starter
return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, root = root:GetFullName(), spawn = spawn:GetFullName(), campfire = campfire:GetFullName(), prompt = prompt:GetFullName(), script = scr:GetFullName()}}) .. "@@END_GAS_JSON@@"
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

    def _save(self) -> None:
        self._state["sessions"] = self._state["sessions"][-self.max_sessions:]
        _atomic_write_json(self.path, self._state)

    @staticmethod
    def list_templates():
        return [{"templateId": "rainy_night_wayfinding", "name": "雨夜找路可玩样板",
                 "summary": "根据声音寻找营地，点燃火堆，支持提示和重新开始"}]

    def list_sessions(self) -> list[dict[str, Any]]:
        return list(reversed(self._state["sessions"][-20:]))

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        for s in self._state["sessions"]:
            if s.get("sessionId") == session_id:
                return s
        return None

    def create_session(self, *, template_id: str = "rainy_night_wayfinding", idea: str = "", choices: dict[str, Any] | None = None, studio_id: str = "") -> dict[str, Any]:
        cfg = dict(DEFAULT_RAINY_CAMP_PARAMS)
        if template_id != "rainy_night_wayfinding":
            return {"ok": False, "error": "unknown_template"}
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
            "idea": idea or "雨夜找路：从出生点靠声音找到营地并点燃火堆", "studioId": studio_id, "status": "created",
            "baselineParams": dict(cfg), "committedParams": dict(cfg), "draftParams": dict(cfg),
            "pendingNextRound": {}, "activeFeelVariant": feel_key, "observations": [], "createdAt": now, "updatedAt": now,
        }
        self._state["sessions"].append(sess)
        self._save()
        return {"ok": True, "session": dict(sess)}

    async def _require_studio(self, bridge: Any, expected_studio_id: str = "") -> tuple[str | None, str]:
        studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.06)
        if len(studios) != 1:
            return None, f"Expected 1 connected Roblox Studio, found {len(studios)}"
        sid = str(studios[0]["id"])
        if expected_studio_id and sid != expected_studio_id:
            return None, f"Connected studio {sid} differs from session studio {expected_studio_id}"
        return sid, ""

    async def deploy_playable(self, bridge: Any, session_id: str) -> dict[str, Any]:
        sess = self.get_session(session_id)
        if not sess:
            return {"ok": False, "error": f"Session not found: {session_id}"}
        sid, err = await self._require_studio(bridge, str(sess.get("studioId") or ""))
        if not sid:
            return {"ok": False, "error": err}
        # Capture pre-playtest baseline snapshot before mutating Studio
        if not sess.get("prePlaytestBaseline"):
            try:
                bl = await bridge.execute_luau(build_capture_playtest_baseline_luau(), studio_id=sid, timeout=8.0)
                if isinstance(bl, dict) and bl.get("ok") is True:
                    sess["prePlaytestBaseline"] = bl
            except Exception:
                pass
        merged = dict(sess["draftParams"])
        merged.update(sess.get("pendingNextRound") or {})
        res = await bridge.execute_luau(build_rainy_night_wayfinding_luau(merged, session_id), studio_id=sid, timeout=16.0)
        if not isinstance(res, dict) or res.get("ok") is not True:
            return {"ok": False, "error": str((res or {}).get("error") or "Deploy failed")}
        sess["studioId"] = sid
        sess["draftParams"] = merged
        sess["pendingNextRound"] = {}
        sess["status"] = "deployed"
        sess["playtestActive"] = True
        sess["updatedAt"] = int(time.time())
        self._save()
        from .creation_flow import build_operation_envelope
        return {
            "ok": True,
            "sessionId": session_id,
            "studioId": sid,
            "result": res,
            "hasPrePlaytestBaseline": bool(sess.get("prePlaytestBaseline")),
            "envelope": build_operation_envelope(
                engine_session_id=sid,
                target_ids=["__GAS_PLAYABLE_RAINY_CAMP__"],
                operation_id=session_id,
            ),
        }

    async def recover_session(self, session_id: str, bridge: Any = None) -> dict[str, Any]:
        """Safely exit & clean up a playable test session without touching any user objects."""
        from .creation_flow import build_operation_envelope

        sess = self.get_session(session_id)
        if not sess:
            return {"ok": False, "error": f"Session not found: {session_id}", "recoveryStatus": "not_found"}
        if sess.get("status") == "recovered" and not sess.get("playtestActive"):
            return {
                "ok": True,
                "sessionId": session_id,
                "recoveryStatus": "already_clean",
                "cleaned": [],
                "skipped": [],
                "readbackVerified": True,
                "envelope": build_operation_envelope(engine_session_id=str(sess.get("studioId") or ""), operation_id=f"recover_{session_id}"),
            }
        if bridge is None:
            return {
                "ok": False,
                "sessionId": session_id,
                "recoveryStatus": "offline_deferred",
                "error": "Studio 未连接，暂缓实机试玩清理；连接原 Studio 后可再次调用 recover。",
                "cleaned": [],
                "skipped": [],
                "readbackVerified": False,
                "envelope": build_operation_envelope(engine_session_id=str(sess.get("studioId") or ""), operation_id=f"recover_{session_id}"),
            }
        sid, err = await self._require_studio(bridge, str(sess.get("studioId") or ""))
        if not sid:
            return {
                "ok": False,
                "sessionId": session_id,
                "recoveryStatus": "offline_deferred",
                "error": err or "目标 Studio 不匹配或未连接。",
                "cleaned": [],
                "skipped": [],
                "readbackVerified": False,
                "envelope": build_operation_envelope(engine_session_id=str(sess.get("studioId") or ""), operation_id=f"recover_{session_id}"),
            }
        baseline = sess.get("prePlaytestBaseline") or {}
        res = await bridge.execute_luau(build_recover_playtest_luau(session_id, baseline), studio_id=sid, timeout=12.0)
        if not isinstance(res, dict):
            return {
                "ok": False,
                "sessionId": session_id,
                "recoveryStatus": "partial_recovery",
                "error": "实机清理响应异常，请核对 Studio。",
                "readbackVerified": False,
                "envelope": build_operation_envelope(engine_session_id=sid, operation_id=f"recover_{session_id}"),
            }
        cleaned = list(res.get("cleaned") or [])
        skipped = list(res.get("skipped") or [])
        still_has_root = bool(res.get("stillHasRoot"))
        if skipped or (still_has_root and not cleaned):
            status = "partial_recovery" if cleaned else "partial_recovery"
            ok = False
        else:
            status = "recovered" if cleaned else "already_clean"
            ok = True
        if ok:
            sess["status"] = "recovered"
            sess["playtestActive"] = False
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
            "readbackVerified": bool(ok and not still_has_root),
            "envelope": build_operation_envelope(
                engine_session_id=sid,
                target_ids=cleaned or ["__GAS_PLAYABLE_RAINY_CAMP__"],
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
            sid, err = await self._require_studio(bridge, str(sess.get("studioId") or ""))
            if not sid:
                return {"ok": False, "error": err}
            res = await bridge.execute_luau(build_hot_tune_playable_luau(immediate, session_id, {k: sess["draftParams"][k] for k in immediate}), studio_id=sid, timeout=10.0)
            if not isinstance(res, dict) or res.get("ok") is not True:
                return {"ok": False, "error": str((res or {}).get("error") or "Hot-tune failed")}
            rb = await bridge.execute_luau(build_read_playable_attrs_luau(), studio_id=sid, timeout=8.0)
            readback_attrs = (rb or {}).get("attrs") if isinstance(rb, dict) and rb.get("ok") else {}
            mismatches = [k for k, v in immediate.items() if k not in readback_attrs or abs(float(readback_attrs[k]) - float(v)) > 0.05]
            if mismatches:
                return {"ok": False, "error": "Live readback mismatch", "mismatches": mismatches}
            sess["draftParams"].update(immediate)
        if deferred:
            sess["pendingNextRound"].update(deferred)
        sess["updatedAt"] = int(time.time())
        self._save()
        return {"ok": True, "sessionId": session_id, "appliedImmediately": immediate, "deferredNextRound": deferred, "unknownKeys": unknown, "readback": readback_attrs}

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
