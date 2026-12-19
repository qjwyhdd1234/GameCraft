"""Live Tuning & Quick-Peek Engine for Dreamcraft Studio.

Provides zero-token, low-latency inspection and real-time parameter tweaking across:
  1. Gameplay & System Config files (`*Config*.luau`, `*Tuning*.luau`, `*Theme*.luau`, `*.json`)
     with surgical line-preserving write-back AND simultaneous `ReplicatedStorage.LiveTuning`
     Attribute hot-sync into live Roblox Studio.
  2. Live Studio Lighting / Atmosphere / Bloom / ColorCorrection sliders + time-of-day presets.
  3. Live Studio 3D Model/Part transform, uniform scale (`ScaleTo`), color, transparency & snap-to-ground.
  4. Live Studio UI (`StarterGui`) visibility, UIScale & panel transparency tweaks.
  5. Ephemeral quick-frame preview capture (fast JPEG/PNG preview without polluting snapshot strip).
"""

from __future__ import annotations

import base64
import io
import json
import math
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from PIL import Image

_TUNING_WRITE_LOCK = threading.RLock()

from ..config import APP_DATA_DIR

QUICK_FRAMES_DIR = APP_DATA_DIR / "tmp_live_frames"
PROGRESS_FRAMES_DIR = APP_DATA_DIR / "progress_frames"

# Match Luau assignments like:
#   Config.SeedCost = 15 -- comment
#   local WALK_SPEED = 24
#   gravity = 196.2, -- comment
_LUAU_NUM_RE = re.compile(
    r"^(?P<indent>\s*)(?P<prefix>(?:local\s+)?(?:[A-Za-z_][A-Za-z0-9_]*\.)?)(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?P<val>-?\d+(?:\.\d+)?)(?P<trail>\s*,?)(?P<comment>\s*--.*)?$"
)
_LUAU_BOOL_RE = re.compile(
    r"^(?P<indent>\s*)(?P<prefix>(?:local\s+)?(?:[A-Za-z_][A-Za-z0-9_]*\.)?)(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?P<val>true|false)(?P<trail>\s*,?)(?P<comment>\s*--.*)?$"
)
_LUAU_COLOR_RE = re.compile(
    r"^(?P<indent>\s*)(?P<prefix>(?:local\s+)?(?:[A-Za-z_][A-Za-z0-9_]*\.)?)(?P<key>[A-Za-z_][A-Za-z0-9_]*)\s*=\s*Color3\.fromRGB\(\s*(?P<r>\d{1,3})\s*,\s*(?P<g>\d{1,3})\s*,\s*(?P<b>\d{1,3})\s*\)(?P<trail>\s*,?)(?P<comment>\s*--.*)?$"
)

_CONFIG_NAME_RE = re.compile(r"(config|tuning|setting|balance|theme|constant|param|stat|economy|combat|daynight|camera|movement|physics|vfx|audio)", re.IGNORECASE)
_SKIP_DIRS = {".git", "node_modules", "__pycache__", "dist", "dist_local", ".tmp", "venv", ".venv", "build"}


def _rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, int(r))):02x}{max(0, min(255, int(g))):02x}{max(0, min(255, int(b))):02x}"


def _hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    s = str(hex_str or "#ffffff").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return (255, 255, 255)
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except Exception:
        return (255, 255, 255)


def _infer_numeric_bounds(key: str, val: float, is_int: bool) -> tuple[float, float, float]:
    kl = key.lower()
    if any(k in kl for k in ("hour", "clocktime")):
        return (0.0, 24.0, 0.25)
    if any(k in kl for k in ("alpha", "opacity", "transparency", "density", "ratio", "chance", "rate", "weight")) and 0.0 <= val <= 1.0:
        return (0.0, 1.0, 0.02)
    if any(k in kl for k in ("scale", "mult", "multiplier", "factor")) and 0.0 < val <= 5.0:
        return (0.1, max(3.0, round(val * 3.0, 2)), 0.05)
    if any(k in kl for k in ("fov", "angle", "deg")):
        return (10.0, 120.0, 1.0)
    if val == 0:
        return (-10.0, 50.0, 1.0 if is_int else 0.1)
    if val < 0:
        span = max(abs(val) * 3.0, 2.0)
        step = 1.0 if is_int else round(span / 100.0, 3)
        return (round(-span, 3), round(span, 3), max(0.01, step))
    if is_int:
        hi = max(10, int(math.ceil(val * 3.0)))
        step = 1.0 if hi <= 100 else (5.0 if hi <= 500 else (10.0 if hi <= 2000 else 50.0))
        return (0.0, float(hi), step)
    hi = max(1.0, round(val * 3.0, 3))
    step = 0.01 if hi <= 2.0 else (0.05 if hi <= 10.0 else (0.1 if hi <= 50.0 else 0.5))
    return (0.0, hi, step)


def _infer_category(rel_path: str, key: str) -> str:
    low = f"{rel_path} {key}".lower()
    if any(w in low for w in ("daynight", "light", "sun", "sky", "fog", "atmo", "bloom", "shadow", "hour")):
        return "lighting"
    if any(w in low for w in ("ui", "hud", "theme", "font", "color", "panel", "button", "corner")):
        return "ui"
    if any(w in low for w in ("vfx", "particle", "trail", "shake", "anim", "expression", "softbody", "jelly", "water", "fx")):
        return "vfx_anim"
    if any(w in low for w in ("scale", "size", "height", "radius", "sink", "offset", "model", "body")):
        return "model_scale"
    return "gameplay"


def parse_luau_config_file(path: Path, rel_path: str) -> dict[str, Any]:
    """Parse tunable scalar/bool/Color3 parameters from a Luau config file."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return {"path": rel_path, "name": path.stem, "params": []}

    params: list[dict[str, Any]] = []
    lines = text.splitlines()
    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("--") or stripped.startswith("return "):
            continue
        # Skip function declarations or nested huge array literals
        if "function(" in stripped or "function " in stripped:
            continue

        m_col = _LUAU_COLOR_RE.match(line)
        if m_col:
            key = m_col.group("key")
            r, g, b = int(m_col.group("r")), int(m_col.group("g")), int(m_col.group("b"))
            cmt = (m_col.group("comment") or "").lstrip().lstrip("-").strip()
            params.append(
                {
                    "id": f"{rel_path}:{idx}:{key}",
                    "file": rel_path,
                    "configName": path.stem,
                    "line": idx,
                    "key": key,
                    "label": cmt[:44] if cmt else key,
                    "comment": cmt,
                    "type": "color",
                    "value": _rgb_to_hex(r, g, b),
                    "rgb": [r, g, b],
                    "category": _infer_category(rel_path, key),
                }
            )
            continue

        m_bool = _LUAU_BOOL_RE.match(line)
        if m_bool:
            key = m_bool.group("key")
            val = m_bool.group("val") == "true"
            cmt = (m_bool.group("comment") or "").lstrip().lstrip("-").strip()
            params.append(
                {
                    "id": f"{rel_path}:{idx}:{key}",
                    "file": rel_path,
                    "configName": path.stem,
                    "line": idx,
                    "key": key,
                    "label": cmt[:44] if cmt else key,
                    "comment": cmt,
                    "type": "boolean",
                    "value": val,
                    "category": _infer_category(rel_path, key),
                }
            )
            continue

        m_num = _LUAU_NUM_RE.match(line)
        if m_num:
            key = m_num.group("key")
            raw_v = m_num.group("val")
            is_int = "." not in raw_v
            val = int(raw_v) if is_int else float(raw_v)
            lo, hi, step = _infer_numeric_bounds(key, float(val), is_int)
            cmt = (m_num.group("comment") or "").lstrip().lstrip("-").strip()
            params.append(
                {
                    "id": f"{rel_path}:{idx}:{key}",
                    "file": rel_path,
                    "configName": path.stem,
                    "line": idx,
                    "key": key,
                    "label": cmt[:44] if cmt else key,
                    "comment": cmt,
                    "type": "number",
                    "isInt": is_int,
                    "value": val,
                    "min": lo,
                    "max": hi,
                    "step": step,
                    "category": _infer_category(rel_path, key),
                }
            )

    return {
        "path": rel_path,
        "name": path.stem,
        "paramCount": len(params),
        "params": params[:80],
    }


def scan_project_configs(project_root: Path, max_files: int = 24) -> list[dict[str, Any]]:
    """Discover tunable Luau/JSON configuration files inside a game project."""
    root = project_root.resolve()
    candidates: list[tuple[int, Path, str]] = []
    search_roots = [root / "src", root / "Configs", root / "config", root]
    seen: set[Path] = set()

    for base in search_roots:
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for fn in filenames:
                p = Path(dirpath) / fn
                if p in seen:
                    continue
                ext = p.suffix.lower()
                if ext not in (".luau", ".lua"):
                    continue
                try:
                    rel = p.relative_to(root).as_posix()
                except Exception:
                    continue
                # Prioritize explicit *Config* / *Tuning* / *Theme* files
                priority = 0 if _CONFIG_NAME_RE.search(p.stem) else 2
                if "configs/" in rel.lower() or "replicatedstorage/" in rel.lower():
                    priority = max(0, priority - 1)
                if priority > 1:
                    continue
                try:
                    if p.stat().st_size > 120_000:
                        continue
                except Exception:
                    continue
                seen.add(p)
                candidates.append((priority, p, rel))
        if len(candidates) >= max_files * 2:
            break

    candidates.sort(key=lambda t: (t[0], t[2].lower()))
    results: list[dict[str, Any]] = []
    for _, p, rel in candidates:
        parsed = parse_luau_config_file(p, rel)
        if parsed["paramCount"] > 0:
            results.append(parsed)
        if len(results) >= max_files:
            break
    return results


def patch_luau_config_param(
    project_root: Path,
    rel_path: str,
    line_no: int,
    key: str,
    value: Any,
    param_type: str = "number",
) -> dict[str, Any]:
    """Surgically update a single tunable parameter on its exact line, preserving formatting & comments."""
    root = project_root.resolve()
    target = (root / rel_path).resolve()
    if root not in target.parents and target != root:
        raise ValueError("Path escapes project root")
    if not target.is_file():
        raise FileNotFoundError(f"Config file not found: {rel_path}")

    raw = target.read_bytes()
    newline = "\r\n" if b"\r\n" in raw else "\n"
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if line_no < 1 or line_no > len(lines):
        raise ValueError(f"Line {line_no} out of range for {rel_path}")

    idx = line_no - 1
    orig_line = lines[idx]

    # If line shifted slightly due to earlier edits, search ±6 lines for the exact key
    def _match_for_type(ln: str):
        if param_type == "boolean":
            return _LUAU_BOOL_RE.match(ln)
        if param_type == "color":
            return _LUAU_COLOR_RE.match(ln)
        return _LUAU_NUM_RE.match(ln)

    m = _match_for_type(orig_line)
    if not m or m.group("key") != key:
        found_idx = None
        for delta in range(-6, 7):
            j = idx + delta
            if 0 <= j < len(lines):
                mj = _match_for_type(lines[j])
                if mj and mj.group("key") == key:
                    found_idx = j
                    m = mj
                    break
        if found_idx is None or m is None:
            raise ValueError(f"Could not match tunable parameter `{key}` near line {line_no} in {rel_path}")
        idx = found_idx
        orig_line = lines[idx]

    indent = m.group("indent")
    prefix = m.group("prefix")
    trail = m.group("trail") or ""
    comment = m.group("comment") or ""

    if param_type == "boolean":
        bval = bool(value) if isinstance(value, bool) else str(value).strip().lower() in ("true", "1", "yes")
        formatted_val = "true" if bval else "false"
        old_val: Any = m.group("val") == "true"
        new_val: Any = bval
    elif param_type == "color":
        r, g, b = _hex_to_rgb(str(value))
        formatted_val = f"Color3.fromRGB({r}, {g}, {b})"
        old_val = _rgb_to_hex(int(m.group("r")), int(m.group("g")), int(m.group("b")))
        new_val = _rgb_to_hex(r, g, b)
    else:
        fval = float(value)
        if not math.isfinite(fval):
            raise ValueError(f"Non-finite numeric value: {value}")
        was_int = "." not in m.group("val")
        if was_int and abs(fval - round(fval)) < 1e-6:
            formatted_val = str(int(round(fval)))
            new_val = int(round(fval))
        else:
            formatted_val = f"{fval:.4f}".rstrip("0").rstrip(".")
            if formatted_val in ("", "-0"):
                formatted_val = "0"
            new_val = float(formatted_val)
        old_val = int(m.group("val")) if was_int else float(m.group("val"))

    new_line = f"{indent}{prefix}{key} = {formatted_val}{trail}{comment}"
    lines[idx] = new_line
    out_text = newline.join(lines) + (newline if text.endswith(("\n", "\r\n")) else "")
    with _TUNING_WRITE_LOCK:
        tmp_f = target.with_name(f".{target.name}.{uuid.uuid4().hex[:6]}.tmp")
        tmp_f.write_bytes(out_text.encode("utf-8"))
        tmp_f.replace(target)
    return {
        "ok": True,
        "file": rel_path,
        "line": idx + 1,
        "key": key,
        "oldValue": old_val,
        "newValue": new_val,
        "newLine": new_line,
    }


def build_live_tuning_attr_luau(config_name: str, key: str, value: Any, param_type: str = "number") -> str:
    """Sync a single config tweak to ReplicatedStorage.LiveTuning Attribute in Studio (0-restart hot-tuning!)."""
    attr_name = re.sub(r"[^A-Za-z0-9_]", "_", f"{config_name}_{key}")[:64]
    short_attr = re.sub(r"[^A-Za-z0-9_]", "_", key)[:64]
    if param_type == "boolean":
        lua_val = "true" if bool(value) else "false"
    elif param_type == "color":
        r, g, b = _hex_to_rgb(str(value))
        lua_val = f"Color3.fromRGB({r}, {g}, {b})"
    else:
        fval = float(value)
        if not math.isfinite(fval):
            raise ValueError(f"Non-finite numeric value: {value}")
        lua_val = f"{fval:.6g}"

    return f"""
local HttpService = game:GetService("HttpService")
local RS = game:GetService("ReplicatedStorage")
local folder = RS:FindFirstChild("LiveTuning")
if not folder then
    folder = Instance.new("Folder")
    folder.Name = "LiveTuning"
    folder.Parent = RS
end
folder:SetAttribute({json.dumps(attr_name, ensure_ascii=False)}, {lua_val})
folder:SetAttribute({json.dumps(short_attr, ensure_ascii=False)}, {lua_val})
return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, attr = {json.dumps(attr_name, ensure_ascii=False)}, shortAttr = {json.dumps(short_attr, ensure_ascii=False)}}}) .. "@@END_GAS_JSON@@"
"""


# =============================================================================
# LIVE STUDIO LIGHTING / ATMOSPHERE / POST-FX TUNER
# =============================================================================

TIME_OF_DAY_PRESETS: dict[str, dict[str, Any]] = {
    "dawn": {
        "label": "清晨 06:30",
        "clockTime": 6.5,
        "brightness": 1.35,
        "exposure": -0.05,
        "ambient": "#6a6e8c",
        "outdoorAmbient": "#848ca8",
        "atmoDensity": 0.34,
        "atmoHaze": 2.2,
        "atmoGlare": 0.14,
        "bloomIntensity": 0.12,
    },
    "noon": {
        "label": "晴朗正午 12:00",
        "clockTime": 12.0,
        "brightness": 2.2,
        "exposure": -0.1,
        "ambient": "#5a6a84",
        "outdoorAmbient": "#7e94ad",
        "atmoDensity": 0.28,
        "atmoHaze": 1.6,
        "atmoGlare": 0.08,
        "bloomIntensity": 0.10,
    },
    "golden": {
        "label": "黄金时刻 17:15",
        "clockTime": 17.25,
        "brightness": 1.65,
        "exposure": -0.05,
        "ambient": "#7a6672",
        "outdoorAmbient": "#c49a7c",
        "atmoDensity": 0.36,
        "atmoHaze": 2.5,
        "atmoGlare": 0.24,
        "bloomIntensity": 0.18,
    },
    "sunset": {
        "label": "晚霞黄昏 18:20",
        "clockTime": 18.35,
        "brightness": 1.12,
        "exposure": -0.08,
        "ambient": "#625672",
        "outdoorAmbient": "#867288",
        "atmoDensity": 0.40,
        "atmoHaze": 2.8,
        "atmoGlare": 0.20,
        "bloomIntensity": 0.16,
    },
    "night": {
        "label": "星夜蓝调 21:30",
        "clockTime": 21.5,
        "brightness": 0.62,
        "exposure": -0.08,
        "ambient": "#323a5c",
        "outdoorAmbient": "#465078",
        "atmoDensity": 0.44,
        "atmoHaze": 2.6,
        "atmoGlare": 0.04,
        "bloomIntensity": 0.22,
    },
}

READ_LIGHTING_LUAU = r"""
local HttpService = game:GetService("HttpService")
local Lighting = game:GetService("Lighting")
local function colHex(c)
    if not c then return "#ffffff" end
    return string.format("#%02x%02x%02x", math.clamp(math.floor(c.R * 255 + 0.5), 0, 255), math.clamp(math.floor(c.G * 255 + 0.5), 0, 255), math.clamp(math.floor(c.B * 255 + 0.5), 0, 255))
end
local atmo = Lighting:FindFirstChildOfClass("Atmosphere")
local bloom = Lighting:FindFirstChildOfClass("BloomEffect")
local cc = Lighting:FindFirstChildOfClass("ColorCorrectionEffect")
return "@@GAS_JSON@@" .. HttpService:JSONEncode({
    ok = true,
    clockTime = math.floor(Lighting.ClockTime * 100) / 100,
    brightness = math.floor(Lighting.Brightness * 100) / 100,
    exposure = math.floor(Lighting.ExposureCompensation * 100) / 100,
    geographicLatitude = math.floor(Lighting.GeographicLatitude * 10) / 10,
    globalShadows = Lighting.GlobalShadows,
    ambient = colHex(Lighting.Ambient),
    outdoorAmbient = colHex(Lighting.OutdoorAmbient),
    hasAtmosphere = atmo ~= nil,
    atmoDensity = atmo and (math.floor(atmo.Density * 1000) / 1000) or 0.3,
    atmoOffset = atmo and (math.floor(atmo.Offset * 1000) / 1000) or 0.15,
    atmoHaze = atmo and (math.floor(atmo.Haze * 100) / 100) or 2.0,
    atmoGlare = atmo and (math.floor(atmo.Glare * 100) / 100) or 0.1,
    atmoColor = atmo and colHex(atmo.Color) or "#c8dcf0",
    hasBloom = bloom ~= nil,
    bloomIntensity = bloom and (math.floor(bloom.Intensity * 100) / 100) or 0.12,
    bloomThreshold = bloom and (math.floor(bloom.Threshold * 100) / 100) or 1.2,
    hasColorCorrection = cc ~= nil,
    ccSaturation = cc and (math.floor(cc.Saturation * 100) / 100) or 0.0,
    ccContrast = cc and (math.floor(cc.Contrast * 100) / 100) or 0.0,
    ccBrightness = cc and (math.floor(cc.Brightness * 100) / 100) or 0.0,
}) .. "@@END_GAS_JSON@@"
"""


def build_apply_lighting_luau(patch: dict[str, Any]) -> str:
    """Apply live Lighting / Atmosphere / Bloom / ColorCorrection parameters in Studio."""
    lines = [
        'local HttpService = game:GetService("HttpService")',
        'local Lighting = game:GetService("Lighting")',
    ]

    def _c3(hex_s: str) -> str:
        r, g, b = _hex_to_rgb(hex_s)
        return f"Color3.fromRGB({r}, {g}, {b})"

    if "clockTime" in patch:
        lines.append(f"Lighting.ClockTime = {max(0.0, min(24.0, float(patch['clockTime']))):.3f}")
    if "brightness" in patch:
        lines.append(f"Lighting.Brightness = {max(0.0, min(10.0, float(patch['brightness']))):.3f}")
    if "exposure" in patch:
        lines.append(f"Lighting.ExposureCompensation = {max(-3.0, min(3.0, float(patch['exposure']))):.3f}")
    if "geographicLatitude" in patch:
        lines.append(f"Lighting.GeographicLatitude = {max(-90.0, min(90.0, float(patch['geographicLatitude']))):.2f}")
    if "globalShadows" in patch:
        lines.append(f"Lighting.GlobalShadows = {'true' if bool(patch['globalShadows']) else 'false'}")
    if "ambient" in patch:
        lines.append(f"Lighting.Ambient = {_c3(str(patch['ambient']))}")
    if "outdoorAmbient" in patch:
        lines.append(f"Lighting.OutdoorAmbient = {_c3(str(patch['outdoorAmbient']))}")

    if any(k in patch for k in ("atmoDensity", "atmoOffset", "atmoHaze", "atmoGlare", "atmoColor")):
        lines.append('local atmo = Lighting:FindFirstChildOfClass("Atmosphere")')
        lines.append('if not atmo then atmo = Instance.new("Atmosphere"); atmo.Parent = Lighting end')
        if "atmoDensity" in patch:
            lines.append(f"atmo.Density = {max(0.0, min(1.0, float(patch['atmoDensity']))):.4f}")
        if "atmoOffset" in patch:
            lines.append(f"atmo.Offset = {max(0.0, min(1.0, float(patch['atmoOffset']))):.4f}")
        if "atmoHaze" in patch:
            lines.append(f"atmo.Haze = {max(0.0, min(10.0, float(patch['atmoHaze']))):.3f}")
        if "atmoGlare" in patch:
            lines.append(f"atmo.Glare = {max(0.0, min(10.0, float(patch['atmoGlare']))):.3f}")
        if "atmoColor" in patch:
            lines.append(f"atmo.Color = {_c3(str(patch['atmoColor']))}")

    if any(k in patch for k in ("bloomIntensity", "bloomThreshold")):
        lines.append('local bloom = Lighting:FindFirstChildOfClass("BloomEffect")')
        lines.append('if not bloom then bloom = Instance.new("BloomEffect"); bloom.Parent = Lighting end')
        if "bloomIntensity" in patch:
            lines.append(f"bloom.Intensity = {max(0.0, min(4.0, float(patch['bloomIntensity']))):.3f}")
        if "bloomThreshold" in patch:
            lines.append(f"bloom.Threshold = {max(0.1, min(4.0, float(patch['bloomThreshold']))):.3f}")

    if any(k in patch for k in ("ccSaturation", "ccContrast", "ccBrightness")):
        lines.append('local cc = Lighting:FindFirstChildOfClass("ColorCorrectionEffect")')
        lines.append('if not cc then cc = Instance.new("ColorCorrectionEffect"); cc.Parent = Lighting end')
        if "ccSaturation" in patch:
            lines.append(f"cc.Saturation = {max(-1.0, min(1.0, float(patch['ccSaturation']))):.3f}")
        if "ccContrast" in patch:
            lines.append(f"cc.Contrast = {max(-1.0, min(1.0, float(patch['ccContrast']))):.3f}")
        if "ccBrightness" in patch:
            lines.append(f"cc.Brightness = {max(-1.0, min(1.0, float(patch['ccBrightness']))):.3f}")

    lines.append('return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = true}) .. "@@END_GAS_JSON@@"')
    return "\n".join(lines)


# =============================================================================
# LIVE STUDIO 3D OBJECT / MODEL TUNER
# =============================================================================

def build_list_studio_objects_luau(
    query: str = "",
    target_path: str = "",
    limit: int = 36,
    target_object_id: str = "",
    assign_ids: bool = False,
) -> str:
    """List nearby/matching Models & BaseParts in Workspace (or inspect by GameCraftObjectId / target_path)."""
    return f"""
local HttpService = game:GetService("HttpService")
local ws = workspace
local cam = ws.CurrentCamera
local camPos = cam and cam.CFrame.Position or Vector3.new(0, 50, 0)
local q = string.lower({json.dumps(query or "", ensure_ascii=False)})
local targetPath = {json.dumps(target_path or "", ensure_ascii=False)}
local targetObjectId = {json.dumps(target_object_id or "", ensure_ascii=False)}
local assignIds = {"true" if assign_ids else "false"}
local maxOut = {int(max(1, min(120, limit)))}

local function colHex(c)
    if not c then return "#cccccc" end
    return string.format("#%02x%02x%02x", math.clamp(math.floor(c.R * 255 + 0.5), 0, 255), math.clamp(math.floor(c.G * 255 + 0.5), 0, 255), math.clamp(math.floor(c.B * 255 + 0.5), 0, 255))
end

local function findPrimaryLight(inst)
    if inst:IsA("Light") then return inst end
    for _, ch in ipairs(inst:GetChildren()) do
        if ch:IsA("Light") then return ch end
    end
    for _, d in ipairs(inst:GetDescendants()) do
        if d:IsA("Light") then return d end
    end
    return nil
end

local function readLightInfo(inst)
    local lt = findPrimaryLight(inst)
    if not lt then return nil end
    local okR, rng = pcall(function() return lt.Range end)
    local okS, sh = pcall(function() return lt.Shadows end)
    return {{
        className = lt.ClassName,
        path = lt:GetFullName(),
        color = colHex(lt.Color),
        brightness = math.floor(lt.Brightness * 1000 + 0.5) / 1000,
        range = okR and (math.floor(rng * 100 + 0.5) / 100) or 16.0,
        enabled = lt.Enabled == true,
        shadows = okS and (sh == true) or false,
    }}
end

local function ensureObjectId(inst)
    local oid = inst:GetAttribute("GameCraftObjectId")
    if type(oid) == "string" and oid ~= "" then return oid end
    if assignIds and targetPath ~= "" and inst:GetFullName() == targetPath then
        local nid = "gc_obj_" .. string.sub(string.gsub(HttpService:GenerateGUID(false), "-", ""), 1, 12)
        if pcall(function() inst:SetAttribute("GameCraftObjectId", nid) end) then return nid end
    end
    return ""
end

local function summarizeInst(inst)
    local cf, sz, colorHex, trans, matName, scaleVal, partCount
    if inst:IsA("Model") then
        local ok, bcf, bsz = pcall(function() return inst:GetBoundingBox() end)
        if not ok or bsz.Magnitude < 0.2 or bsz.X > 450 or bsz.Z > 450 then return nil end
        cf, sz = bcf, bsz
        local okS, sc = pcall(function() return inst:GetScale() end)
        scaleVal = okS and (math.floor(sc * 1000) / 1000) or 1.0
        partCount = 0
        for _, d in ipairs(inst:GetDescendants()) do
            if d:IsA("BasePart") and not d:IsA("Terrain") then
                partCount += 1
                if not colorHex then
                    colorHex = colHex(d.Color)
                    trans = math.floor(d.Transparency * 100) / 100
                    matName = d.Material.Name
                end
            end
        end
        if partCount == 0 then return nil end
    elseif inst:IsA("BasePart") and not inst:IsA("Terrain") then
        if inst.Size.Magnitude < 0.2 or inst.Size.X > 450 or inst.Size.Z > 450 then return nil end
        cf, sz = inst.CFrame, inst.Size
        colorHex = colHex(inst.Color)
        trans = math.floor(inst.Transparency * 100) / 100
        matName = inst.Material.Name
        scaleVal = 1.0
        partCount = 1
    else
        return nil
    end
    local rx, ry, rz = cf:ToOrientation()
    local vpOut = nil
    if cam then
        local okV, vp, onScreen = pcall(function() return cam:WorldToViewportPoint(cf.Position) end)
        if okV and typeof(vp) == "Vector3" then
            local vs = cam.ViewportSize
            local u = (vs and vs.X > 0) and (vp.X / vs.X) or vp.X
            local v = (vs and vs.Y > 0) and (vp.Y / vs.Y) or vp.Y
            vpOut = {{math.floor(u * 10000) / 10000, math.floor(v * 10000) / 10000, onScreen == true}}
        end
    end
    return {{
        name = inst.Name,
        path = inst:GetFullName(),
        objectId = ensureObjectId(inst),
        className = inst.ClassName,
        pos = {{math.floor(cf.Position.X*100)/100, math.floor(cf.Position.Y*100)/100, math.floor(cf.Position.Z*100)/100}},
        size = {{math.floor(sz.X*100)/100, math.floor(sz.Y*100)/100, math.floor(sz.Z*100)/100}},
        rotDeg = {{math.floor(math.deg(rx)*10)/10, math.floor(math.deg(ry)*10)/10, math.floor(math.deg(rz)*10)/10}},
        scale = scaleVal,
        color = colorHex or "#cccccc",
        transparency = trans or 0.0,
        material = matName or "SmoothPlastic",
        partCount = partCount,
        dist = math.floor((cf.Position - camPos).Magnitude * 10) / 10,
        viewport = vpOut,
        light = readLightInfo(inst),
    }}
end

local function findByObjectId(oid)
    if not oid or oid == "" then return nil end
    local match = nil
    for _, d in ipairs(ws:GetDescendants()) do
        if (d:IsA("Model") or d:IsA("BasePart")) and d:GetAttribute("GameCraftObjectId") == oid then
            if match then return nil end
            match = d
        end
    end
    return match
end

local function findByPath(pstr)
    local match = nil
    for _, inst in ipairs(ws:GetDescendants()) do
        if inst:GetFullName() == pstr then
            if match then return nil end
            match = inst
        end
    end
    return match
end

local focused = nil
if targetObjectId ~= "" then
    local ti = findByObjectId(targetObjectId)
    if ti then focused = summarizeInst(ti) end
elseif targetPath ~= "" then
    local ti = findByPath(targetPath)
    if ti then focused = summarizeInst(ti) end
end

local items = {{}}
local function scan(parent, depth)
    for _, ch in ipairs(parent:GetChildren()) do
        if ch:IsA("Terrain") or ch:IsA("Camera") or ch.Name == "__GAS_ISOLATE_STAGE__" then
            -- skip
        elseif ch:IsA("Model") or ch:IsA("BasePart") then
            if q == "" or string.find(string.lower(ch.Name), q, 1, true) or string.find(string.lower(ch:GetFullName()), q, 1, true) then
                local s = summarizeInst(ch)
                if s then table.insert(items, s) end
            end
            if ch:IsA("Model") and depth < 4 then
                scan(ch, depth + 1)
            end
        elseif ch:IsA("Folder") and depth < 4 then
            scan(ch, depth + 1)
        end
    end
end
if targetObjectId == "" and not assignIds then
    scan(ws, 0)
end
table.sort(items, function(a, b) return a.dist < b.dist end)
local trimmed = {{}}
for i = 1, math.min(#items, maxOut) do
    table.insert(trimmed, items[i])
end
return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, focused = focused, objects = trimmed, truncated = #items > maxOut}}) .. "@@END_GAS_JSON@@"
"""


def build_apply_studio_object_luau(
    target_path: str,
    patch: dict[str, Any],
    target_object_id: str = "",
    expected: dict[str, Any] | None = None,
) -> str:
    """Apply real-time transform/scale/color/transparency/light/snap-to-ground to a Workspace Model or BasePart."""
    return f"""
local HttpService = game:GetService("HttpService")
local ws = workspace
local targetPath = {json.dumps(target_path or "", ensure_ascii=False)}
local targetObjectId = {json.dumps(target_object_id or "", ensure_ascii=False)}

local function findByObjectId(oid)
    if not oid or oid == "" then return nil end
    local match = nil
    for _, d in ipairs(ws:GetDescendants()) do
        if (d:IsA("Model") or d:IsA("BasePart")) and d:GetAttribute("GameCraftObjectId") == oid then
            if match then return nil end
            match = d
        end
    end
    return match
end

local function findByPath(pstr)
    if not pstr or pstr == "" then return nil end
    local cur = game
    for seg in string.gmatch(pstr, "[^%.]+") do
        if seg == "Workspace" and cur == game then cur = ws else cur = cur:FindFirstChild(seg) end
        if not cur then return nil end
    end
    return cur
end

local inst = nil
if targetObjectId ~= "" then
    inst = findByObjectId(targetObjectId)
    if not inst then
        return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = false, error = "ObjectId not found: " .. targetObjectId}}) .. "@@END_GAS_JSON@@"
    end
else
    inst = findByPath(targetPath)
    if not inst then
        return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = false, error = "Object not found: " .. targetPath}}) .. "@@END_GAS_JSON@@"
    end
end
local patch = HttpService:JSONDecode({json.dumps(json.dumps(patch))})
local expected = HttpService:JSONDecode({json.dumps(json.dumps(expected or {}))})
-- Compare immediately before applying so a Studio edit during the round trip wins.
if next(expected) then
    local light = inst:FindFirstChildWhichIsA("Light") or inst:FindFirstChildWhichIsA("Light", true)
    local live = {{}}
    if light then
        live.lightColor = "#" .. string.lower(light.Color:ToHex())
        live.lightBrightness = math.round(light.Brightness * 1000) / 1000
        live.lightRange = math.round(light.Range * 100) / 100
        live.lightEnabled = light.Enabled
        live.lightShadows = light.Shadows
    end
    for k,v in pairs(expected) do
        if live[k] ~= v then
            return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok=false,error="conflict",field=k}}) .. "@@END_GAS_JSON@@"
        end
    end
end

if patch.scale ~= nil then
    local sc = math.clamp(tonumber(patch.scale) or 1.0, 0.1, 8.0)
    if inst:IsA("Model") then
        pcall(function() inst:ScaleTo(sc) end)
    elseif inst:IsA("BasePart") then
        local baseSz = inst:GetAttribute("_GAS_BaseSize")
        if typeof(baseSz) ~= "Vector3" then
            inst:SetAttribute("_GAS_BaseSize", inst.Size)
            baseSz = inst.Size
        end
        inst.Size = baseSz * sc
    end
end

if type(patch.pos) == "table" and #patch.pos == 3 then
    local np = Vector3.new(tonumber(patch.pos[1]) or 0, tonumber(patch.pos[2]) or 0, tonumber(patch.pos[3]) or 0)
    if inst:IsA("Model") then
        local piv = inst:GetPivot()
        local okB, bcf, _ = pcall(function() return inst:GetBoundingBox() end)
        local delta = np - ((okB and typeof(bcf) == "CFrame") and bcf.Position or piv.Position)
        inst:PivotTo(piv + delta)
    elseif inst:IsA("BasePart") then
        inst.Position = np
    end
elseif type(patch.deltaPos) == "table" and #patch.deltaPos == 3 then
    local dp = Vector3.new(tonumber(patch.deltaPos[1]) or 0, tonumber(patch.deltaPos[2]) or 0, tonumber(patch.deltaPos[3]) or 0)
    if inst:IsA("Model") then
        inst:PivotTo(inst:GetPivot() + dp)
    elseif inst:IsA("BasePart") then
        inst.Position = inst.Position + dp
    end
end

if patch.yawDeg ~= nil then
    local yaw = math.rad(tonumber(patch.yawDeg) or 0)
    if inst:IsA("Model") then
        local piv = inst:GetPivot()
        local rx, _, rz = piv:ToOrientation()
        inst:PivotTo(CFrame.new(piv.Position) * CFrame.fromOrientation(rx, yaw, rz))
    elseif inst:IsA("BasePart") then
        local rx, _, rz = inst.CFrame:ToOrientation()
        inst.CFrame = CFrame.new(inst.Position) * CFrame.fromOrientation(rx, yaw, rz)
    end
end

if patch.snapToGround == true then
    local cf, sz
    if inst:IsA("Model") then
        local ok, bcf, bsz = pcall(function() return inst:GetBoundingBox() end)
        if ok then cf, sz = bcf, bsz end
    elseif inst:IsA("BasePart") then
        cf, sz = inst.CFrame, inst.Size
    end
    if cf and sz then
        local rp = RaycastParams.new()
        rp.FilterType = Enum.RaycastFilterType.Exclude
        rp.FilterDescendantsInstances = {{inst}}
        local hit = ws:Raycast(Vector3.new(cf.Position.X, cf.Position.Y + sz.Y + 40, cf.Position.Z), Vector3.new(0, -400, 0), rp)
        if hit then
            local targetCenterY = hit.Position.Y + sz.Y * 0.5
            local dy = targetCenterY - cf.Position.Y
            if inst:IsA("Model") then
                inst:PivotTo(inst:GetPivot() + Vector3.new(0, dy, 0))
            else
                inst.Position = inst.Position + Vector3.new(0, dy, 0)
            end
        end
    end
end

if patch.color ~= nil then
    local hex = string.gsub(tostring(patch.color), "#", "")
    if #hex == 6 then
        local r = tonumber(string.sub(hex, 1, 2), 16) or 255
        local g = tonumber(string.sub(hex, 3, 4), 16) or 255
        local b = tonumber(string.sub(hex, 5, 6), 16) or 255
        local col = Color3.fromRGB(r, g, b)
        if inst:IsA("BasePart") then inst.Color = col end
        for _, d in ipairs(inst:GetDescendants()) do
            if d:IsA("BasePart") and not d:IsA("Terrain") then d.Color = col end
        end
    end
end

if patch.transparency ~= nil then
    local tr = math.clamp(tonumber(patch.transparency) or 0, 0, 1)
    if inst:IsA("BasePart") then inst.Transparency = tr end
    for _, d in ipairs(inst:GetDescendants()) do
        if d:IsA("BasePart") and not d:IsA("Terrain") then d.Transparency = tr end
    end
end

local wantsLight = (patch.lightColor ~= nil) or (patch.lightBrightness ~= nil) or (patch.lightRange ~= nil) or (patch.lightEnabled ~= nil) or (patch.lightShadows ~= nil)
if wantsLight then
    local lt = nil
    if inst:IsA("Light") then
        lt = inst
    else
        for _, ch in ipairs(inst:GetChildren()) do
            if ch:IsA("Light") then lt = ch break end
        end
        if not lt then
            for _, d in ipairs(inst:GetDescendants()) do
                if d:IsA("Light") then lt = d break end
            end
        end
    end
    if not lt then
        return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = false, error = "No Light instance found on target: " .. inst:GetFullName()}}) .. "@@END_GAS_JSON@@"
    end
    if patch.lightColor ~= nil then
        local hex = string.gsub(tostring(patch.lightColor), "#", "")
        if #hex == 6 then
            local r = tonumber(string.sub(hex, 1, 2), 16) or 255
            local g = tonumber(string.sub(hex, 3, 4), 16) or 255
            local b = tonumber(string.sub(hex, 5, 6), 16) or 255
            lt.Color = Color3.fromRGB(r, g, b)
        end
    end
    if patch.lightBrightness ~= nil then
        lt.Brightness = math.clamp(tonumber(patch.lightBrightness) or lt.Brightness, 0.0, 40.0)
    end
    if patch.lightRange ~= nil then
        pcall(function() lt.Range = math.clamp(tonumber(patch.lightRange) or lt.Range, 0.5, 120.0) end)
    end
    if patch.lightEnabled ~= nil then
        lt.Enabled = (patch.lightEnabled == true)
    end
    if patch.lightShadows ~= nil then
        pcall(function() lt.Shadows = (patch.lightShadows == true) end)
    end
end

if patch.focusCamera == true then
    local cam = ws.CurrentCamera
    local cf, sz
    if inst:IsA("Model") then
        local ok, bcf, bsz = pcall(function() return inst:GetBoundingBox() end)
        if ok then cf, sz = bcf, bsz end
    elseif inst:IsA("BasePart") then
        cf, sz = inst.CFrame, inst.Size
    end
    if cam and cf and sz then
        local rad = math.max(6, sz.Magnitude * 0.85)
        local p = cf.Position + Vector3.new(rad * 1.15, rad * 0.65, rad * 1.15)
        cam.CameraType = Enum.CameraType.Scriptable
        cam.CFrame = CFrame.lookAt(p, cf.Position)
        task.wait(0.08)
        cam.CameraType = Enum.CameraType.Custom
    end
end

return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, path = inst:GetFullName(), objectId = inst:GetAttribute("GameCraftObjectId") or ""}}) .. "@@END_GAS_JSON@@"
"""


# =============================================================================
# LIVE STUDIO UI (StarterGui) TUNER
# =============================================================================

READ_STUDIO_UI_LUAU = r"""
local HttpService = game:GetService("HttpService")
local StarterGui = game:GetService("StarterGui")
local guis = {}
for _, g in ipairs(StarterGui:GetChildren()) do
    if g:IsA("ScreenGui") then
        local uis = g:FindFirstChildOfClass("UIScale")
        local mainFrame = g:FindFirstChildOfClass("Frame") or g:FindFirstChildOfClass("CanvasGroup")
        local bgTrans = mainFrame and (math.floor(mainFrame.BackgroundTransparency * 100) / 100) or 0.0
        table.insert(guis, {
            name = g.Name,
            path = g:GetFullName(),
            enabled = g.Enabled,
            displayOrder = g.DisplayOrder,
            scale = uis and (math.floor(uis.Scale * 100) / 100) or 1.0,
            bgTransparency = bgTrans,
            childCount = #g:GetDescendants(),
        })
    end
end
return "@@GAS_JSON@@" .. HttpService:JSONEncode({ok = true, screenGuis = guis}) .. "@@END_GAS_JSON@@"
"""


def build_apply_studio_ui_luau(gui_name: str, patch: dict[str, Any]) -> str:
    """Apply live Enabled / UIScale / BackgroundTransparency tweaks to a StarterGui ScreenGui."""
    return f"""
local HttpService = game:GetService("HttpService")
local StarterGui = game:GetService("StarterGui")
local g = StarterGui:FindFirstChild({json.dumps(gui_name, ensure_ascii=False)})
if not g or not g:IsA("ScreenGui") then
    return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = false, error = "ScreenGui not found: " .. {json.dumps(gui_name, ensure_ascii=False)}}}) .. "@@END_GAS_JSON@@"
end
local patch = HttpService:JSONDecode({json.dumps(json.dumps(patch))})
if patch.enabled ~= nil then
    g.Enabled = (patch.enabled == true)
end
if patch.displayOrder ~= nil then
    g.DisplayOrder = math.floor(tonumber(patch.displayOrder) or 0)
end
if patch.scale ~= nil then
    local sc = math.clamp(tonumber(patch.scale) or 1.0, 0.5, 2.0)
    local uis = g:FindFirstChildOfClass("UIScale")
    if not uis then
        uis = Instance.new("UIScale")
        uis.Name = "_GAS_LiveScale"
        uis.Parent = g
    end
    uis.Scale = sc
end
if patch.bgTransparency ~= nil then
    local tr = math.clamp(tonumber(patch.bgTransparency) or 0.0, 0.0, 1.0)
    for _, ch in ipairs(g:GetChildren()) do
        if ch:IsA("Frame") or ch:IsA("CanvasGroup") then
            ch.BackgroundTransparency = tr
        end
    end
end
return "@@GAS_JSON@@" .. HttpService:JSONEncode({{ok = true, name = g.Name}}) .. "@@END_GAS_JSON@@"
"""


def compress_quick_frame_to_data_url(raw_png_path: Path, max_width: int = 960, quality: int = 82) -> tuple[str, int, int]:
    """Convert an ephemeral Studio screenshot into a compact JPEG data URL for instant floating preview."""
    with Image.open(raw_png_path) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        if w > max_width:
            nh = max(1, int(round(h * (max_width / w))))
            rgb = rgb.resize((max_width, nh), Image.Resampling.LANCZOS)
            w, h = rgb.size
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=quality, optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}", w, h


def collect_showcase_media(project_root: Path, snapshots: list[dict[str, Any]], max_items: int = 24) -> list[dict[str, Any]]:
    """Aggregate animated WebPs, multi-angle sheets, concept-vs-live boards, and gameplay proofs for quick-peek."""
    items: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    for s in snapshots[:40]:
        sid = str(s.get("id") or "")
        ip = str(s.get("image_path") or "")
        if not ip or ip in seen_paths:
            continue
        p = Path(ip)
        if not p.is_file():
            continue
        title = str(s.get("title") or p.stem)
        ext = p.suffix.lower()
        meta = s.get("meta") if isinstance(s.get("meta"), dict) else {}
        kind = "snapshot"
        if ext in (".webp", ".gif") or meta.get("motion"):
            kind = "motion_anim"
        elif meta.get("multiAngle") or "联拍" in title or "四视角" in title:
            kind = "multi_angle"
        elif "对照" in title or "vs" in title.lower():
            kind = "compare"
        elif "隔离" in title or "棚拍" in title:
            kind = "model_studio"
        seen_paths.add(ip)
        items.append(
            {
                "id": sid,
                "kind": kind,
                "title": title,
                "url": f"/api/snapshots/{sid}/image",
                "snapshotId": sid,
                "isAnimated": ext in (".webp", ".gif"),
                "createdAt": s.get("created_at") or "",
            }
        )
        if len(items) >= max_items:
            break

    # Also scan docs/proof for rendered WebP/GIF/PNG gameplay & VFX showcase artifacts
    proof_dir = project_root / "docs" / "proof"
    if proof_dir.is_dir() and len(items) < max_items:
        media_files = sorted(
            [f for f in proof_dir.rglob("*") if f.is_file() and f.suffix.lower() in (".webp", ".gif", ".png", ".jpg")],
            key=lambda x: x.stat().st_mtime,
            reverse=True,
        )
        for f in media_files:
            fp = str(f.resolve())
            if fp in seen_paths:
                continue
            try:
                rel = f.relative_to(project_root).as_posix()
            except Exception:
                continue
            seen_paths.add(fp)
            ext = f.suffix.lower()
            items.append(
                {
                    "id": f"proof_{uuid.uuid4().hex[:8]}",
                    "kind": "motion_anim" if ext in (".webp", ".gif") else "proof",
                    "title": f.stem,
                    "relPath": rel,
                    "url": f"/api/workspace/raw?path={rel}",
                    "isAnimated": ext in (".webp", ".gif"),
                    "createdAt": time.strftime("%Y-%m-%d %H:%M", time.localtime(f.stat().st_mtime)),
                }
            )
            if len(items) >= max_items:
                break

    return items


# =============================================================================
# LIVE VISUAL EVOLUTION STORE (Before -> Step 1..N -> Final Split-Compare)
# =============================================================================

def _safe_pid(project_id: str) -> str:
    return re.sub(r"[^0-9A-Za-z._\-]+", "_", (project_id or "").strip()).strip("._") or "project"


def save_progress_frame_from_path(
    project_id: str,
    run_id: str,
    src_path: Path,
    tag: str = "step",
    max_width: int = 1280,
) -> str:
    """Persist a lightweight progress frame (preserving animated WebP/GIF) and return its API URL."""
    pid = _safe_pid(project_id)
    out_dir = PROGRESS_FRAMES_DIR / pid
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_tag = re.sub(r"[^0-9A-Za-z_\-]+", "_", tag or "step")[:24]
    safe_run = re.sub(r"[^0-9A-Za-z_\-]+", "_", run_id or "evo")[:24]
    ext = src_path.suffix.lower()

    if ext in (".webp", ".gif"):
        fname = f"{safe_run}_{safe_tag}_{uuid.uuid4().hex[:6]}{ext}"
        dst = out_dir / fname
        dst.write_bytes(src_path.read_bytes())
    else:
        fname = f"{safe_run}_{safe_tag}_{uuid.uuid4().hex[:6]}.jpg"
        dst = out_dir / fname
        with Image.open(src_path) as im:
            rgb = im.convert("RGB")
            w, h = rgb.size
            if w > max_width:
                nh = max(1, int(round(h * (max_width / w))))
                rgb = rgb.resize((max_width, nh), Image.Resampling.LANCZOS)
            rgb.save(dst, format="JPEG", quality=85, optimize=True)

    # Prune oldest frames past 90 to prevent disk bloat
    try:
        frames = sorted(
            [p for p in out_dir.iterdir() if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp", ".gif")],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in frames[90:]:
            try:
                old.unlink()
            except OSError:
                pass
    except OSError:
        pass
    return f"/api/tuning/progress-frame/{pid}/{fname}"


def get_progress_frame_path(project_id: str, filename: str) -> Path | None:
    pid = _safe_pid(project_id)
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        return None
    base = (PROGRESS_FRAMES_DIR / pid).resolve()
    cand = (base / filename).resolve()
    if base not in cand.parents or not cand.is_file():
        return None
    return cand


def save_evolution_record(project_id: str, record: dict[str, Any], max_records: int = 16) -> dict[str, Any]:
    pid = _safe_pid(project_id)
    out_dir = PROGRESS_FRAMES_DIR / pid
    out_dir.mkdir(parents=True, exist_ok=True)
    idx_path = out_dir / "evolutions.json"
    with _TUNING_WRITE_LOCK:
        items: list[dict[str, Any]] = []
        if idx_path.is_file():
            try:
                loaded = json.loads(idx_path.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    items = loaded
            except Exception:
                items = []
        run_id = str(record.get("runId") or "")
        items = [it for it in items if str(it.get("runId") or "") != run_id]
        items.insert(0, record)
        items = items[:max_records]
        tmp = idx_path.with_name(f"evolutions.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(idx_path)
    return record


def list_evolutions(project_id: str, limit: int = 12) -> list[dict[str, Any]]:
    pid = _safe_pid(project_id)
    idx_path = PROGRESS_FRAMES_DIR / pid / "evolutions.json"
    if not idx_path.is_file():
        return []
    try:
        loaded = json.loads(idx_path.read_text(encoding="utf-8"))
        return loaded[:limit] if isinstance(loaded, list) else []
    except Exception:
        return []

