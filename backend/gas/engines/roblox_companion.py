"""Lightweight open-source Roblox Studio companion plugin (GameCraftCompanion.lua).

Bridges the 3 primitives official StudioMCP.exe does not expose natively:
1. Human-Edit Yield Heartbeat: detects active human mouse/selection/camera edits in Studio
   so AI operations can politely yield instead of fighting the creator's hand.
2. In-Viewport Mobile Safe-Area Overlay: toggles non-destructive CoreGui phone-notch /
   landscape / portrait safe-area guides directly inside Roblox Studio.
3. Multi-Player & Multi-Screen Quick Helper toolbar inside Studio.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import threading
import time
from typing import Any

COMPANION_VERSION = "1.0.0"
COMPANION_FILENAME = "GameCraftCompanion.lua"

_HUMAN_ACTIVITY_LOCK = threading.Lock()
_HUMAN_ACTIVITY_STATE: dict[str, Any] = {
    "lastHeartbeatAt": 0.0,
    "lastAction": "",
    "studioPlace": "",
    "pluginVersion": "",
    "yieldEnabled": True,
}


def record_human_heartbeat(
    *,
    action: str = "edit",
    studio_place: str = "",
    plugin_version: str = COMPANION_VERSION,
    yield_enabled: bool = True,
) -> dict[str, Any]:
    now = time.time()
    with _HUMAN_ACTIVITY_LOCK:
        _HUMAN_ACTIVITY_STATE["lastHeartbeatAt"] = now
        _HUMAN_ACTIVITY_STATE["lastAction"] = str(action or "edit")[:60]
        _HUMAN_ACTIVITY_STATE["studioPlace"] = str(studio_place or "")[:120]
        _HUMAN_ACTIVITY_STATE["pluginVersion"] = str(plugin_version or COMPANION_VERSION)[:32]
        _HUMAN_ACTIVITY_STATE["yieldEnabled"] = bool(yield_enabled)
        return dict(_HUMAN_ACTIVITY_STATE)


def get_human_activity_status(active_window_sec: float = 4.0) -> dict[str, Any]:
    now = time.time()
    with _HUMAN_ACTIVITY_LOCK:
        st = dict(_HUMAN_ACTIVITY_STATE)
    age = round(now - float(st.get("lastHeartbeatAt") or 0.0), 2) if st.get("lastHeartbeatAt") else -1.0
    is_busy = bool(st.get("yieldEnabled", True) and age >= 0 and age <= active_window_sec)
    return {
        "humanBusy": is_busy,
        "secondsSinceLastEdit": age,
        "lastAction": st.get("lastAction") or "",
        "studioPlace": st.get("studioPlace") or "",
        "pluginVersion": st.get("pluginVersion") or "",
        "yieldEnabled": bool(st.get("yieldEnabled", True)),
    }


def resolve_roblox_plugins_dir() -> Path:
    """Return the local Roblox Studio user Plugins directory on Windows or macOS."""
    override = os.environ.get("GAMECRAFT_ROBLOX_PLUGINS_DIR") or os.environ.get("DREAMCRAFT_ROBLOX_PLUGINS_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(local_app) / "Roblox" / "Plugins"
    if sys.platform == "darwin":
        return Path.home() / "Documents" / "Roblox" / "Plugins"
    return Path.home() / ".local" / "share" / "Roblox" / "Plugins"


def build_companion_plugin_source(server_port: int = 47890) -> str:
    """Return transparent, open-source single-file Roblox Studio plugin code."""
    return f"""--!strict
-- GameCraftCompanion.lua (Open-Source Companion Plugin for GameCraft)
-- Version: {COMPANION_VERSION}
-- Purpose:
--   1. Human-Edit Yield Heartbeat (marks non-AI Selection/ChangeHistory activity so AI yields politely)
--   2. Non-destructive CoreGui Mobile Safe-Area Overlay (iPhone Landscape / Portrait / iPad guides)
--   3. Quick Multi-Player & Responsive UI diagnostics shortcut in Studio Plugin Toolbar

local ChangeHistoryService = game:GetService("ChangeHistoryService")
local CoreGui = game:GetService("CoreGui")
local HttpService = game:GetService("HttpService")
local RunService = game:GetService("RunService")
local Selection = game:GetService("Selection")

if not RunService:IsEdit() then
    return
end

local PLUGIN_VERSION = "{COMPANION_VERSION}"
local HEARTBEAT_URL = "http://127.0.0.1:{int(server_port)}/api/studio/companion/heartbeat"
local OVERLAY_NAME = "__GameCraftSafeAreaGuide__"

local toolbar = plugin:CreateToolbar("GameCraft")
local btnYield = toolbar:CreateButton(
    "GameCraftYield",
    "手操礼让：你在 Studio 手动拖拽或编辑时，自动通知 GameCraft AI 礼让避免抢鼠标",
    "rbxassetid://4458901886",
    "手操礼让: 开"
)
local btnGuide = toolbar:CreateButton(
    "GameCraftMobileGuide",
    "在视口叠加不落盘的手机安全区/刘海参考线（循环切换：关 -> 横屏手机 -> 竖屏手机 -> 平板）",
    "rbxassetid://4458901886",
    "手机安全区"
)
local btnMpInfo = toolbar:CreateButton(
    "GameCraftMpHint",
    "在输出窗口打印当前 StarterGui 与公开 Remote 数量，便于多人与多屏体检",
    "rbxassetid://4458901886",
    "多屏/联机速览"
)

local yieldEnabled = true
btnYield:SetActive(true)

local lastPingAt = 0
local function reportHumanActivity(actionName: string)
    if not yieldEnabled then return end
    local now = os.clock()
    if now - lastPingAt < 1.2 then return end
    lastPingAt = now

    pcall(function()
        workspace:SetAttribute("__GameCraftPluginVersion", PLUGIN_VERSION)
        workspace:SetAttribute("__GameCraftUserActiveAt", os.time())
        workspace:SetAttribute("__GameCraftUserAction", actionName)
    end)

    task.spawn(function()
        pcall(function()
            HttpService:RequestAsync({{
                Url = HEARTBEAT_URL,
                Method = "POST",
                Headers = {{ ["Content-Type"] = "application/json" }},
                Body = HttpService:JSONEncode({{
                    action = actionName,
                    studio_place = game.Name,
                    plugin_version = PLUGIN_VERSION,
                    yield_enabled = yieldEnabled,
                }}),
            }})
        end)
    end)
end

pcall(function()
    workspace:SetAttribute("__GameCraftPluginVersion", PLUGIN_VERSION)
    workspace:SetAttribute("__GameCraftYieldEnabled", true)
end)

btnYield.Click:Connect(function()
    yieldEnabled = not yieldEnabled
    btnYield:SetActive(yieldEnabled)
    pcall(function()
        workspace:SetAttribute("__GameCraftYieldEnabled", yieldEnabled)
    end)
    print("[GameCraft] 手操礼让已" .. (yieldEnabled and "开启" or "关闭"))
end)

Selection.SelectionChanged:Connect(function()
    reportHumanActivity("selection")
end)

pcall(function()
    ChangeHistoryService.OnWaypoint:Connect(function(waypointName)
        local w = tostring(waypointName or "")
        if string.find(w, "GameCraft", 1, true) or string.find(w, "GAS", 1, true) then
            return
        end
        reportHumanActivity("waypoint:" .. string.sub(w, 1, 24))
    end)
end)

-- Safe-Area Guide Overlay (lives strictly in CoreGui, never saved into .rbxl)
local GUIDE_MODES = {{
    {{ key = "off", label = "关闭" }},
    {{ key = "phone_land", label = "iPhone 横屏安全区 (844×390)", padLeft = 44, padRight = 44, padTop = 36, padBottom = 21 }},
    {{ key = "phone_port", label = "iPhone 竖屏安全区 (390×844)", padLeft = 16, padRight = 16, padTop = 52, padBottom = 34 }},
    {{ key = "tablet", label = "iPad 平板安全区 (1024×768)", padLeft = 24, padRight = 24, padTop = 36, padBottom = 20 }},
}}
local guideIdx = 1

local function clearOverlay()
    local old = CoreGui:FindFirstChild(OVERLAY_NAME)
    if old then old:Destroy() end
end

local function applyOverlay(idx: number)
    clearOverlay()
    local mode = GUIDE_MODES[idx]
    if not mode or mode.key == "off" then
        btnGuide:SetActive(false)
        return
    end
    btnGuide:SetActive(true)
    local sg = Instance.new("ScreenGui")
    sg.Name = OVERLAY_NAME
    sg.IgnoreGuiInset = true
    sg.ResetOnSpawn = false
    sg.DisplayOrder = 9999

    local frame = Instance.new("Frame")
    frame.Name = "SafeAreaFrame"
    frame.BackgroundTransparency = 1
    frame.Position = UDim2.new(0, mode.padLeft or 0, 0, mode.padTop or 0)
    frame.Size = UDim2.new(1, -((mode.padLeft or 0) + (mode.padRight or 0)), 1, -((mode.padTop or 0) + (mode.padBottom or 0)))
    frame.Parent = sg

    local stroke = Instance.new("UIStroke")
    stroke.Color = Color3.fromRGB(56, 189, 248)
    stroke.Thickness = 2
    stroke.Transparency = 0.2
    stroke.Parent = frame

    local badge = Instance.new("TextLabel")
    badge.AnchorPoint = Vector2.new(0.5, 0)
    badge.Position = UDim2.new(0.5, 0, 0, 6)
    badge.Size = UDim2.new(0, 260, 0, 22)
    badge.BackgroundColor3 = Color3.fromRGB(15, 23, 42)
    badge.BackgroundTransparency = 0.2
    badge.TextColor3 = Color3.fromRGB(125, 211, 252)
    badge.Font = Enum.Font.GothamMedium
    badge.TextSize = 12
    badge.Text = "GameCraft · " .. mode.label
    badge.Parent = frame

    local corner = Instance.new("UICorner")
    corner.CornerRadius = UDim.new(0, 6)
    corner.Parent = badge

    sg.Parent = CoreGui
    print("[GameCraft] 安全区参考线已切换：" .. mode.label)
end

btnGuide.Click:Connect(function()
    guideIdx = (guideIdx % #GUIDE_MODES) + 1
    applyOverlay(guideIdx)
end)

btnMpInfo.Click:Connect(function()
    local sgCount, btnCount, remCount = 0, 0, 0
    for _, d in ipairs(game:GetService("StarterGui"):GetDescendants()) do
        if d:IsA("ScreenGui") then sgCount += 1 end
        if d:IsA("GuiButton") then btnCount += 1 end
    end
    for _, d in ipairs(game:GetService("ReplicatedStorage"):GetDescendants()) do
        if d:IsA("RemoteEvent") or d:IsA("RemoteFunction") or d:IsA("UnreliableRemoteEvent") then
            remCount += 1
        end
    end
    print(string.format("[GameCraft 速览] StarterGui=%d 个 ScreenGui / %d 个交互按钮 | ReplicatedStorage=%d 个 Remote", sgCount, btnCount, remCount))
end)

plugin.Unloading:Connect(function()
    clearOverlay()
end)
"""


def _companion_path(plugins_dir: Path) -> Path:
    # Update an existing plugin in place so Studio never loads two copies.
    path = plugins_dir / COMPANION_FILENAME
    legacy = plugins_dir / "DreamcraftCompanion.lua"
    return legacy if not path.exists() and legacy.is_file() else path


def get_companion_status(server_port: int = 47890) -> dict[str, Any]:
    plugins_dir = resolve_roblox_plugins_dir()
    plugin_path = _companion_path(plugins_dir)
    installed = plugin_path.is_file()
    installed_ver = ""
    if installed:
        try:
            head = plugin_path.read_text(encoding="utf-8", errors="ignore")[:400]
            for line in head.splitlines():
                if "Version:" in line:
                    installed_ver = line.split("Version:", 1)[1].strip()
                    break
        except OSError:
            pass
    return {
        "ok": True,
        "installed": installed,
        "upToDate": installed and (installed_ver == COMPANION_VERSION),
        "installedVersion": installed_ver,
        "latestVersion": COMPANION_VERSION,
        "pluginPath": str(plugin_path),
        "pluginsDir": str(plugins_dir),
        "activity": get_human_activity_status(),
        "sourcePreview": build_companion_plugin_source(server_port)[:1400],
    }


def install_companion_plugin(server_port: int = 47890) -> dict[str, Any]:
    plugins_dir = resolve_roblox_plugins_dir()
    plugins_dir.mkdir(parents=True, exist_ok=True)
    plugin_path = _companion_path(plugins_dir)
    src = build_companion_plugin_source(server_port)
    tmp = plugin_path.with_suffix(".lua.tmp")
    tmp.write_text(src, encoding="utf-8")
    tmp.replace(plugin_path)
    st = get_companion_status(server_port)
    st["message"] = f"已安装轻量开源辅助插件到 {plugin_path}（重启或重新打开 Roblox Studio 后工具栏即出现「GameCraft」按钮）"
    return st


def uninstall_companion_plugin(server_port: int = 47890) -> dict[str, Any]:
    plugins_dir = resolve_roblox_plugins_dir()
    plugin_path = _companion_path(plugins_dir)
    removed = False
    if plugin_path.is_file():
        plugin_path.unlink()
        removed = True
    st = get_companion_status(server_port)
    st["removed"] = removed
    st["message"] = "已卸载 Roblox Studio 辅助插件。" if removed else "未检测到已安装的辅助插件。"
    return st
