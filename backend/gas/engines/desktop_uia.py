"""Orca-inspired Windows UIAutomation persistent `-Serve` sidecar for controlling native desktop apps.

Zero C++ toolchain required: compiles UIAutomationClient + System.Drawing C# helpers once per session
inside a persistent background PowerShell process communicating over UTF-8 JSON lines.
Enables AI agents to inspect and safely drive Roblox Studio dialogs, Blender panels, Unity/Godot/Unreal,
or other Windows apps when no MCP endpoint exists.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import threading
from typing import Any
import uuid

from ..config import APP_DATA_DIR, SNAPSHOTS_DIR

_UIA_PS1_SCRIPT = r"""param([switch]$Serve)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$utf8NoBom = New-Object System.Text.UTF8Encoding $false
[Console]::InputEncoding = $utf8NoBom
[Console]::OutputEncoding = $utf8NoBom
$OutputEncoding = $utf8NoBom

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms

Add-Type -ReferencedAssemblies @(
    'System.dll',
    [System.Drawing.Bitmap].Assembly.Location,
    [System.Windows.Forms.Screen].Assembly.Location
) -TypeDefinition @"
using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;

public static class DreamcraftUiaWin32 {
    [StructLayout(LayoutKind.Sequential)]
    public struct RECT { public int Left, Top, Right, Bottom; }

    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr hWnd, IntPtr hdcBlt, uint nFlags);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, int dx, int dy, uint dwData, UIntPtr dwExtraInfo);

    public static void LeftClick(int x, int y) {
        SetCursorPos(x, y);
        mouse_event(0x0002, 0, 0, 0, UIntPtr.Zero);
        mouse_event(0x0004, 0, 0, 0, UIntPtr.Zero);
    }

    public static bool CaptureWindowPng(IntPtr hwnd, string outPath) {
        RECT r;
        if (!GetWindowRect(hwnd, out r)) return false;
        int w = Math.Max(1, r.Right - r.Left);
        int h = Math.Max(1, r.Bottom - r.Top);
        using (Bitmap bmp = new Bitmap(w, h, PixelFormat.Format32bppArgb)) {
            using (Graphics g = Graphics.FromImage(bmp)) {
                IntPtr hdc = g.GetHdc();
                bool ok = PrintWindow(hwnd, hdc, 2);
                g.ReleaseHdc(hdc);
                if (!ok) {
                    g.CopyFromScreen(r.Left, r.Top, 0, 0, new Size(w, h));
                }
            }
            bmp.Save(outPath, ImageFormat.Png);
            return true;
        }
    }
}
"@

$script:LastElements = @{}

function Find-TargetWindow([string]$appQuery, [int]$excludePid) {
    $procs = Get-Process | Where-Object { $_.MainWindowHandle -ne 0 -and $_.Id -ne $excludePid }
    $pidNum = 0
    if ([int]::TryParse($appQuery, [ref]$pidNum)) {
        $p = $procs | Where-Object { $_.Id -eq $pidNum } | Select-Object -First 1
        if ($p) { return $p }
    }
    $q = ($appQuery -as [string]).ToLowerInvariant()
    $p = $procs | Where-Object { $_.ProcessName.ToLowerInvariant().Contains($q) -or $_.MainWindowTitle.ToLowerInvariant().Contains($q) } | Select-Object -First 1
    return $p
}

function Handle-Request($req) {
    $op = [string]$req.op
    $excludePid = if ($req.excludePid) { [int]$req.excludePid } else { 0 }

    if ($op -eq "list_apps") {
        $items = @()
        foreach ($p in (Get-Process | Where-Object { $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle -ne "" -and $_.Id -ne $excludePid })) {
            $r = New-Object DreamcraftUiaWin32+RECT
            [DreamcraftUiaWin32]::GetWindowRect($p.MainWindowHandle, [ref]$r) | Out-Null
            $w = [Math]::Max(0, $r.Right - $r.Left)
            $h = [Math]::Max(0, $r.Bottom - $r.Top)
            if ($w -lt 80 -or $h -lt 50) { continue }
            $items += @{
                pid = $p.Id
                processName = $p.ProcessName
                title = $p.MainWindowTitle
                hwnd = $p.MainWindowHandle.ToInt64()
                rect = @($r.Left, $r.Top, $w, $h)
            }
        }
        return @{ ok = $true; apps = $items }
    }

    $appQuery = [string]$req.app
    if (-not $appQuery) { return @{ ok = $false; error = "Missing app parameter" } }
    $proc = Find-TargetWindow $appQuery $excludePid
    if (-not $proc) { return @{ ok = $false; error = "Window not found for app: $appQuery" } }

    if ($op -eq "screenshot") {
        $outPath = [string]$req.outPath
        $dir = Split-Path -Parent $outPath
        if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
        $ok = [DreamcraftUiaWin32]::CaptureWindowPng($proc.MainWindowHandle, $outPath)
        return @{ ok = $ok; pid = $proc.Id; processName = $proc.ProcessName; title = $proc.MainWindowTitle; path = $outPath }
    }

    if ($op -eq "get_tree") {
        $maxNodes = if ($req.maxNodes) { [Math]::Min(180, [Math]::Max(10, [int]$req.maxNodes)) } else { 80 }
        $rootEl = [System.Windows.Automation.AutomationElement]::FromHandle($proc.MainWindowHandle)
        if (-not $rootEl) { return @{ ok = $false; error = "Failed to bind UIAutomation root" } }

        $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
        $queue = New-Object System.Collections.Queue
        $queue.Enqueue(@($rootEl, 0))
        $nodes = @()
        $script:LastElements = @{}
        $idx = 0

        while ($queue.Count -gt 0 -and $nodes.Count -lt $maxNodes) {
            $pair = $queue.Dequeue()
            $el = $pair[0]
            $depth = [int]$pair[1]
            if ($depth -gt 7) { continue }
            try {
                $cur = $el.Current
                $ct = $cur.ControlType.ProgrammaticName -replace '^ControlType\.', ''
                $name = [string]$cur.Name
                $aid = [string]$cur.AutomationId
                $rect = $cur.BoundingRectangle
                $isInteractive = $ct -in @('Button', 'Edit', 'MenuItem', 'TabItem', 'CheckBox', 'RadioButton', 'ComboBox', 'ListItem', 'TreeItem', 'Hyperlink', 'MenuBar', 'Slider', 'SplitButton')
                if ($isInteractive -or ($name -and $depth -le 3)) {
                    $idx += 1
                    $script:LastElements[$idx] = $el
                    $rectArr = if ([double]::IsInfinity($rect.Left) -or [double]::IsNaN($rect.Left)) { @(0,0,0,0) } else { @([int]$rect.Left, [int]$rect.Top, [int]$rect.Width, [int]$rect.Height) }
                    $nodes += @{
                        index = $idx
                        depth = $depth
                        type = $ct
                        name = $name
                        automationId = $aid
                        enabled = [bool]$cur.IsEnabled
                        rect = $rectArr
                    }
                }
                $child = $walker.GetFirstChild($el)
                $childBudget = 0
                while ($child -ne $null -and $childBudget -lt 45) {
                    $queue.Enqueue(@($child, $depth + 1))
                    $child = $walker.GetNextSibling($child)
                    $childBudget += 1
                }
            } catch {}
        }
        $lines = $nodes | ForEach-Object { ("  " * [Math]::Min(4, $_.depth)) + "[$($_.index)] $($_.type) ""$($_.name)"" ($($_.rect -join ','))" }
        return @{
            ok = $true
            pid = $proc.Id
            processName = $proc.ProcessName
            title = $proc.MainWindowTitle
            count = $nodes.Count
            nodes = $nodes
            treeText = ($lines -join "`n")
        }
    }

    if ($op -eq "click") {
        $elIdx = [int]$req.index
        if (-not $script:LastElements.ContainsKey($elIdx)) {
            return @{ ok = $false; error = "Element index $elIdx not cached; call get_tree first." }
        }
        $el = $script:LastElements[$elIdx]
        $pat = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) {
            $pat.Invoke()
            return @{ ok = $true; method = "InvokePattern"; index = $elIdx; name = $el.Current.Name }
        }
        if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pat)) {
            $pat.Toggle()
            return @{ ok = $true; method = "TogglePattern"; index = $elIdx; name = $el.Current.Name }
        }
        if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pat)) {
            $pat.Select()
            return @{ ok = $true; method = "SelectionItemPattern"; index = $elIdx; name = $el.Current.Name }
        }
        $rect = $el.Current.BoundingRectangle
        if (-not [double]::IsInfinity($rect.Left) -and $rect.Width -gt 0 -and $rect.Height -gt 0) {
            [DreamcraftUiaWin32]::SetForegroundWindow($proc.MainWindowHandle) | Out-Null
            Start-Sleep -Milliseconds 90
            $cx = [int]($rect.Left + $rect.Width / 2)
            $cy = [int]($rect.Top + $rect.Height / 2)
            [DreamcraftUiaWin32]::LeftClick($cx, $cy)
            return @{ ok = $true; method = "MouseClick"; index = $elIdx; point = @($cx, $cy); name = $el.Current.Name }
        }
        return @{ ok = $false; error = "Element $elIdx has no clickable bounds or invoke pattern." }
    }

    if ($op -eq "type") {
        $elIdx = [int]$req.index
        $txt = [string]$req.text
        if (-not $script:LastElements.ContainsKey($elIdx)) {
            return @{ ok = $false; error = "Element index $elIdx not cached; call get_tree first." }
        }
        $el = $script:LastElements[$elIdx]
        $pat = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pat)) {
            $pat.SetValue($txt)
            return @{ ok = $true; method = "ValuePattern"; index = $elIdx; chars = $txt.Length }
        }
        try {
            $el.SetFocus()
            Start-Sleep -Milliseconds 60
            [System.Windows.Forms.SendKeys]::SendWait($txt)
            return @{ ok = $true; method = "SendKeys"; index = $elIdx; chars = $txt.Length }
        } catch {
            return @{ ok = $false; error = "Failed to type into element $elIdx : $($_.Exception.Message)" }
        }
    }

    return @{ ok = $false; error = "Unsupported op: $op" }
}

if ($Serve) {
    while ($true) {
        $line = [Console]::In.ReadLine()
        if ($null -eq $line) { break }
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        try {
            $req = $line | ConvertFrom-Json
            $res = Handle-Request $req
        } catch {
            $res = @{ ok = $false; error = $_.Exception.Message }
        }
        [Console]::Out.WriteLine(($res | ConvertTo-Json -Compress -Depth 6))
        [Console]::Out.Flush()
    }
}
"""


class WindowsUiaController:
    """Persistent Windows UIAutomation sidecar (Orca native/computer-use-windows pattern)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._script_path = APP_DATA_DIR / "uia_runtime.ps1"

    def _ensure_started(self) -> subprocess.Popen:
        if os.name != "nt":
            raise RuntimeError("Windows UIAutomation desktop controller is only supported on Windows.")
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._script_path.write_text(_UIA_PS1_SCRIPT, encoding="utf-8")
        self._proc = subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(self._script_path),
                "-Serve",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return self._proc

    def _call_sync(self, payload: dict[str, Any], timeout: float = 20.0) -> dict[str, Any]:
        payload = {**payload, "excludePid": os.getpid()}
        with self._lock:
            for attempt in range(2):
                proc = self._ensure_started()
                assert proc.stdin is not None and proc.stdout is not None
                try:
                    proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                    proc.stdin.flush()
                    box: list[str] = []
                    done_ev = threading.Event()

                    def _reader() -> None:
                        try:
                            box.append(proc.stdout.readline())
                        except Exception:
                            pass
                        finally:
                            done_ev.set()

                    threading.Thread(target=_reader, daemon=True, name="GAS-UIA-Read").start()
                    if not done_ev.wait(timeout=timeout):
                        raise TimeoutError(f"UIA sidecar timed out after {timeout}s")
                    line = box[0] if box else ""
                    if not line:
                        raise RuntimeError("UIA sidecar terminated unexpectedly")
                    return json.loads(line)
                except Exception as exc:
                    self.close()
                    if attempt == 1:
                        return {"ok": False, "error": str(exc)}
        return {"ok": False, "error": "UIA sidecar call failed"}

    async def list_apps(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._call_sync, {"op": "list_apps"})

    async def get_tree(self, app: str, *, max_nodes: int = 80) -> dict[str, Any]:
        return await asyncio.to_thread(self._call_sync, {"op": "get_tree", "app": app, "maxNodes": int(max_nodes)})

    async def click(self, app: str, index: int) -> dict[str, Any]:
        return await asyncio.to_thread(self._call_sync, {"op": "click", "app": app, "index": int(index)})

    async def type_text(self, app: str, index: int, text: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._call_sync, {"op": "type", "app": app, "index": int(index), "text": text})

    async def screenshot(self, app: str, *, out_path: Path | None = None, project_id: str = "desktop") -> dict[str, Any]:
        target = out_path or (SNAPSHOTS_DIR / project_id / f"uia_{uuid.uuid4().hex[:10]}.png")
        return await asyncio.to_thread(self._call_sync, {"op": "screenshot", "app": app, "outPath": str(target)})

    def close(self) -> None:
        if self._proc is not None:
            proc = self._proc
            self._proc = None
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
