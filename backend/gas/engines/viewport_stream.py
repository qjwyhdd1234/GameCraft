"""Milestone 2+: OS-Level Real-Time Studio 3D Viewport Stream, Tracking & Semantic Fly-To Engine.

Capabilities:
  1. Zero-airspace background Roblox Studio capture (30-60 FPS):
     - Windows Primary: Windows Graphics Capture (WGC via `windows_capture`)
     - Windows Fallback: Win32 `PrintWindow(..., PW_RENDERFULLCONTENT)`
     - macOS: CoreGraphics / Quartz window capture (`CGWindowListCreateImage`)
  2. Smart Activity Throttling:
     - Drops to ~7 FPS when viewport is static (near-zero CPU/GPU)
     - Boosts instantaneously to 30-60 FPS on camera motion, turntable, Playtest, or AI edits
  3. Pure 3D Auto-Crop + Live Studio `ViewportSize` calibration + custom 4-edge crop box
  4. Zero-latency (`<16ms`) live JPEG frame reuse for Voice & AI visual observation
  5. Direct 3D Raycast Pick (`ViewportPointToRay`) + Live `WorldToViewportPoint` 3D-to-2D
     tracking overlay boxes & 1/2/3 disambiguation bubbles
  6. Director-Grade Camera Control (orbit / zoom / pan / presets / 360 turntable)
  7. Hybrid Bilingual Semantic Spatial Locator + Anatomical/Sub-Region Auto-Focus:
     - Large map hierarchical search ("酒馆里的吧台" -> smooth anti-occlusion fly-to)
     - Modeling part/region focus ("头 -> 腿部细节", works on both rigged sub-parts and
       single unsplit `.glb` meshes via bounding-box anatomical zone slicing)
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import ctypes
import hashlib
import json
import math
import os
import re
import sys
import threading
import time
from typing import Any

import numpy as np


class _LazyCv2:
    _mod: Any = None

    def __getattr__(self, name: str) -> Any:
        if self._mod is None:
            import cv2 as _cv2
            self._mod = _cv2
        return getattr(self._mod, name)


cv2: Any = _LazyCv2()

from ..config import SNAPSHOTS_DIR
from .studio_bridge import StudioBridge


# ---------------------------------------------------------------------------
# Bilingual (ZH <-> EN) Spatial & Anatomical Synonym Lexicon
# ---------------------------------------------------------------------------

BILINGUAL_SYNONYMS: dict[str, tuple[str, ...]] = {
    # Buildings & Structures
    "酒馆": ("tavern", "pub", "inn", "bar", "saloon"),
    "酒吧": ("bar", "pub", "tavern", "club"),
    "吧台": ("barcounter", "counter", "bar", "bartender"),
    "城堡": ("castle", "fortress", "citadel", "palace", "keep"),
    "宫殿": ("palace", "hall", "throne", "castle"),
    "房屋": ("house", "building", "home", "cabin", "cottage"),
    "房子": ("house", "building", "home", "cabin", "cottage"),
    "建筑": ("building", "structure", "house", "tower", "hall"),
    "商店": ("shop", "store", "market", "stall", "booth"),
    "教堂": ("church", "cathedral", "chapel", "temple"),
    "神庙": ("temple", "shrine", "sanctuary"),
    "塔": ("tower", "spire", "turret"),
    "桥": ("bridge", "viaduct", "walkway"),
    "广场": ("plaza", "square", "courtyard", "center"),
    "喷泉": ("fountain", "water", "basin"),
    "大门": ("gate", "door", "entrance", "portal", "arch"),
    "门": ("door", "gate", "entrance", "doorway"),
    "窗": ("window", "glass", "pane"),
    "屋顶": ("roof", "rooftop", "ceiling", "dome"),
    "墙": ("wall", "fence", "barrier", "pillar"),
    "柱子": ("pillar", "column", "post", "pole"),
    "楼梯": ("stairs", "staircase", "steps", "ramp"),
    "地板": ("floor", "ground", "baseplate", "tile", "platform"),
    "街道": ("street", "road", "path", "lane", "avenue"),
    "路": ("road", "path", "street", "trail"),
    "二楼": ("floor2", "2f", "secondfloor", "upper", "upstairs"),
    "一楼": ("floor1", "1f", "firstfloor", "groundfloor", "downstairs"),
    "三楼": ("floor3", "3f", "thirdfloor"),
    # Props & Nature
    "树": ("tree", "pine", "oak", "palm", "foliage", "bush"),
    "路灯": ("streetlamp", "lamp", "lantern", "light", "post"),
    "灯": ("lamp", "light", "lantern", "torch", "chandelier", "neon"),
    "桌子": ("table", "desk", "counter"),
    "桌": ("table", "desk", "counter"),
    "椅子": ("chair", "seat", "stool", "bench", "throne"),
    "宝座": ("throne", "chair", "seat"),
    "床": ("bed", "mattress"),
    "箱子": ("chest", "crate", "box", "barrel"),
    "雕像": ("statue", "monument", "sculpture", "figurine"),
    "车": ("car", "vehicle", "truck", "cart", "wagon"),
    "船": ("boat", "ship", "yacht", "vessel"),
    "岩石": ("rock", "stone", "boulder", "cliff"),
    "石头": ("rock", "stone", "boulder"),
    "水": ("water", "pond", "lake", "river", "pool"),
    "山": ("mountain", "hill", "peak", "cliff"),
    "花": ("flower", "plant", "garden"),
    "招牌": ("sign", "signboard", "billboard", "banner"),
    "旗帜": ("flag", "banner"),
    "武器": ("weapon", "sword", "gun", "blade", "staff"),
    "剑": ("sword", "blade"),
    # Character & Anatomy
    "角色": ("character", "npc", "rig", "dummy", "avatar", "hero", "player", "humanoid"),
    "人物": ("character", "npc", "rig", "dummy", "avatar", "humanoid"),
    "怪": ("monster", "enemy", "boss", "mob", "creature", "slime"),
    "史莱姆": ("slime", "blob"),
    "头部": ("head", "face", "helmet", "hair", "hat", "crown"),
    "头": ("head", "face", "helmet", "hair"),
    "脸": ("face", "head", "eye", "mouth"),
    "眼睛": ("eye", "eyes", "head"),
    "躯干": ("torso", "uppertorso", "lowertorso", "chest", "body"),
    "身体": ("torso", "body", "chest"),
    "上半身": ("uppertorso", "torso", "chest", "body"),
    "手臂": ("arm", "upperarm", "lowerarm", "hand", "sleeve"),
    "手": ("hand", "arm", "fist", "wrist"),
    "左手": ("lefthand", "leftarm", "leftupperarm", "leftlowerarm"),
    "右手": ("righthand", "rightarm", "rightupperarm", "rightlowerarm"),
    "腿部": ("leg", "upperleg", "lowerleg", "foot", "thigh", "knee", "boot"),
    "腿": ("leg", "upperleg", "lowerleg", "foot", "thigh"),
    "左腿": ("leftleg", "leftupperleg", "leftlowerleg", "leftfoot"),
    "右腿": ("rightleg", "rightupperleg", "rightlowerleg", "rightfoot"),
    "脚": ("foot", "feet", "boot", "shoe", "leg"),
    "底座": ("base", "pedestal", "stand", "bottom", "plinth"),
    "尾巴": ("tail",),
    "翅膀": ("wing", "wings"),
    "轮子": ("wheel", "tire"),
}

REGION_SPECS: list[tuple[tuple[str, ...], dict[str, Any]]] = [
    (
        ("头部", "脑袋", "脸部", "面部", "头顶", "顶部", "屋顶", "楼顶", "帽", "头", "head", "face", "top", "roof"),
        {
            "key": "head",
            "label": "头部 / 顶部",
            "yMin": 0.72,
            "yMax": 1.0,
            "xBias": 0.0,
            "yawDeg": 18.0,
            "pitchDeg": 10.0,
            "distMult": 0.58,
            "subKeywords": ("head", "face", "hair", "helmet", "hat", "crown", "roof", "top", "头", "脸", "顶"),
        },
    ),
    (
        ("左腿", "左脚", "left leg", "leftleg", "leftfoot"),
        {
            "key": "left_leg",
            "label": "左腿细节",
            "yMin": 0.0,
            "yMax": 0.46,
            "xBias": -0.22,
            "yawDeg": -28.0,
            "pitchDeg": 6.0,
            "distMult": 0.62,
            "subKeywords": ("leftupperleg", "leftlowerleg", "leftleg", "leftfoot", "左腿", "左脚"),
        },
    ),
    (
        ("右腿", "右脚", "right leg", "rightleg", "rightfoot"),
        {
            "key": "right_leg",
            "label": "右腿细节",
            "yMin": 0.0,
            "yMax": 0.46,
            "xBias": 0.22,
            "yawDeg": 28.0,
            "pitchDeg": 6.0,
            "distMult": 0.62,
            "subKeywords": ("rightupperleg", "rightlowerleg", "rightleg", "rightfoot", "右腿", "右脚"),
        },
    ),
    (
        ("腿部", "下半身", "双腿", "脚部", "靴子", "裤子", "腿", "脚", "leg", "legs", "foot", "feet", "lower"),
        {
            "key": "legs",
            "label": "腿部 / 下半身",
            "yMin": 0.0,
            "yMax": 0.46,
            "xBias": 0.0,
            "yawDeg": 20.0,
            "pitchDeg": 6.0,
            "distMult": 0.64,
            "subKeywords": ("leg", "upperleg", "lowerleg", "foot", "boot", "shoe", "knee", "腿", "脚"),
        },
    ),
    (
        ("底座", "底部", "地基", "一楼", "底层", "base", "bottom", "pedestal"),
        {
            "key": "base",
            "label": "底部 / 底座",
            "yMin": 0.0,
            "yMax": 0.34,
            "xBias": 0.0,
            "yawDeg": 25.0,
            "pitchDeg": 12.0,
            "distMult": 0.72,
            "subKeywords": ("base", "pedestal", "bottom", "floor1", "ground", "底座", "底"),
        },
    ),
    (
        ("左手", "左臂", "左肩", "left arm", "leftarm", "lefthand"),
        {
            "key": "left_arm",
            "label": "左臂 / 左手",
            "yMin": 0.44,
            "yMax": 0.78,
            "xBias": -0.32,
            "yawDeg": -42.0,
            "pitchDeg": 8.0,
            "distMult": 0.62,
            "subKeywords": ("leftupperarm", "leftlowerarm", "leftarm", "lefthand", "左手", "左臂"),
        },
    ),
    (
        ("右手", "右臂", "右肩", "right arm", "rightarm", "righthand"),
        {
            "key": "right_arm",
            "label": "右臂 / 右手",
            "yMin": 0.44,
            "yMax": 0.78,
            "xBias": 0.32,
            "yawDeg": 42.0,
            "pitchDeg": 8.0,
            "distMult": 0.62,
            "subKeywords": ("rightupperarm", "rightlowerarm", "rightarm", "righthand", "右手", "右臂"),
        },
    ),
    (
        ("手臂", "双手", "胳膊", "手部", "arm", "arms", "hand", "hands"),
        {
            "key": "arms",
            "label": "手臂 / 手部",
            "yMin": 0.44,
            "yMax": 0.78,
            "xBias": 0.0,
            "yawDeg": 32.0,
            "pitchDeg": 8.0,
            "distMult": 0.66,
            "subKeywords": ("arm", "hand", "shoulder", "sleeve", "手", "臂"),
        },
    ),
    (
        ("躯干", "上半身", "胸部", "腰部", "中层", "中间", "二楼", "torso", "chest", "body", "middle"),
        {
            "key": "torso",
            "label": "躯干 / 中部",
            "yMin": 0.40,
            "yMax": 0.76,
            "xBias": 0.0,
            "yawDeg": 20.0,
            "pitchDeg": 10.0,
            "distMult": 0.68,
            "subKeywords": ("torso", "chest", "body", "waist", "floor2", "躯干", "胸", "中"),
        },
    ),
    (
        ("背面", "后面", "背部", "背后", "back", "rear", "behind"),
        {
            "key": "back",
            "label": "背面视角",
            "yMin": 0.15,
            "yMax": 0.85,
            "xBias": 0.0,
            "yawDeg": 180.0,
            "pitchDeg": 14.0,
            "distMult": 0.95,
            "subKeywords": ("back", "cape", "wing", "tail", "背", "后"),
        },
    ),
    (
        ("左侧", "左边", "left side", "left"),
        {
            "key": "left",
            "label": "左侧视角",
            "yMin": 0.15,
            "yMax": 0.85,
            "xBias": 0.0,
            "yawDeg": -90.0,
            "pitchDeg": 14.0,
            "distMult": 0.95,
            "subKeywords": ("left", "左"),
        },
    ),
    (
        ("右侧", "右边", "right side", "right"),
        {
            "key": "right",
            "label": "右侧视角",
            "yMin": 0.15,
            "yMax": 0.85,
            "xBias": 0.0,
            "yawDeg": 90.0,
            "pitchDeg": 14.0,
            "distMult": 0.95,
            "subKeywords": ("right", "右"),
        },
    ),
]


def detect_region_spec(text: str) -> dict[str, Any] | None:
    """Detect an anatomical/structural sub-region from Chinese or English phrasing."""
    low = (text or "").strip().lower()
    if not low:
        return None
    for triggers, spec in REGION_SPECS:
        for trig in triggers:
            if trig in low:
                return spec
    return None


def _expand_query_tokens(text: str) -> list[str]:
    """Extract normalized search tokens and expand Chinese terms to English Studio synonyms."""
    raw = (text or "").strip()
    if not raw:
        return []
    cleaned = re.sub(
        r"(帮我|请|把镜头|镜头|移到|飞到|找一下|找到|定位到|看一下|看看|开始制作|制作|精修|细节|里的|里面的|那个|这个|一下|过去|对准|聚焦到|聚焦|切换到|切到)",
        " ",
        raw,
    )
    tokens: list[str] = []
    for m in re.finditer(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+", cleaned):
        tok = m.group(0).strip().lower()
        if not tok or tok in ("的", "了", "在", "到", "和", "与", "里", "中", "上", "下"):
            continue
        tokens.append(tok)
        for zh, en_list in BILINGUAL_SYNONYMS.items():
            if zh in tok:
                tokens.extend(en_list)
                if zh != tok:
                    tokens.append(zh)
    seen: set[str] = set()
    out: list[str] = []
    for t in tokens:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


# ---------------------------------------------------------------------------
# Cross-platform Roblox Studio Window Discovery (Process-Verified)
# ---------------------------------------------------------------------------

def _win_get_exe_path(pid: int) -> str:
    if os.name != "nt" or not pid:
        return ""
    try:
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            sz = ctypes.c_ulong(512)
            ok = ctypes.windll.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz))
            return buf.value if ok else ""
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    except Exception:
        return ""


def find_roblox_studio_window() -> dict[str, Any]:
    """Locate the live Roblox Studio main window by process executable name."""
    if os.name == "nt":
        try:
            import win32gui
            import win32process
        except ImportError:
            return {"found": False, "reason": "pywin32_missing"}

        candidates: list[tuple[int, int, int, str, tuple[int, int, int, int], bool]] = []

        def _enum_cb(hwnd: int, _extra: Any) -> None:
            if not win32gui.IsWindowVisible(hwnd):
                return
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
            except Exception:
                return
            exe = _win_get_exe_path(pid).lower()
            if "robloxstudiobeta.exe" not in exe and "robloxstudio.exe" not in exe:
                return
            title = win32gui.GetWindowText(hwnd) or ""
            iconic = bool(win32gui.IsIconic(hwnd))
            rect = win32gui.GetWindowRect(hwnd)
            w = max(0, rect[2] - rect[0])
            h = max(0, rect[3] - rect[1])
            area = w * h
            if not iconic and (w < 300 or h < 200):
                return
            candidates.append((area, hwnd, pid, title, rect, iconic))

        win32gui.EnumWindows(_enum_cb, None)
        if not candidates:
            return {"found": False, "reason": "studio_not_running"}

        candidates.sort(key=lambda x: (0 if not x[5] else 1, -x[0]))
        _, hwnd, pid, title, rect, iconic = candidates[0]
        return {
            "found": True,
            "hwnd": hwnd,
            "pid": pid,
            "title": title,
            "rect": list(rect),
            "width": max(0, rect[2] - rect[0]),
            "height": max(0, rect[3] - rect[1]),
            "minimized": iconic,
        }

    if sys.platform == "darwin":
        try:
            import Quartz  # type: ignore
        except ImportError:
            return {"found": False, "reason": "quartz_missing"}
        wins = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionAll, Quartz.kCGNullWindowID
        )
        best = None
        for w in wins or []:
            owner = str(w.get("kCGWindowOwnerName") or "")
            if "RobloxStudio" not in owner and "Roblox Studio" not in owner:
                continue
            bounds = w.get("kCGWindowBounds") or {}
            bw = int(bounds.get("Width", 0))
            bh = int(bounds.get("Height", 0))
            if bw < 300 or bh < 200:
                continue
            area = bw * bh
            if best is None or area > best[0]:
                best = (
                    area,
                    int(w.get("kCGWindowNumber", 0)),
                    int(w.get("kCGWindowOwnerPID", 0)),
                    str(w.get("kCGWindowName") or owner),
                    [int(bounds.get("X", 0)), int(bounds.get("Y", 0)), bw, bh],
                )
        if not best:
            return {"found": False, "reason": "studio_not_running"}
        return {
            "found": True,
            "hwnd": best[1],
            "pid": best[2],
            "title": best[3],
            "rect": best[4],
            "width": best[4][2],
            "height": best[4][3],
            "minimized": False,
        }

    return {"found": False, "reason": "unsupported_os"}


# ---------------------------------------------------------------------------
# Auto-Crop Heuristic: Trim Studio Ribbon / Explorer / Properties Chrome
# ---------------------------------------------------------------------------

def detect_studio_3d_crop_rect(
    frame_bgr: np.ndarray,
    viewport_size: tuple[int, int] | None = None,
) -> tuple[float, float, float, float]:
    """Return normalized (x, y, w, h) in [0..1] framing the pure 3D viewport inside Studio."""
    fh, fw = frame_bgr.shape[:2]
    if fw < 320 or fh < 240:
        return (0.0, 0.0, 1.0, 1.0)

    scale = min(1.0, 480.0 / max(fw, fh))
    sw = max(64, int(fw * scale))
    sh = max(64, int(fh * scale))
    small = cv2.resize(frame_bgr, (sw, sh), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)

    if viewport_size and viewport_size[0] >= 200 and viewport_size[1] >= 150:
        vp_w, vp_h = viewport_size
        best_ratio_w = None
        best_ratio_h = None
        for dpi in (1.0, 1.25, 1.5, 1.75, 2.0, 0.8):
            rw = (vp_w * dpi) / fw
            rh = (vp_h * dpi) / fh
            if 0.35 <= rw <= 0.995 and 0.35 <= rh <= 0.96:
                best_ratio_w = rw
                best_ratio_h = rh
                break

        if best_ratio_w is not None and best_ratio_h is not None:
            box_w = max(32, min(sw, int(round(sw * best_ratio_w))))
            box_h = max(32, min(sh, int(round(sh * best_ratio_h))))
            min_y = int(sh * 0.08) if best_ratio_h < 0.90 else 0
            max_y = max(min_y, sh - box_h)
            max_x = max(0, sw - box_w)

            gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
            gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
            mag = np.sqrt(gx * gx + gy * gy)
            integ = cv2.integral(mag)

            best_score = -1.0
            best_xy = (max_x // 2, min(max_y, int(sh * 0.14)))
            step_x = max(2, max_x // 24) if max_x > 0 else 1
            step_y = max(2, (max_y - min_y) // 20) if max_y > min_y else 1

            for y in range(min_y, max_y + 1, step_y):
                for x in range(0, max_x + 1, step_x):
                    x2, y2 = x + box_w, y + box_h
                    s = float(integ[y2, x2] - integ[y, x2] - integ[y2, x] + integ[y, x])
                    cx = (x + box_w * 0.5) / sw
                    cy = (y + box_h * 0.5) / sh
                    prior = 1.0 - 0.18 * abs(cx - 0.48) - 0.15 * abs(cy - 0.54)
                    score = s * max(0.5, prior)
                    if score > best_score:
                        best_score = score
                        best_xy = (x, y)

            nx = max(0.0, min(1.0 - best_ratio_w, best_xy[0] / sw))
            ny = max(0.0, min(1.0 - best_ratio_h, best_xy[1] / sh))
            return (round(nx, 4), round(ny, 4), round(best_ratio_w, 4), round(best_ratio_h, 4))

    top = 0.145
    bottom = 0.035
    left = 0.01
    right = 0.01

    mid_band = gray[int(sh * 0.22) : int(sh * 0.85), :]
    if mid_band.size > 0:
        gx_mid = np.abs(np.diff(mid_band, axis=1)).mean(axis=0)
        r0, r1 = int(sw * 0.65), int(sw * 0.90)
        if r1 > r0 + 5:
            peak_rel = int(np.argmax(gx_mid[r0:r1]))
            if float(gx_mid[r0 + peak_rel]) > max(6.0, float(gx_mid.mean()) * 2.4):
                right = max(right, 1.0 - (r0 + peak_rel) / sw)

        l0, l1 = int(sw * 0.10), int(sw * 0.32)
        if l1 > l0 + 5:
            peak_rel = int(np.argmax(gx_mid[l0:l1]))
            if float(gx_mid[l0 + peak_rel]) > max(6.0, float(gx_mid.mean()) * 2.6):
                left = max(left, (l0 + peak_rel) / sw)

    w = max(0.35, 1.0 - left - right)
    h = max(0.35, 1.0 - top - bottom)
    return (round(left, 4), round(top, 4), round(w, 4), round(h, 4))


def _extract_luau_json(res: Any) -> dict[str, Any] | list[Any] | None:
    # The current Studio bridge already decodes Luau tables. Older adapters
    # return the JSON string in a wrapper, sometimes with a log prefix.
    if isinstance(res, dict):
        for key in ("output", "result", "return_value", "text"):
            if key in res and "ok" not in res:
                res = res[key]
                break
    if isinstance(res, (dict, list)):
        return res
    if isinstance(res, str):
        decoder = json.JSONDecoder()
        for index, char in enumerate(res):
            if char in "{[":
                try:
                    value, _ = decoder.raw_decode(res, index)
                    return value
                except ValueError:
                    continue
    return None


# ---------------------------------------------------------------------------
# ViewportStreamManager
# ---------------------------------------------------------------------------

def map_subimage_point_to_viewport_uv(
    point_px: tuple[float, float] | list[float],
    *,
    original_size_px: tuple[int, int] | list[int],
    viewport_rect_px: tuple[float, float, float, float] | list[float],
    crop_rect_px: tuple[float, float, float, float] | list[float],
    subimage_size_px: tuple[int, int] | list[int],
    content_rect_px: tuple[float, float, float, float] | list[float] | None = None,
    dpi_scale: float = 1.0,
    point_in_logical_px: bool = False,
) -> dict[str, Any]:
    """Pure inverse transform from a cropped/resized/letterboxed subimage point back to Studio viewport UV."""
    try:
        px, py = float(point_px[0]), float(point_px[1])
        orig_w, orig_h = float(original_size_px[0]), float(original_size_px[1])
        vp_x, vp_y, vp_w, vp_h = (float(viewport_rect_px[i]) for i in range(4))
        crop_x, crop_y, crop_w, crop_h = (float(crop_rect_px[i]) for i in range(4))
        sub_w, sub_h = float(subimage_size_px[0]), float(subimage_size_px[1])
        dpi = float(dpi_scale)
    except (TypeError, ValueError, IndexError):
        return {"ok": False, "errorCode": "INVALID_COORDINATES", "error": "Invalid geometry arguments"}

    vals = (px, py, orig_w, orig_h, vp_x, vp_y, vp_w, vp_h, crop_x, crop_y, crop_w, crop_h, sub_w, sub_h, dpi)
    if not all(math.isfinite(v) for v in vals):
        return {"ok": False, "errorCode": "NON_FINITE", "error": "Coordinates and rects must be finite"}
    if (
        orig_w <= 0
        or orig_h <= 0
        or vp_w <= 0
        or vp_h <= 0
        or crop_w <= 0
        or crop_h <= 0
        or sub_w <= 0
        or sub_h <= 0
        or dpi <= 0
    ):
        return {"ok": False, "errorCode": "INVALID_RECT", "error": "Image, crop, viewport dimensions, and DPI scale must be positive"}

    eps = 1e-3
    if point_in_logical_px and dpi != 1.0:
        px *= dpi
        py *= dpi

    if px < -eps or px > sub_w + eps or py < -eps or py > sub_h + eps:
        return {"ok": False, "errorCode": "OUT_OF_SUBIMAGE", "error": "Point is outside the subimage bounds"}
    px = max(0.0, min(sub_w, px))
    py = max(0.0, min(sub_h, py))

    if crop_x < -eps or crop_y < -eps or crop_x + crop_w > orig_w + eps or crop_y + crop_h > orig_h + eps:
        return {"ok": False, "errorCode": "INVALID_RECT", "error": "Crop rect exceeds original frame bounds"}
    if vp_x < -eps or vp_y < -eps or vp_x + vp_w > orig_w + eps or vp_y + vp_h > orig_h + eps:
        return {"ok": False, "errorCode": "INVALID_RECT", "error": "Viewport rect exceeds original frame bounds"}

    content_applied = False
    if content_rect_px is not None:
        try:
            cx, cy, cw, ch = (float(content_rect_px[i]) for i in range(4))
        except (TypeError, ValueError, IndexError):
            return {"ok": False, "errorCode": "INVALID_RECT", "error": "Invalid contentRectPx"}
        if not all(math.isfinite(v) for v in (cx, cy, cw, ch)) or cw <= 0 or ch <= 0:
            return {"ok": False, "errorCode": "INVALID_RECT", "error": "contentRectPx dimensions must be finite and positive"}
        if cx < -eps or cy < -eps or cx + cw > sub_w + eps or cy + ch > sub_h + eps:
            return {"ok": False, "errorCode": "INVALID_RECT", "error": "contentRectPx exceeds subimage bounds"}
        if px < cx - eps or px > cx + cw + eps or py < cy - eps or py > cy + ch + eps:
            return {
                "ok": False,
                "errorCode": "OUT_OF_VIEWPORT",
                "subError": "LETTERBOX",
                "error": "Point lands inside letterbox/pillarbox black bars",
            }
        nx = max(0.0, min(1.0, (px - cx) / cw))
        ny = max(0.0, min(1.0, (py - cy) / ch))
        content_applied = True
    else:
        nx = px / sub_w
        ny = py / sub_h

    orig_x = crop_x + nx * crop_w
    orig_y = crop_y + ny * crop_h
    if orig_x < -eps or orig_x > orig_w + eps or orig_y < -eps or orig_y > orig_h + eps:
        return {
            "ok": False,
            "errorCode": "OUT_OF_ORIGINAL",
            "error": "Mapped point is outside original frame bounds",
            "originalPointPx": [round(orig_x, 4), round(orig_y, 4)],
        }
    if orig_x < vp_x - eps or orig_x > vp_x + vp_w + eps or orig_y < vp_y - eps or orig_y > vp_y + vp_h + eps:
        return {
            "ok": False,
            "errorCode": "OUT_OF_VIEWPORT",
            "error": "Mapped point lands outside the 3D viewport (toolbar/letterbox/panel)",
            "originalPointPx": [round(orig_x, 4), round(orig_y, 4)],
        }

    u = max(0.0, min(1.0, (orig_x - vp_x) / vp_w))
    v = max(0.0, min(1.0, (orig_y - vp_y) / vp_h))
    return {
        "ok": True,
        "uv": [round(u, 6), round(v, 6)],
        "originalPointPx": [round(orig_x, 4), round(orig_y, 4)],
        "dpiScale": dpi,
        "contentRectApplied": content_applied,
    }


def map_screen_point_to_viewport_uv(
    screen_point_px: tuple[float, float] | list[float],
    *,
    window_origin_px: tuple[float, float] | list[float],
    original_size_px: tuple[int, int] | list[int],
    viewport_rect_px: tuple[float, float, float, float] | list[float],
    crop_rect_px: tuple[float, float, float, float] | list[float],
    subimage_size_px: tuple[int, int] | list[int],
    content_rect_px: tuple[float, float, float, float] | list[float] | None = None,
    dpi_scale: float = 1.0,
    point_in_logical_px: bool = False,
) -> dict[str, Any]:
    """Convert dual-screen desktop coordinates (including negative monitor origins) to viewport UV."""
    try:
        sx, sy = float(screen_point_px[0]), float(screen_point_px[1])
        ox, oy = float(window_origin_px[0]), float(window_origin_px[1])
    except (TypeError, ValueError, IndexError):
        return {"ok": False, "errorCode": "INVALID_COORDINATES", "error": "Invalid screen or window origin coordinates"}
    if not all(math.isfinite(v) for v in (sx, sy, ox, oy)):
        return {"ok": False, "errorCode": "NON_FINITE", "error": "Screen coordinates and window origin must be finite"}
    return map_subimage_point_to_viewport_uv(
        (sx - ox, sy - oy),
        original_size_px=original_size_px,
        viewport_rect_px=viewport_rect_px,
        crop_rect_px=crop_rect_px,
        subimage_size_px=subimage_size_px,
        content_rect_px=content_rect_px,
        dpi_scale=dpi_scale,
        point_in_logical_px=point_in_logical_px,
    )


def _normalize_camera_dict(cam: Any, *, require_viewport_size: bool = False) -> tuple[dict[str, Any] | None, list[str]]:
    """Strictly validate and normalize camera dict into {position, lookVector, fov, viewportSize?}."""
    if not isinstance(cam, dict):
        return None, ["camera"]
    missing: list[str] = []
    pos: list[float] | None = None
    pos_raw = cam.get("position")
    if isinstance(pos_raw, (list, tuple)) and len(pos_raw) == 3:
        try:
            cand = [float(x) for x in pos_raw]
            if all(math.isfinite(x) for x in cand):
                pos = cand
        except (TypeError, ValueError):
            pos = None
    if pos is None:
        missing.append("camera.position")

    look_vec: list[float] | None = None
    lv_raw = cam.get("lookVector")
    if isinstance(lv_raw, (list, tuple)) and len(lv_raw) == 3:
        try:
            lv = [float(x) for x in lv_raw]
            if all(math.isfinite(x) for x in lv):
                norm = math.sqrt(lv[0] ** 2 + lv[1] ** 2 + lv[2] ** 2)
                if norm > 1e-9:
                    look_vec = [lv[0] / norm, lv[1] / norm, lv[2] / norm]
        except (TypeError, ValueError):
            look_vec = None
    if look_vec is None and pos is not None:
        la_raw = cam.get("lookAt")
        if isinstance(la_raw, (list, tuple)) and len(la_raw) == 3:
            try:
                la = [float(x) for x in la_raw]
                if all(math.isfinite(x) for x in la):
                    dx, dy, dz = la[0] - pos[0], la[1] - pos[1], la[2] - pos[2]
                    norm = math.sqrt(dx * dx + dy * dy + dz * dz)
                    if norm > 1e-9:
                        look_vec = [dx / norm, dy / norm, dz / norm]
            except (TypeError, ValueError):
                look_vec = None
    if look_vec is None:
        missing.append("camera.lookVector")

    fov_val: float | None = None
    if cam.get("fov") is not None:
        try:
            f = float(cam["fov"])
            if math.isfinite(f) and f > 0:
                fov_val = f
        except (TypeError, ValueError):
            fov_val = None
    if fov_val is None:
        missing.append("camera.fov")

    vp_val: list[float] | None = None
    vp_raw = cam.get("viewportSize")
    if vp_raw is not None:
        if isinstance(vp_raw, (list, tuple)) and len(vp_raw) >= 2:
            try:
                vw, vh = float(vp_raw[0]), float(vp_raw[1])
                if math.isfinite(vw) and math.isfinite(vh) and vw > 0 and vh > 0:
                    vp_val = [vw, vh]
                else:
                    missing.append("camera.viewportSize")
            except (TypeError, ValueError):
                missing.append("camera.viewportSize")
        else:
            missing.append("camera.viewportSize")
    elif require_viewport_size:
        missing.append("camera.viewportSize")

    if missing or pos is None or look_vec is None or fov_val is None:
        return None, missing
    out: dict[str, Any] = {"position": pos, "lookVector": look_vec, "fov": fov_val}
    if vp_val is not None:
        out["viewportSize"] = vp_val
    return out, []


def is_complete_camera(cam: Any, *, require_viewport_size: bool = False) -> tuple[bool, list[str]]:
    """Return (True, []) iff cam has finite position, lookVector/lookAt, fov (and valid viewportSize when present or required)."""
    norm, missing = _normalize_camera_dict(cam, require_viewport_size=require_viewport_size)
    return norm is not None, missing


def cameras_drifted(cam_a: dict[str, Any] | None, cam_b: dict[str, Any] | None) -> bool:
    """Unified fail-closed camera drift detector shared by viewport_stream, scene, and evidence."""
    norm_a, _ = _normalize_camera_dict(cam_a, require_viewport_size=False)
    norm_b, _ = _normalize_camera_dict(cam_b, require_viewport_size=False)
    if norm_a is None or norm_b is None:
        return True
    pa, pb = norm_a["position"], norm_b["position"]
    dist = math.sqrt(sum((pa[i] - pb[i]) ** 2 for i in range(3)))
    if dist > 0.10:
        return True
    la, lb = norm_a["lookVector"], norm_b["lookVector"]
    dot = sum(la[i] * lb[i] for i in range(3))
    if dot < 0.995:
        return True
    if abs(norm_a["fov"] - norm_b["fov"]) > 0.5:
        return True
    va, vb = norm_a.get("viewportSize"), norm_b.get("viewportSize")
    if (va is None) != (vb is None):
        return True
    if va is not None and vb is not None:
        if abs(va[0] - vb[0]) > 1.0 or abs(va[1] - vb[1]) > 1.0:
            return True
    return False


class ViewportStreamManager:
    """Manages on-demand 30-60 FPS background Roblox Studio capture, 3D tracking & director camera."""

    def __init__(self, studio_bridge: StudioBridge) -> None:
        self.studio_bridge = studio_bridge
        self._lock = threading.Lock()
        self._clients: set[Any] = set()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._wgc_control: Any = None
        self._idle_stop_timer: threading.Timer | None = None

        # Configuration
        self._target_fps: int = 30
        self._idle_fps: int = 7
        self._smart_throttle: bool = True
        self._quality: int = 78
        self._max_width: int = 1280
        self._crop_mode: str = "auto"  # "auto" | "full" | "custom"
        self._custom_crop: tuple[float, float, float, float] = (0.0, 0.145, 1.0, 0.82)
        self._auto_crop: tuple[float, float, float, float] = (0.0, 0.145, 1.0, 0.82)
        self._auto_crop_ts: float = 0.0
        self._viewport_size: tuple[int, int] | None = None

        # Smart activity throttling state
        self._prev_tiny_gray: np.ndarray | None = None
        self._last_motion_ts: float = 0.0
        self._boost_until_ts: float = 0.0
        self._is_throttled: bool = False

        # Live telemetry & latest frame buffer
        self._running: bool = False
        self._backend: str = "idle"
        self._studio_id: str = ""
        self._last_window_hwnd: int | None = None
        self._last_window_pid: int | None = None
        self._window_info: dict[str, Any] = {"found": False}
        self._latest_jpeg: bytes = b""
        self._frame_id: int = 0
        self._generation: int = 1
        self._frame_ts: float = 0.0
        self._frame_width: int = 0
        self._frame_height: int = 0
        self._frame_ring_max: int = 32
        self._frame_ring: dict[int, dict[str, Any]] = {}
        self._frame_ring_order: list[int] = []
        self._pinned_frames: dict[int, dict[str, Any]] = {}
        self._pinned_meta: dict[int, dict[str, Any]] = {}
        self._pin_max_count: int = 12
        self._pin_max_bytes: int = 24 * 1024 * 1024
        self._pin_default_ttl_sec: float = 60.0
        self._capture_ms: float = 0.0
        self._measured_fps: float = 0.0
        self._fps_timestamps: list[float] = []
        self._last_error: str = ""
        self._frame_cond = threading.Condition()

        # Director state: turntable, active spatial focus, live 3D tracking boxes
        self._turntable_task: asyncio.Task[Any] | None = None
        self._turntable_active: bool = False
        self._active_focus: dict[str, Any] = {}
        self._local_highlight: dict[str, Any] | None = None
        self._highlight_version: int = 0
        self._last_highlight_event: dict[str, Any] | None = None
        self._selection_request_seq: int = 0
        self._selection_epoch: int = 0
        self._pending_pick_seq: int | None = None
        self._pick_settle_waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
        self._latest_camera: dict[str, Any] | None = None
        self._latest_camera_ts: float = 0.0
        self._latest_camera_wall_ts: float = 0.0
        self._camera_sync_seq: int = 0
        self._camera_sync_task: asyncio.Task[Any] | None = None
        self._camera_sync_loop: asyncio.AbstractEventLoop | None = None
        self._verified_picks: dict[str, dict[str, Any]] = {}
        self._pick_id_seq: int = 0
        self._last_candidates: list[dict[str, Any]] = []
        self._tracking_boxes: list[dict[str, Any]] = []
        self._selection_contours: list[dict[str, Any]] = []
        self._spatial_history: list[dict[str, Any]] = []
        self._hud_banner: str = ""
        self._hud_banner_ts: float = 0.0
        self._quality_preset: str = "balanced"
        self._adaptive_hd: bool = True
        self._hd_refined: bool = False
        self._still_hd_delay: float = 0.4
        self._bookmarks_file: Path = SNAPSHOTS_DIR.parent / "camera_bookmarks.json"
        self._bookmarks: dict[int, dict[str, Any]] = self._load_bookmarks()

    def follow_workbench_selection(self, entity: dict[str, Any]) -> None:
        """Let the live projection loop follow Selection after a workbench read."""
        with self._lock:
            if self._active_focus.get("fullName") != entity["path"]:
                self._active_focus = {"fullName": entity["path"], "name": entity["name"],
                                      "className": entity["className"], "region": "", "regionLabel": ""}
                self._tracking_boxes = []
        self.boost_activity(2.0)

    def boost_activity(self, duration_sec: float = 3.0) -> None:
        """Temporarily lock stream at full target FPS (e.g. during camera move or AI edit)."""
        with self._lock:
            self._boost_until_ts = max(self._boost_until_ts, time.perf_counter() + max(0.5, duration_sec))
            self._is_throttled = False

    def set_hud_banner(self, text: str) -> None:
        with self._lock:
            self._hud_banner = (text or "").strip()[:120]
            self._hud_banner_ts = time.time() if self._hud_banner else 0.0

    def status(self) -> dict[str, Any]:
        with self._lock:
            crop = self._active_crop_locked()
            banner = self._hud_banner if (time.time() - self._hud_banner_ts < 6.0) else ""
            return {
                "ok": True,
                "running": self._running,
                "backend": self._backend,
                "studioFound": bool(self._window_info.get("found")),
                "studioMinimized": bool(self._window_info.get("minimized")),
                "windowTitle": str(self._window_info.get("title") or ""),
                "windowSize": [
                    int(self._window_info.get("width") or 0),
                    int(self._window_info.get("height") or 0),
                ],
                "targetFps": self._target_fps,
                "idleFps": self._idle_fps,
                "smartThrottle": self._smart_throttle,
                "throttled": self._is_throttled,
                "measuredFps": round(self._measured_fps, 1),
                "captureMs": round(self._capture_ms, 1),
                "quality": self._quality,
                "qualityPreset": self._quality_preset,
                "adaptiveHd": self._adaptive_hd,
                "isHdRefined": self._hd_refined,
                "maxWidth": self._max_width,
                "generation": self._generation,
                "studioId": self._studio_id,
                "frameId": self._frame_id,
                "renderedFrameSeq": self._frame_id,
                "frameHash": (self._frame_ring.get(self._frame_id) or {}).get("frameHash"),
                "frameWidth": self._frame_width,
                "frameHeight": self._frame_height,
                "cropMode": self._crop_mode,
                "cropRect": {
                    "x": crop[0],
                    "y": crop[1],
                    "w": crop[2],
                    "h": crop[3],
                },
                "viewportSize": list(self._viewport_size) if self._viewport_size else None,
                "turntableActive": self._turntable_active,
                "activeFocus": dict(self._active_focus) if self._active_focus else None,
                "trackingBoxes": list(self._tracking_boxes),
                "selectionContours": list(self._selection_contours),
                "spatialHistory": list(self._spatial_history[-6:]),
                "bookmarks": [dict(self._bookmarks[k]) for k in sorted(self._bookmarks.keys())],
                "hudBanner": banner,
                "clients": len(self._clients),
                "lastError": self._last_error,
            }

    def _active_crop_locked(self) -> tuple[float, float, float, float]:
        if self._backend == "studio_preview" or self._crop_mode == "full":
            return (0.0, 0.0, 1.0, 1.0)
        if self._crop_mode == "custom":
            return self._custom_crop
        return self._auto_crop

    def update_config(
        self,
        *,
        fps: int | None = None,
        quality: int | None = None,
        max_width: int | None = None,
        crop_mode: str | None = None,
        crop_rect: dict[str, Any] | None = None,
        smart_throttle: bool | None = None,
        quality_preset: str | None = None,
        adaptive_hd: bool | None = None,
    ) -> dict[str, Any]:
        presets = {
            "smooth": (45, 68, 960),
            "balanced": (30, 80, 1280),
            "hd": (24, 92, 1920),
        }
        need_restart_cam = False
        cam_loop: asyncio.AbstractEventLoop | None = None
        with self._lock:
            if quality_preset in presets:
                self._quality_preset = quality_preset
                pf, pq, pw = presets[quality_preset]
                self._target_fps, self._quality, self._max_width = pf, pq, pw
                self._hd_refined = False
            if adaptive_hd is not None:
                self._adaptive_hd = bool(adaptive_hd)
                self._hd_refined = False
            if fps is not None:
                self._target_fps = max(5, min(60, int(fps)))
            if quality is not None:
                self._quality = max(40, min(95, int(quality)))
            if max_width is not None:
                self._max_width = max(480, min(2560, int(max_width)))
            if smart_throttle is not None:
                self._smart_throttle = bool(smart_throttle)
            crop_changed = False
            if crop_mode in ("auto", "full", "custom"):
                if crop_mode != self._crop_mode:
                    crop_changed = True
                self._crop_mode = crop_mode
                if crop_mode == "auto":
                    self._auto_crop_ts = 0.0
            if isinstance(crop_rect, dict):
                x = max(0.0, min(0.9, float(crop_rect.get("x", 0.0))))
                y = max(0.0, min(0.9, float(crop_rect.get("y", 0.0))))
                w = max(0.1, min(1.0 - x, float(crop_rect.get("w", 1.0))))
                h = max(0.1, min(1.0 - y, float(crop_rect.get("h", 1.0))))
                new_crop = (round(x, 4), round(y, 4), round(w, 4), round(h, 4))
                if new_crop != self._custom_crop or self._crop_mode != "custom":
                    crop_changed = True
                self._custom_crop = new_crop
                self._crop_mode = "custom"
            if crop_changed:
                self._bump_generation_locked()
                need_restart_cam = bool(self._clients) and not self._stop_event.is_set()
                cam_loop = self._camera_sync_loop
        if need_restart_cam:
            self._restart_camera_sync_task(cam_loop)
        self.boost_activity(2.0)
        return self.status()

    def _bump_generation_locked(self) -> int:
        self._generation += 1
        self._camera_sync_seq += 1
        cam_task = self._camera_sync_task
        self._camera_sync_task = None
        if cam_task is not None and not cam_task.done():
            cam_task.cancel()
        self._frame_ring.clear()
        self._frame_ring_order.clear()
        self._verified_picks.clear()
        self._pinned_frames.clear()
        self._pinned_meta.clear()
        self._latest_jpeg = b""
        self._latest_camera = None
        self._latest_camera_ts = 0.0
        self._latest_camera_wall_ts = 0.0
        self._frame_ts = 0.0
        self._frame_width = 0
        self._frame_height = 0
        self._selection_epoch += 1
        self._pending_pick_seq = None
        self._notify_pick_settled_locked()
        had_highlight = self._local_highlight is not None
        self._local_highlight = None
        self._active_focus = {}
        self._last_candidates = []
        if had_highlight:
            self._highlight_version += 1
            self._last_highlight_event = {
                "action": "clear",
                "reason": "generation_bump",
                "highlightVersion": self._highlight_version,
                "highlight": None,
                "updatedAt": time.time(),
            }
        return self._generation

    def notify_studio_switched(self, studio_id: str) -> int:
        """Invalidate all cached frames, picks, and highlights when the bound Studio instance changes."""
        sid = str(studio_id or "").strip()
        with self._lock:
            changed = bool(self._studio_id and sid != self._studio_id) or (not self._studio_id and bool(sid))
            self._studio_id = sid
            if changed:
                return self._bump_generation_locked()
            return self._generation

    def handle_studio_disconnect(self, reason: str = "disconnected") -> int:
        """Clear frame/camera/pick authorization immediately on Studio disconnect or loss."""
        with self._lock:
            self._last_error = str(reason or "disconnected")[:140]
            self._studio_id = ""
            self._last_window_hwnd = None
            self._last_window_pid = None
            return self._bump_generation_locked()

    def is_frame_write_authorized(
        self,
        frame_id: int | None,
        *,
        generation: int | None = None,
        max_age_sec: float = 5.0,
        studio_id: str | None = None,
        check_live_camera: bool = True,
    ) -> dict[str, Any]:
        """Strict B2 write-authorization check for a previously observed frame."""
        if frame_id is None:
            return {"authorized": False, "reasonCode": "FRAME_REQUIRED", "alignment": "image_only"}
        try:
            fid = int(frame_id)
        except (TypeError, ValueError):
            return {"authorized": False, "reasonCode": "INVALID_FRAME_ID", "alignment": "image_only"}
        with self._lock:
            if studio_id is not None and self._studio_id and str(studio_id).strip() != self._studio_id:
                return {"authorized": False, "reasonCode": "STUDIO_MISMATCH", "alignment": "image_only"}
            if self._window_info.get("minimized"):
                return {"authorized": False, "reasonCode": "STUDIO_MINIMIZED", "alignment": "image_only"}
            if generation is not None and int(generation) != int(self._generation):
                return {"authorized": False, "reasonCode": "GENERATION_MISMATCH", "alignment": "image_only"}
            self._prune_pinned_locked()
            rec = self._pinned_frames.get(fid) or self._frame_ring.get(fid)
            if rec is None:
                return {"authorized": False, "reasonCode": "STALE_FRAME", "alignment": "image_only"}
            if int(rec["generation"]) != int(self._generation):
                return {"authorized": False, "reasonCode": "GENERATION_MISMATCH", "alignment": "image_only"}
            if max_age_sec > 0:
                captured_wall = float(rec.get("capturedAt") or 0.0)
                if captured_wall <= 0.0 or (time.time() - captured_wall) > max_age_sec:
                    return {
                        "authorized": False,
                        "reasonCode": "FRAME_EXPIRED",
                        "alignment": str(rec.get("alignment") or "image_only"),
                        "frameId": fid,
                        "generation": rec["generation"],
                    }
            alignment = str(rec.get("alignment") or "image_only")
            if alignment != "camera_aligned":
                return {
                    "authorized": False,
                    "reasonCode": "IMAGE_ONLY_FRAME",
                    "alignment": alignment,
                    "frameId": fid,
                    "generation": rec["generation"],
                }
            cam_ok, cam_missing = is_complete_camera(rec.get("camera"))
            if not cam_ok:
                return {
                    "authorized": False,
                    "reasonCode": "CAMERA_METADATA_MISSING",
                    "missingFields": cam_missing,
                    "alignment": "image_only",
                    "frameId": fid,
                    "generation": rec["generation"],
                }
            if check_live_camera and isinstance(self._latest_camera, dict) and cameras_drifted(rec.get("camera"), self._latest_camera):
                return {
                    "authorized": False,
                    "reasonCode": "CAMERA_DRIFTED",
                    "alignment": alignment,
                    "frameId": fid,
                    "generation": rec["generation"],
                }
            return {
                "authorized": True,
                "reasonCode": "ok",
                "alignment": alignment,
                "frameId": fid,
                "generation": rec["generation"],
                "frameHash": rec.get("frameHash"),
            }

    def _snapshot_copy(self, rec: dict[str, Any]) -> dict[str, Any]:
        cam = rec.get("camera")
        cam_measured = rec.get("cameraMeasured")
        if cam_measured is None:
            cam_measured = bool(isinstance(cam, dict) and is_complete_camera(cam)[0])
        return {
            "frameId": rec["frameId"],
            "generation": rec["generation"],
            "sourceSequence": rec["sourceSequence"],
            "renderedFrameSeq": rec.get("renderedFrameSeq", rec["sourceSequence"]),
            "frameHash": rec.get("frameHash"),
            "jpeg": rec["jpeg"],
            "imageSizePx": list(rec["imageSizePx"]),
            "originalSizePx": list(rec["originalSizePx"]),
            "cropRectPx": list(rec["cropRectPx"]),
            "capturedAt": rec["capturedAt"],
            "cameraCapturedAt": rec.get("cameraCapturedAt"),
            "cameraAgeMs": rec.get("cameraAgeMs"),
            "backend": rec["backend"],
            "camera": dict(cam) if isinstance(cam, dict) else None,
            "cameraMeasured": bool(cam_measured),
            "alignment": str(rec.get("alignment") or ("camera_aligned" if cam_measured else "image_only")),
        }

    def set_camera_snapshot(self, camera: dict[str, Any] | None) -> None:
        """Store the latest Studio camera snapshot for frame alignment."""
        with self._lock:
            if isinstance(camera, dict):
                self._latest_camera = dict(camera)
                self._latest_camera_ts = time.monotonic()
                self._latest_camera_wall_ts = time.time()
            else:
                self._latest_camera = None
                self._latest_camera_ts = 0.0
                self._latest_camera_wall_ts = 0.0

    def _set_local_highlight_locked(
        self,
        highlight: dict[str, Any] | None,
        *,
        bump_epoch: bool = True,
        trust_handles: bool = False,
    ) -> dict[str, Any] | None:
        if bump_epoch:
            self._selection_epoch += 1
            self._pending_pick_seq = None
            self._notify_pick_settled_locked()
        now_ts = time.time()
        if not isinstance(highlight, dict) or not (highlight.get("fullName") or highlight.get("instanceId")):
            if self._local_highlight is None:
                return None
            self._local_highlight = None
            self._highlight_version += 1
            self._last_highlight_event = {
                "action": "clear",
                "highlightVersion": self._highlight_version,
                "highlight": None,
                "updatedAt": now_ts,
            }
            return None
        level = str(highlight.get("level") or "outer")
        if level not in ("part", "nearest", "outer"):
            level = "outer"
        hit_part = str(highlight.get("hitPart") or highlight.get("fullName") or "")
        nearest_model = str(highlight.get("nearestModel") or highlight.get("fullName") or "")
        outer_model = str(highlight.get("outerModel") or highlight.get("fullName") or "")
        hit_part_id = str(highlight.get("hitPartId") or "")
        nearest_model_id = str(highlight.get("nearestModelId") or "")
        outer_model_id = str(highlight.get("outerModelId") or "")
        pick_id = str(highlight.get("pickId") or "")
        if trust_handles:
            hit_part_handle = str(highlight.get("hitPartHandle") or "")
            nearest_model_handle = str(highlight.get("nearestModelHandle") or "")
            outer_model_handle = str(highlight.get("outerModelHandle") or "")
            active_handle = (hit_part_handle if level == "part" else (nearest_model_handle if level == "nearest" else outer_model_handle)) or str(highlight.get("instanceHandle") or "")
        else:
            req_inst_id = str(highlight.get("instanceId") or "")
            def _level_id(rec: dict[str, Any], lvl: str) -> str:
                if lvl == "part":
                    return str(rec.get("hitPartId") or "")
                if lvl == "nearest":
                    return str(rec.get("nearestModelId") or "")
                return str(rec.get("outerModelId") or "")

            def _matches_record(rec: dict[str, Any], *, require_active_id: bool) -> bool:
                if rec.get("generation") != self._generation:
                    return False
                if hit_part and hit_part != str(rec.get("hitPart") or ""):
                    return False
                if nearest_model and nearest_model != str(rec.get("nearestModel") or ""):
                    return False
                if outer_model and outer_model != str(rec.get("outerModel") or ""):
                    return False
                if hit_part_id and hit_part_id != str(rec.get("hitPartId") or ""):
                    return False
                if nearest_model_id and nearest_model_id != str(rec.get("nearestModelId") or ""):
                    return False
                if outer_model_id and outer_model_id != str(rec.get("outerModelId") or ""):
                    return False
                expected_active_id = _level_id(rec, level)
                if req_inst_id and req_inst_id != expected_active_id:
                    return False
                if require_active_id:
                    req_active_id = (
                        hit_part_id if level == "part"
                        else (nearest_model_id if level == "nearest" else outer_model_id)
                    ) or req_inst_id
                    if not req_active_id or not expected_active_id or req_active_id != expected_active_id:
                        return False
                return True

            vrec: dict[str, Any] | None = None
            pick_rejected_reason: str | None = None
            if pick_id:
                cand_rec = self._verified_picks.get(pick_id)
                if cand_rec is not None and _matches_record(cand_rec, require_active_id=False):
                    vrec = cand_rec
                else:
                    pick_rejected_reason = "INVALID_OR_STALE_PICK_ID"
            else:
                matches: list[dict[str, Any]] = []
                seen_identities: set[tuple[str, str, str, str, str, str]] = set()
                for rec in reversed(list(self._verified_picks.values())):
                    if not (
                        hit_part == str(rec.get("hitPart") or "")
                        and nearest_model == str(rec.get("nearestModel") or "")
                        and outer_model == str(rec.get("outerModel") or "")
                    ):
                        continue
                    if not _matches_record(rec, require_active_id=True):
                        continue
                    ident_key = (
                        str(rec.get("hitPartId") or ""),
                        str(rec.get("nearestModelId") or ""),
                        str(rec.get("outerModelId") or ""),
                        str(rec.get("hitPartHandle") or ""),
                        str(rec.get("nearestModelHandle") or ""),
                        str(rec.get("outerModelHandle") or ""),
                    )
                    if ident_key not in seen_identities:
                        seen_identities.add(ident_key)
                        matches.append(rec)
                if len(matches) == 1:
                    vrec = matches[0]
            if vrec is not None:
                pick_id = str(vrec.get("pickId") or "")
                hit_part = str(vrec.get("hitPart") or hit_part)
                nearest_model = str(vrec.get("nearestModel") or nearest_model)
                outer_model = str(vrec.get("outerModel") or outer_model)
                hit_part_id = str(vrec.get("hitPartId") or hit_part_id)
                nearest_model_id = str(vrec.get("nearestModelId") or nearest_model_id)
                outer_model_id = str(vrec.get("outerModelId") or outer_model_id)
                hit_part_handle = str(vrec.get("hitPartHandle") or "")
                nearest_model_handle = str(vrec.get("nearestModelHandle") or "")
                outer_model_handle = str(vrec.get("outerModelHandle") or "")
                active_handle = hit_part_handle if level == "part" else (nearest_model_handle if level == "nearest" else outer_model_handle)
            else:
                pick_id = ""
                hit_part_handle = ""
                nearest_model_handle = ""
                outer_model_handle = ""
                active_handle = ""
        active_path = hit_part if level == "part" else (nearest_model if level == "nearest" else outer_model)
        active_id = (hit_part_id if level == "part" else (nearest_model_id if level == "nearest" else outer_model_id)) or str(highlight.get("instanceId") or "")
        part_box = list(highlight["partBox2d"]) if isinstance(highlight.get("partBox2d"), (list, tuple)) and len(highlight["partBox2d"]) == 4 else None
        nearest_box = list(highlight["nearestBox2d"]) if isinstance(highlight.get("nearestBox2d"), (list, tuple)) and len(highlight["nearestBox2d"]) == 4 else None
        outer_box = list(highlight["outerBox2d"]) if isinstance(highlight.get("outerBox2d"), (list, tuple)) and len(highlight["outerBox2d"]) == 4 else None
        level_box = part_box if level == "part" else (nearest_box if level == "nearest" else outer_box)
        raw_box = list(highlight["box2d"]) if isinstance(highlight.get("box2d"), (list, tuple)) and len(highlight["box2d"]) == 4 else level_box
        new_full = active_path or str(highlight.get("fullName") or "")
        new_cand_id = str(highlight.get("candidateId") or "")
        prev = self._local_highlight
        same_target = (
            isinstance(prev, dict)
            and prev.get("instanceId") == active_id
            and prev.get("instanceHandle") == active_handle
            and prev.get("fullName") == new_full
            and prev.get("level") == level
            and prev.get("candidateId") == new_cand_id
        )
        if not same_target:
            self._highlight_version += 1
        if trust_handles:
            hl_verified = True
            pick_rejected_reason = None
        else:
            hl_verified = vrec is not None
        stored = {
            "pickId": pick_id,
            "candidateId": new_cand_id,
            "instanceId": active_id,
            "instanceHandle": active_handle,
            "verified": hl_verified,
            "handleVerified": bool(hl_verified and active_handle),
            "writeAuthorized": bool(hl_verified and active_handle),
            "pickRejectedReason": pick_rejected_reason,
            "name": str(highlight.get("name") or (active_path.split(".")[-1] if active_path else "")),
            "fullName": new_full,
            "className": str(highlight.get("className") or ""),
            "hitPart": hit_part,
            "hitPartId": hit_part_id,
            "hitPartHandle": hit_part_handle,
            "nearestModel": nearest_model,
            "nearestModelId": nearest_model_id,
            "nearestModelHandle": nearest_model_handle,
            "outerModel": outer_model,
            "outerModelId": outer_model_id,
            "outerModelHandle": outer_model_handle,
            "level": level,
            "box2d": raw_box,
            "partBox2d": part_box,
            "nearestBox2d": nearest_box,
            "outerBox2d": outer_box,
            "frameId": highlight.get("frameId"),
            "generation": highlight.get("generation"),
            "highlightVersion": self._highlight_version,
            "updatedAt": prev.get("updatedAt", now_ts) if same_target and isinstance(prev, dict) else now_ts,
        }
        self._local_highlight = stored
        if not same_target:
            self._last_highlight_event = {
                "action": "set",
                "highlightVersion": self._highlight_version,
                "highlight": dict(stored),
                "updatedAt": now_ts,
            }
        return dict(stored)

    def set_local_highlight(self, highlight: dict[str, Any] | None) -> dict[str, Any] | None:
        """Record the user's read-only local highlight correction without mutating Studio Selection."""
        with self._lock:
            return self._set_local_highlight_locked(highlight, bump_epoch=True)

    def get_local_highlight(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._local_highlight) if isinstance(self._local_highlight, dict) else None

    def get_highlight_version(self) -> int:
        with self._lock:
            return int(self._highlight_version)

    def get_last_highlight_event(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._last_highlight_event) if isinstance(self._last_highlight_event, dict) else None

    def get_highlight_snapshot(self) -> tuple[dict[str, Any] | None, int, dict[str, Any] | None]:
        with self._lock:
            hl = dict(self._local_highlight) if isinstance(self._local_highlight, dict) else None
            ver = int(self._highlight_version)
            ev = dict(self._last_highlight_event) if isinstance(self._last_highlight_event, dict) else None
            return hl, ver, ev

    def begin_pick_request(self) -> tuple[int, int, int]:
        """Synchronously register a new pick, clearing stale local highlight before async raycast."""
        with self._lock:
            self._selection_request_seq += 1
            req_seq = self._selection_request_seq
            self._pending_pick_seq = req_seq
            if self._local_highlight is not None:
                self._local_highlight = None
                self._highlight_version += 1
                self._last_highlight_event = {
                    "action": "clear",
                    "reason": "pick_pending",
                    "highlightVersion": self._highlight_version,
                    "highlight": None,
                    "updatedAt": time.time(),
                }
            return (self._generation, self._selection_epoch, req_seq)

    def _notify_pick_settled_locked(self) -> None:
        if self._pending_pick_seq is not None or not self._pick_settle_waiters:
            return
        waiters = list(self._pick_settle_waiters)
        self._pick_settle_waiters.clear()
        for ev_loop, ev in waiters:
            with contextlib.suppress(RuntimeError):
                ev_loop.call_soon_threadsafe(ev.set)

    def is_pick_pending(self) -> bool:
        with self._lock:
            return self._pending_pick_seq is not None

    def cancel_pending_pick(self, req_seq: int | None = None) -> None:
        with self._lock:
            if req_seq is None or self._pending_pick_seq == req_seq:
                self._pending_pick_seq = None
                self._notify_pick_settled_locked()

    async def wait_for_pick_settlement(self, timeout_sec: float = 3.0) -> bool:
        """Event-driven wait for any in-flight pick request to settle (zero polling)."""
        ev = asyncio.Event()
        cur_loop = asyncio.get_running_loop()
        pair = (cur_loop, ev)
        with self._lock:
            if self._pending_pick_seq is None:
                return True
            self._pick_settle_waiters.append(pair)
        try:
            await asyncio.wait_for(ev.wait(), timeout=max(0.05, float(timeout_sec)))
            return True
        except asyncio.TimeoutError:
            return False
        finally:
            with self._lock:
                with contextlib.suppress(ValueError):
                    self._pick_settle_waiters.remove(pair)

    def _prune_pinned_locked(self, now_mono: float | None = None, *, keep_fid: int | None = None) -> None:
        now = time.monotonic() if now_mono is None else now_mono
        stale_ids: list[int] = []
        for fid, meta in list(self._pinned_meta.items()):
            if int(meta.get("generation", -1)) != int(self._generation):
                if fid != keep_fid:
                    stale_ids.append(fid)
                continue
            owners = meta.get("owners")
            if isinstance(owners, dict):
                alive = {k: exp for k, exp in owners.items() if exp > now}
                if alive:
                    meta["owners"] = alive
                    meta["expiresAt"] = max(alive.values())
                elif fid != keep_fid:
                    stale_ids.append(fid)
            elif meta.get("expiresAt", 0.0) <= now and fid != keep_fid:
                stale_ids.append(fid)
        for fid in stale_ids:
            self._pinned_frames.pop(fid, None)
            self._pinned_meta.pop(fid, None)
        while len(self._pinned_frames) > self._pin_max_count or sum(
            int(m.get("bytes", 0)) for m in self._pinned_meta.values()
        ) > self._pin_max_bytes:
            evictable = [fid for fid in self._pinned_frames if fid != keep_fid]
            if not evictable:
                break
            oldest_fid = min(evictable, key=lambda f: float(self._pinned_meta.get(f, {}).get("pinnedAt", 0.0)))
            self._pinned_frames.pop(oldest_fid, None)
            self._pinned_meta.pop(oldest_fid, None)

    def get_latest_frame_snapshot(self, *, max_age_sec: float = 5.0) -> dict[str, Any] | None:
        """Return an atomic snapshot of the latest frame and its binding metadata."""
        with self._lock:
            if not self._frame_id or not self._latest_jpeg:
                return None
            if max_age_sec > 0 and (time.perf_counter() - self._frame_ts > max_age_sec):
                return None
            self._prune_pinned_locked()
            rec = self._frame_ring.get(self._frame_id) or self._pinned_frames.get(self._frame_id)
            if rec is None:
                return None
            return self._snapshot_copy(rec)

    def get_frame(self, frame_id: int, *, generation: int | None = None) -> dict[str, Any] | None:
        """Look up a frame by exact frameId (and optional generation) from pinned or ring buffers."""
        try:
            fid = int(frame_id)
        except (TypeError, ValueError):
            return None
        with self._lock:
            self._prune_pinned_locked()
            rec = self._pinned_frames.get(fid) or self._frame_ring.get(fid)
            if rec is None:
                return None
            if generation is not None and int(rec["generation"]) != int(generation):
                return None
            return self._snapshot_copy(rec)

    def pin_frame(
        self,
        frame_id: int | None = None,
        *,
        generation: int | None = None,
        owner: str = "",
        ttl_sec: float | None = None,
    ) -> dict[str, Any] | None:
        """Pin a frame (defaulting to latest) with multi-owner reference tracking, bounded TTL, count, and memory limits."""
        with self._lock:
            now_mono = time.monotonic()
            self._prune_pinned_locked(now_mono)
            fid = self._frame_id if frame_id is None else int(frame_id)
            rec = self._pinned_frames.get(fid) or self._frame_ring.get(fid)
            if rec is None:
                return None
            if generation is not None and int(rec["generation"]) != int(generation):
                return None
            ttl = max(0.05, float(self._pin_default_ttl_sec if ttl_sec is None else ttl_sec))
            owner_key = str(owner or "__default__")
            self._pinned_frames[fid] = rec
            existing = self._pinned_meta.get(fid)
            if isinstance(existing, dict) and int(existing.get("generation", -1)) == int(rec["generation"]):
                owners = dict(existing.get("owners") or {})
                owners[owner_key] = now_mono + ttl
                existing["owners"] = owners
                existing["pinnedAt"] = now_mono
                existing["expiresAt"] = max(owners.values())
                existing["bytes"] = len(rec.get("jpeg") or b"")
            else:
                self._pinned_meta[fid] = {
                    "owners": {owner_key: now_mono + ttl},
                    "pinnedAt": now_mono,
                    "expiresAt": now_mono + ttl,
                    "bytes": len(rec.get("jpeg") or b""),
                    "generation": int(rec["generation"]),
                }
            self._prune_pinned_locked(now_mono, keep_fid=fid)
            return self._snapshot_copy(rec)

    def release_frame(self, frame_id: int, *, owner: str | None = None) -> bool:
        """Unpin a previously pinned frame (or release only one owner's lease)."""
        try:
            fid = int(frame_id)
        except (TypeError, ValueError):
            return False
        with self._lock:
            if owner is None:
                self._pinned_meta.pop(fid, None)
                return self._pinned_frames.pop(fid, None) is not None
            meta = self._pinned_meta.get(fid)
            if not isinstance(meta, dict):
                return False
            owners = meta.get("owners")
            if isinstance(owners, dict):
                owner_key = str(owner or "__default__")
                if owner_key not in owners:
                    return False
                owners.pop(owner_key, None)
                if owners:
                    meta["expiresAt"] = max(owners.values())
                    return False
            self._pinned_meta.pop(fid, None)
            return self._pinned_frames.pop(fid, None) is not None

    def release_pinned_frames(self, owner: str | None = None) -> int:
        """Release all pinned frames (or only the lease held by a specific run/owner)."""
        with self._lock:
            if owner is None:
                count = len(self._pinned_frames)
                self._pinned_frames.clear()
                self._pinned_meta.clear()
                return count
            target_owner = str(owner or "__default__")
            removed = 0
            for fid, meta in list(self._pinned_meta.items()):
                owners = meta.get("owners") if isinstance(meta, dict) else None
                if isinstance(owners, dict):
                    if target_owner not in owners:
                        continue
                    owners.pop(target_owner, None)
                    if owners:
                        meta["expiresAt"] = max(owners.values())
                        continue
                    self._pinned_frames.pop(fid, None)
                    self._pinned_meta.pop(fid, None)
                    removed += 1
                elif isinstance(meta, dict) and meta.get("owner") == target_owner:
                    self._pinned_frames.pop(fid, None)
                    self._pinned_meta.pop(fid, None)
                    removed += 1
            return removed

    def _ensure_camera_sync_task(self) -> None:
        with self._lock:
            if self._stop_event.is_set():
                return
            if self._camera_sync_task is not None and not self._camera_sync_task.done():
                return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _cam_sync_loop() -> None:
            try:
                while not self._stop_event.is_set():
                    with self._lock:
                        has_clients = bool(self._clients)
                    if not has_clients:
                        break
                    await self.sync_camera_from_studio()
                    await asyncio.sleep(0.22)
            except asyncio.CancelledError:
                pass

        task = loop.create_task(_cam_sync_loop())
        with self._lock:
            if self._stop_event.is_set() or not self._clients:
                task.cancel()
            else:
                self._camera_sync_task = task
                self._camera_sync_loop = loop

    def _restart_camera_sync_task(self, fallback_loop: asyncio.AbstractEventLoop | None = None) -> None:
        try:
            asyncio.get_running_loop()
            self._ensure_camera_sync_task()
            return
        except RuntimeError:
            pass
        if fallback_loop is not None and not fallback_loop.is_closed():
            with contextlib.suppress(RuntimeError):
                fallback_loop.call_soon_threadsafe(self._ensure_camera_sync_task)

    async def _stop_camera_sync_task(self) -> None:
        with self._lock:
            task = self._camera_sync_task
            self._camera_sync_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def sync_camera_from_studio(self) -> dict[str, Any] | None:
        """Query Studio CurrentCamera and update snapshot for FUTURE frames (generation- & sequence-guarded)."""
        with self._lock:
            if self._stop_event.is_set():
                return None
            start_gen = self._generation
            self._camera_sync_seq += 1
            req_seq = self._camera_sync_seq
        req_mono = time.monotonic()
        req_wall = time.time()
        luau = (
            "local HttpService = game:GetService('HttpService') "
            "local cam = workspace.CurrentCamera "
            "if not cam then return 'null' end "
            "local vs = cam.ViewportSize "
            "local p, lv = cam.CFrame.Position, cam.CFrame.LookVector "
            "return HttpService:JSONEncode({"
            "position={p.X,p.Y,p.Z},"
            "lookVector={lv.X,lv.Y,lv.Z},"
            "fov=cam.FieldOfView,"
            "viewportSize={math.floor(vs.X+0.5),math.floor(vs.Y+0.5)}"
            "})"
        )
        try:
            res = await self.studio_bridge.execute_luau(luau)
            parsed = _extract_luau_json(res)
            if isinstance(parsed, dict) and isinstance(parsed.get("position"), list) and isinstance(parsed.get("lookVector"), list):
                with self._lock:
                    if (
                        self._stop_event.is_set()
                        or self._generation != start_gen
                        or req_seq < self._camera_sync_seq
                    ):
                        return None
                    self._latest_camera = dict(parsed)
                    self._latest_camera_ts = req_mono
                    self._latest_camera_wall_ts = req_wall
                    vp = parsed.get("viewportSize")
                    if isinstance(vp, list) and len(vp) >= 2 and int(vp[0]) >= 200 and int(vp[1]) >= 150:
                        self._viewport_size = (int(vp[0]), int(vp[1]))
                return dict(parsed)
        except Exception:
            pass
        return None

    def get_latest_frame_jpeg(self, *, max_width: int = 0) -> tuple[bytes, int, int] | None:
        """Zero-latency (`<16ms`) live frame retrieval for Voice / VLM agents."""
        with self._lock:
            if not self._latest_jpeg or (time.perf_counter() - self._frame_ts > 5.0):
                return None
            jpg = self._latest_jpeg
            fw, fh = self._frame_width, self._frame_height
        if max_width and fw > max_width:
            arr = np.frombuffer(jpg, dtype=np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if img is not None:
                ratio = max_width / float(img.shape[1])
                resized = cv2.resize(
                    img,
                    (max_width, max(16, int(round(img.shape[0] * ratio)))),
                    interpolation=cv2.INTER_AREA,
                )
                ok, enc = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
                if ok:
                    return (enc.tobytes(), resized.shape[1], resized.shape[0])
        return (jpg, fw, fh)

    def get_latest_frame_data_url(self, *, max_width: int = 768) -> str | None:
        got = self.get_latest_frame_jpeg(max_width=max_width)
        if not got:
            return None
        return "data:image/jpeg;base64," + base64.b64encode(got[0]).decode("ascii")

    async def calibrate_from_studio(self) -> dict[str, Any]:
        """Query live Roblox Studio Camera.ViewportSize to sharpen auto-crop bounds."""
        luau = (
            "local HttpService = game:GetService('HttpService') "
            "local cam = workspace.CurrentCamera "
            "local vs = cam and cam.ViewportSize or Vector2.new(0, 0) "
            "return HttpService:JSONEncode({w = math.floor(vs.X + 0.5), h = math.floor(vs.Y + 0.5)})"
        )
        vp: tuple[int, int] | None = None
        try:
            res = await self.studio_bridge.execute_luau(luau)
            parsed = _extract_luau_json(res)
            if isinstance(parsed, dict):
                w = int(parsed.get("w") or 0)
                h = int(parsed.get("h") or 0)
                if w >= 200 and h >= 150:
                    vp = (w, h)
        except Exception:
            pass

        with self._lock:
            if vp:
                self._viewport_size = vp
            self._auto_crop_ts = 0.0
        self.boost_activity(2.0)
        return self.status()

    def _register_client(self, ws: Any) -> None:
        with self._lock:
            if self._idle_stop_timer is not None:
                self._idle_stop_timer.cancel()
                self._idle_stop_timer = None
            self._clients.add(ws)
            need_start = not self._running
        self.boost_activity(3.0)
        if need_start:
            self.start()

    def _unregister_client(self, ws: Any) -> None:
        with self._lock:
            self._clients.discard(ws)
            empty = len(self._clients) == 0
            if empty and self._idle_stop_timer is None:
                self._idle_stop_timer = threading.Timer(2.5, self._stop_if_idle)
                self._idle_stop_timer.daemon = True
                self._idle_stop_timer.start()

    def _stop_if_idle(self) -> None:
        with self._lock:
            self._idle_stop_timer = None
            if self._clients:
                return
        self.stop()

    def start(self) -> None:
        with self._lock:
            if self._running and self._thread and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._running = True
            self._last_error = ""
            self._thread = threading.Thread(target=self._capture_loop, name="ViewportStream", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self.stop_turntable()
        ctrl = None
        with self._lock:
            ctrl = self._wgc_control
            self._wgc_control = None
            self._running = False
            self._backend = "idle"
            self._bump_generation_locked()
        if ctrl is not None:
            try:
                ctrl.stop()
            except Exception:
                pass
        with self._frame_cond:
            self._frame_cond.notify_all()

    def _effective_fps_locked(self, now: float) -> int:
        if not self._smart_throttle or self._turntable_active or now < self._boost_until_ts:
            self._is_throttled = False
            return self._target_fps
        if now - self._last_motion_ts > 1.25:
            self._is_throttled = True
            return self._idle_fps
        self._is_throttled = False
        return self._target_fps

    def _ingest_bgr_frame(self, frame_bgr: np.ndarray, t_start: float) -> None:
        if frame_bgr is None or frame_bgr.size == 0:
            return
        fh, fw = frame_bgr.shape[:2]
        if fw < 64 or fh < 64:
            return

        now = time.perf_counter()
        with self._lock:
            crop_mode = self._crop_mode
            need_recalib = self._backend != "studio_preview" and crop_mode == "auto" and (now - self._auto_crop_ts > 4.0)
            vp_size = self._viewport_size
            quality = self._quality
            max_width = self._max_width

        if need_recalib:
            detected = detect_studio_3d_crop_rect(frame_bgr, vp_size)
            with self._lock:
                self._auto_crop = detected
                self._auto_crop_ts = now

        with self._lock:
            cx, cy, cw, ch = self._active_crop_locked()

        x1 = max(0, min(fw - 16, int(round(cx * fw))))
        y1 = max(0, min(fh - 16, int(round(cy * fh))))
        x2 = max(x1 + 16, min(fw, int(round((cx + cw) * fw))))
        y2 = max(y1 + 16, min(fh, int(round((cy + ch) * fh))))
        cropped = frame_bgr[y1:y2, x1:x2]

        tiny = cv2.resize(cropped, (64, 36), interpolation=cv2.INTER_AREA)
        tiny_gray = cv2.cvtColor(tiny, cv2.COLOR_BGR2GRAY)
        with self._lock:
            if self._prev_tiny_gray is not None and self._prev_tiny_gray.shape == tiny_gray.shape:
                diff = float(np.abs(tiny_gray.astype(np.int16) - self._prev_tiny_gray.astype(np.int16)).mean())
                if diff > 1.15:
                    self._last_motion_ts = now
            else:
                self._last_motion_ts = now
            self._prev_tiny_gray = tiny_gray

        with self._lock:
            still_for = now - self._last_motion_ts
            adaptive = self._adaptive_hd
            q_preset = self._quality_preset
            if still_for < self._still_hd_delay:
                self._hd_refined = False
                if adaptive and q_preset != "hd":
                    max_width = min(max_width, 960)
                    quality = min(quality, 68)
            elif adaptive and not self._hd_refined:
                max_width = max(max_width, 1600)
                quality = max(quality, 92)
                self._hd_refined = True

        ch_px, cw_px = cropped.shape[:2]
        if cw_px > max_width:
            ratio = max_width / float(cw_px)
            cropped = cv2.resize(
                cropped,
                (max_width, max(16, int(round(ch_px * ratio)))),
                interpolation=cv2.INTER_AREA,
            )
            ch_px, cw_px = cropped.shape[:2]

        ok, enc = cv2.imencode(".jpg", cropped, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
        if not ok:
            return
        jpg_bytes = enc.tobytes()
        dt_ms = (time.perf_counter() - t_start) * 1000.0

        captured_wall = time.time()
        frame_hash = hashlib.sha256(jpg_bytes).hexdigest()
        with self._lock:
            self._last_error = ""
            self._latest_jpeg = jpg_bytes
            self._frame_id += 1
            fid = self._frame_id
            self._frame_ts = now
            self._frame_width = cw_px
            self._frame_height = ch_px
            self._capture_ms = dt_ms
            now_mono = time.monotonic()
            cam_fresh = (
                isinstance(self._latest_camera, dict)
                and self._latest_camera_ts > 0.0
                and (now_mono - self._latest_camera_ts) <= 0.35
            )
            cam_snap = dict(self._latest_camera) if cam_fresh else None
            cam_measured = bool(cam_snap is not None and is_complete_camera(cam_snap)[0])
            cam_age_ms = round(max(0.0, (now_mono - self._latest_camera_ts) * 1000.0), 2) if cam_fresh else None
            cam_wall = (
                (self._latest_camera_wall_ts if self._latest_camera_wall_ts > 0.0 else max(0.0, captured_wall - max(0.0, now_mono - self._latest_camera_ts)))
                if cam_fresh
                else None
            )
            rec = {
                "frameId": fid,
                "generation": self._generation,
                "sourceSequence": fid,
                "renderedFrameSeq": fid,
                "frameHash": frame_hash,
                "jpeg": jpg_bytes,
                "imageSizePx": [cw_px, ch_px],
                "originalSizePx": [fw, fh],
                "cropRectPx": [x1, y1, x2 - x1, y2 - y1],
                "capturedAt": captured_wall,
                "cameraCapturedAt": cam_wall,
                "cameraAgeMs": cam_age_ms,
                "backend": self._backend,
                "camera": cam_snap,
                "cameraMeasured": cam_measured,
                "alignment": "camera_aligned" if cam_measured else "image_only",
            }
            self._frame_ring[fid] = rec
            self._frame_ring_order.append(fid)
            while len(self._frame_ring_order) > self._frame_ring_max:
                old_id = self._frame_ring_order.pop(0)
                self._frame_ring.pop(old_id, None)
            self._fps_timestamps.append(now)
            cutoff = now - 1.5
            self._fps_timestamps = [t for t in self._fps_timestamps if t >= cutoff]
            if len(self._fps_timestamps) >= 2:
                span = self._fps_timestamps[-1] - self._fps_timestamps[0]
                if span > 0.05:
                    self._measured_fps = (len(self._fps_timestamps) - 1) / span
        with self._frame_cond:
            self._frame_cond.notify_all()

    def _capture_loop(self) -> None:
        while not self._stop_event.is_set():
            win = find_roblox_studio_window()
            with self._lock:
                self._window_info = win
            if not win.get("found"):
                had_win = False
                with self._lock:
                    had_win = self._last_window_hwnd is not None
                    self._backend = "waiting_studio"
                    self._measured_fps = 0.0
                if had_win:
                    self.handle_studio_disconnect("studio_window_lost")
                self._stop_event.wait(0.8)
                continue
            if win.get("minimized"):
                with self._lock:
                    if self._last_window_hwnd is not None and self._backend != "studio_minimized":
                        self._bump_generation_locked()
                    self._backend = "studio_minimized"
                    self._measured_fps = 0.0
                self._stop_event.wait(0.8)
                continue

            hwnd = int(win["hwnd"])
            pid = int(win.get("pid") or 0)
            win_switched = False
            switch_id = ""
            with self._lock:
                win_switched = (
                    (self._last_window_hwnd is not None and self._last_window_hwnd != hwnd)
                    or (self._last_window_pid is not None and pid and self._last_window_pid != pid)
                )
                self._last_window_hwnd = hwnd
                self._last_window_pid = pid or None
                if win_switched:
                    if not self._studio_id:
                        switch_id = f"win:{hwnd}:{pid}"
                    else:
                        self._bump_generation_locked()
            if win_switched and switch_id:
                self.notify_studio_switched(switch_id)
            if os.name == "nt":
                if not self._run_win_wgc_session(hwnd):
                    self._run_win_printwindow_session(hwnd)
            elif sys.platform == "darwin":
                self._run_macos_quartz_session(hwnd)
            else:
                self._stop_event.wait(1.0)

        with self._lock:
            self._running = False
            self._backend = "idle"
            self._measured_fps = 0.0

    def _run_win_wgc_session(self, hwnd: int) -> bool:
        try:
            import windows_capture
        except ImportError:
            return False

        last_push = 0.0
        got_any_frame = False

        try:
            cap = windows_capture.WindowsCapture(
                cursor_capture=False,
                draw_border=None,
                window_hwnd=hwnd,
            )

            @cap.event
            def on_frame_arrived(frame: Any, control: Any) -> None:
                nonlocal last_push, got_any_frame
                now = time.perf_counter()
                with self._lock:
                    self._wgc_control = control
                    eff_fps = self._effective_fps_locked(now)
                if self._stop_event.is_set():
                    control.stop()
                    return
                min_interval = 1.0 / max(4, eff_fps)
                if now - last_push < min_interval * 0.88:
                    return
                last_push = now
                t0 = time.perf_counter()
                try:
                    buf = frame.frame_buffer
                    if buf is not None and buf.ndim == 3 and buf.shape[2] >= 3:
                        bgr = np.ascontiguousarray(buf[:, :, :3])
                        got_any_frame = True
                        self._ingest_bgr_frame(bgr, t0)
                except Exception as exc:
                    with self._lock:
                        self._last_error = f"wgc_frame_err: {exc}"

            @cap.event
            def on_closed() -> None:
                with self._lock:
                    self._wgc_control = None

            with self._lock:
                self._backend = "wgc"
                self._last_error = ""
            cap.start()
            return got_any_frame or self._stop_event.is_set()
        except Exception as exc:
            with self._lock:
                self._last_error = f"wgc_fallback: {exc}"
                self._wgc_control = None
            return False

    def _run_win_printwindow_session(self, hwnd: int) -> None:
        try:
            import win32gui
            import win32ui
        except ImportError:
            self._stop_event.wait(1.0)
            return

        with self._lock:
            self._backend = "printwindow"

        while not self._stop_event.is_set():
            if not win32gui.IsWindow(hwnd) or win32gui.IsIconic(hwnd):
                break
            t0 = time.perf_counter()
            try:
                l, t, r, b = win32gui.GetWindowRect(hwnd)
                w, h = r - l, b - t
                if w < 100 or h < 100:
                    self._stop_event.wait(0.3)
                    continue
                # ExitStack unwinds each resource even if an earlier cleanup fails.
                with contextlib.ExitStack() as cleanup:
                    hdc = win32gui.GetWindowDC(hwnd)
                    cleanup.callback(win32gui.ReleaseDC, hwnd, hdc)
                    mfc_dc = win32ui.CreateDCFromHandle(hdc)
                    # The window DC is borrowed. Only the compatible DC is owned.
                    if hasattr(mfc_dc, "Detach"):
                        cleanup.callback(mfc_dc.Detach)
                    save_dc = mfc_dc.CreateCompatibleDC()
                    cleanup.callback(save_dc.DeleteDC)
                    bmp = win32ui.CreateBitmap()
                    bmp.CreateCompatibleBitmap(mfc_dc, w, h)
                    cleanup.callback(win32gui.DeleteObject, bmp.GetHandle())
                    old_bmp = save_dc.SelectObject(bmp)
                    cleanup.callback(save_dc.SelectObject, old_bmp)
                    ok = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 2)
                    if ok:
                        bits = bmp.GetBitmapBits(True)
                        arr = np.frombuffer(bits, dtype=np.uint8).reshape((h, w, 4))
                        bgr = np.ascontiguousarray(arr[:, :, :3])
                        self._ingest_bgr_frame(bgr, t0)
            except Exception as exc:
                with self._lock:
                    self._last_error = f"pw_err: {exc}"
                break

            with self._lock:
                interval = 1.0 / max(4, self._effective_fps_locked(time.perf_counter()))
            self._stop_event.wait(max(0.002, interval - (time.perf_counter() - t0)))

    async def _studio_preview_frame(self) -> None:
        start = time.perf_counter()
        raw = await self.studio_bridge.capture_edit_viewport()
        frame = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None or min(frame.shape[:2]) < 64:
            raise RuntimeError("Studio 视口图像无效")
        if self._stop_event.is_set():
            return
        with self._lock:
            self._backend = "studio_preview"
        self._ingest_bgr_frame(frame, start)

    def _preview_when_capture_unavailable(self) -> None:
        # Dedicated capture thread. Keep a single request in flight and leave
        # gaps for picks and edits on the shared Studio bridge.
        with self._lock:
            self._measured_fps = 0.0
            self._fps_timestamps.clear()
        for _ in range(8):
            with self._lock:
                if not self._clients or self._stop_event.is_set():
                    break
            try:
                asyncio.run(self._studio_preview_frame())
            except Exception as exc:
                with self._lock:
                    self._backend = "macos_capture_unavailable"
                    self._latest_jpeg = b""
                    self._last_error = str(exc)[:140]
                self._stop_event.wait(1.5)
                return
            with self._lock:
                active = time.perf_counter() < self._boost_until_ts
            if self._stop_event.wait(0.5 if active else 1.5):
                return
        self._stop_event.wait(0.1)

    def _run_macos_quartz_session(self, window_id: int) -> None:
        try:
            import Quartz  # type: ignore
        except ImportError:
            self._preview_when_capture_unavailable()
            return

        while not self._stop_event.is_set():
            t0 = time.perf_counter()
            try:
                cg_img = Quartz.CGWindowListCreateImage(
                    Quartz.CGRectNull,
                    Quartz.kCGWindowListOptionIncludingWindow,
                    int(window_id),
                    Quartz.kCGWindowImageBoundsIgnoreFraming,
                )
                if cg_img is None:
                    raise RuntimeError("Studio window unavailable")
                w = Quartz.CGImageGetWidth(cg_img)
                h = Quartz.CGImageGetHeight(cg_img)
                bpr = Quartz.CGImageGetBytesPerRow(cg_img)
                data_provider = Quartz.CGImageGetDataProvider(cg_img)
                raw = Quartz.CGDataProviderCopyData(data_provider)
                arr = np.frombuffer(raw, dtype=np.uint8).reshape((h, bpr // 4, 4))[:, :w, :]
                bgr = np.ascontiguousarray(arr[:, :, :3])
                with self._lock:
                    self._backend = "macos_quartz"
                self._ingest_bgr_frame(bgr, t0)
            except Exception:
                self._preview_when_capture_unavailable()
                break

            with self._lock:
                interval = 1.0 / max(4, self._effective_fps_locked(time.perf_counter()))
            self._stop_event.wait(max(0.004, interval - (time.perf_counter() - t0)))

    # ------------------------------------------------------------------
    # 360 Turntable Showcase Loop
    # ------------------------------------------------------------------
    def start_turntable(self, deg_per_sec: float = 20.0) -> None:
        self.stop_turntable()
        self._turntable_active = True
        self.boost_activity(30.0)
        self.set_hud_banner("🎬 360° 展台环绕中 · 说“停”可定格")

        async def _spin() -> None:
            step_dt = 0.12
            step_deg = float(deg_per_sec) * step_dt
            try:
                while self._turntable_active:
                    self.boost_activity(2.0)
                    await self.control_camera(action="orbit", yaw_deg=step_deg, pitch_deg=0.0, keep_turntable=True)
                    await asyncio.sleep(step_dt)
            except asyncio.CancelledError:
                pass
            finally:
                self._turntable_active = False

        try:
            loop = asyncio.get_running_loop()
            self._turntable_task = loop.create_task(_spin())
        except RuntimeError:
            self._turntable_active = False

    def stop_turntable(self) -> None:
        was = self._turntable_active
        self._turntable_active = False
        if self._turntable_task and not self._turntable_task.done():
            self._turntable_task.cancel()
        self._turntable_task = None
        if was:
            self.set_hud_banner("⏹ 已定格当前机位")

    # ------------------------------------------------------------------
    # Real-Time Studio Camera Control (Orbit / Zoom / Pan / Preset)
    # ------------------------------------------------------------------
    def _load_bookmarks(self) -> dict[int, dict[str, Any]]:
        try:
            if self._bookmarks_file.exists():
                raw = json.loads(self._bookmarks_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return {int(k): {**v, "slot": int(k)} for k, v in raw.items() if str(k).isdigit() and 1 <= int(k) <= 6 and isinstance(v, dict)}
        except Exception:
            pass
        return {}

    def _persist_bookmarks(self) -> None:
        try:
            self._bookmarks_file.parent.mkdir(parents=True, exist_ok=True)
            self._bookmarks_file.write_text(json.dumps({str(k): v for k, v in sorted(self._bookmarks.items())}, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def list_bookmarks(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(self._bookmarks[k]) for k in sorted(self._bookmarks.keys())]

    def delete_bookmark(self, slot: int) -> dict[str, Any]:
        with self._lock:
            removed = self._bookmarks.pop(int(slot), None)
        self._persist_bookmarks()
        return {"ok": removed is not None, "slot": int(slot), "bookmarks": self.list_bookmarks()}

    async def save_bookmark(self, slot: int | None = None, label: str = "") -> dict[str, Any]:
        with self._lock:
            if slot is None or not (1 <= int(slot) <= 6):
                slot = next((i for i in range(1, 7) if i not in self._bookmarks), 1)
            slot = int(slot)
        luau = """
local HttpService = game:GetService("HttpService")
local cam = workspace.CurrentCamera
if not cam then return "NO_CAMERA" end
local p, f = cam.CFrame.Position, cam.Focus.Position
return HttpService:JSONEncode({pos={p.X,p.Y,p.Z}, focus={f.X,f.Y,f.Z}, fov=cam.FieldOfView})
"""
        try:
            res = await self.studio_bridge.execute_luau(luau)
            data = _extract_luau_json(res)
            if not isinstance(data, dict) or not data.get("pos"):
                return {"ok": False, "error": "无法读取 Studio 当前镜头位置"}
            bm = {
                "slot": slot,
                "label": (label or "").strip()[:32] or f"机位 {slot}",
                "pos": [round(float(x), 3) for x in data["pos"][:3]],
                "focus": [round(float(x), 3) for x in (data.get("focus") or [0, 0, 0])[:3]],
                "fov": round(float(data.get("fov") or 70.0), 1),
                "savedAt": int(time.time()),
            }
            with self._lock:
                self._bookmarks[slot] = bm
            self._persist_bookmarks()
            self.set_hud_banner(f"已保存 {slot} 号机位「{bm['label']}」")
            return {"ok": True, "bookmark": bm, "bookmarks": self.list_bookmarks()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    async def goto_bookmark(self, slot: int | None = None, query: str = "") -> dict[str, Any]:
        q = (query or "").strip().lower()
        with self._lock:
            bm = self._bookmarks.get(int(slot)) if slot and 1 <= int(slot) <= 6 else None
            if bm is None and q:
                bm = next((v for v in self._bookmarks.values() if q in str(v.get("label") or "").lower()), None)
        if bm is None:
            return {"ok": False, "error": f"未找到机位 {slot or query or ''}"}
        self.boost_activity(2.5)
        px, py, pz = bm["pos"]
        fx, fy, fz = bm["focus"]
        fov = float(bm.get("fov") or 70.0)
        luau = f"""
local cam = workspace.CurrentCamera
if not cam then return "NO_CAMERA" end
local sp, sf, sfov = cam.CFrame.Position, cam.Focus.Position, cam.FieldOfView
local tp, tf, tfov = Vector3.new({px},{py},{pz}), Vector3.new({fx},{fy},{fz}), {fov}
for i = 1, 6 do
    local a = 1 - (1 - i / 6) ^ 3
    local cp, cf = sp:Lerp(tp, a), sf:Lerp(tf, a)
    cam.CFrame = CFrame.lookAt(cp, cf)
    cam.Focus = CFrame.new(cf)
    cam.FieldOfView = sfov + (tfov - sfov) * a
    if i < 6 then task.wait(0.016) end
end
return "OK"
"""
        try:
            await self.studio_bridge.execute_luau(luau)
            asyncio.create_task(self.refresh_tracking_boxes())
            self.set_hud_banner(f"已切到 {bm['slot']} 号机位「{bm['label']}」")
            return {"ok": True, "bookmark": bm}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    async def control_camera(
        self,
        *,
        action: str,
        yaw_deg: float = 0.0,
        pitch_deg: float = 0.0,
        delta: float = 0.0,
        dx: float = 0.0,
        dy: float = 0.0,
        forward: float = 0.0,
        right: float = 0.0,
        up: float = 0.0,
        preset: str = "",
        keep_turntable: bool = False,
    ) -> dict[str, Any]:
        act = (action or "").strip().lower()
        if act == "turntable_start":
            self.start_turntable(deg_per_sec=float(yaw_deg) if yaw_deg else 20.0)
            return {"ok": True, "action": act, "turntableActive": True}
        if act == "turntable_stop":
            self.stop_turntable()
            return {"ok": True, "action": act, "turntableActive": False}

        if not keep_turntable and self._turntable_active:
            self.stop_turntable()

        self.boost_activity(2.5)

        if act == "orbit":
            yaw_rad = math.radians(max(-180.0, min(180.0, float(yaw_deg))))
            pitch_rad = math.radians(max(-75.0, min(75.0, float(pitch_deg))))
            luau = f"""
local cam = workspace.CurrentCamera
if not cam then return "NO_CAMERA" end
local focus = cam.Focus.Position
local offset = cam.CFrame.Position - focus
local dist = math.max(3, offset.Magnitude)
if dist > 450 then
    focus = cam.CFrame.Position + cam.CFrame.LookVector * 32
    offset = cam.CFrame.Position - focus
    dist = offset.Magnitude
end
local horiz = math.sqrt(offset.X * offset.X + offset.Z * offset.Z)
local curYaw = math.atan2(offset.X, offset.Z)
local curPitch = math.atan2(offset.Y, math.max(0.001, horiz))
local newYaw = curYaw + ({yaw_rad:.6f})
local newPitch = math.clamp(curPitch + ({pitch_rad:.6f}), -1.38, 1.38)
local cosP = math.cos(newPitch)
local newOffset = Vector3.new(math.sin(newYaw) * cosP, math.sin(newPitch), math.cos(newYaw) * cosP) * dist
local newPos = focus + newOffset
cam.CFrame = CFrame.lookAt(newPos, focus)
cam.Focus = CFrame.new(focus)
return "OK"
"""
        elif act == "zoom":
            d = max(-100.0, min(100.0, float(delta)))
            luau = f"""
local cam = workspace.CurrentCamera
if not cam then return "NO_CAMERA" end
local focus = cam.Focus.Position
local dir = cam.CFrame.LookVector
local newPos = cam.CFrame.Position + dir * ({d:.4f})
cam.CFrame = CFrame.lookAt(newPos, newPos + dir)
if (newPos - focus).Magnitude > 2.5 then
    cam.Focus = CFrame.new(focus)
end
return "OK"
"""
        elif act == "pan":
            rx = max(-100.0, min(100.0, float(dx)))
            ry = max(-100.0, min(100.0, float(dy)))
            luau = f"""
local cam = workspace.CurrentCamera
if not cam then return "NO_CAMERA" end
local dist = (cam.CFrame.Position - cam.Focus.Position).Magnitude
local scale = math.clamp(dist / 35, 0.25, 6.0)
local shift = (cam.CFrame.RightVector * ({rx:.4f}) + cam.CFrame.UpVector * ({ry:.4f})) * scale
cam.CFrame = cam.CFrame + shift
cam.Focus = cam.Focus + shift
return "OK"
"""
        elif act == "fly":
            fwd = max(-160.0, min(160.0, float(forward)))
            rgt = max(-160.0, min(160.0, float(right)))
            upv = max(-160.0, min(160.0, float(up)))
            luau = f"""
local cam = workspace.CurrentCamera
if not cam then return "NO_CAMERA" end
local shift = cam.CFrame.LookVector * ({fwd:.4f}) + cam.CFrame.RightVector * ({rgt:.4f}) + Vector3.new(0, {upv:.4f}, 0)
cam.CFrame = cam.CFrame + shift
cam.Focus = cam.Focus + shift
return "OK"
"""
        elif act == "focus_selected":
            luau = """
local Selection = game:GetService("Selection")
local cam = workspace.CurrentCamera
if not cam then return "NO_CAMERA" end
local items = Selection:Get()
local minV = Vector3.new(math.huge, math.huge, math.huge)
local maxV = Vector3.new(-math.huge, -math.huge, -math.huge)
local found = false
for _, inst in ipairs(items) do
    if inst:IsA("Model") then
        local cf, sz = inst:GetBoundingBox()
        minV = Vector3.new(math.min(minV.X, cf.X - sz.X/2), math.min(minV.Y, cf.Y - sz.Y/2), math.min(minV.Z, cf.Z - sz.Z/2))
        maxV = Vector3.new(math.max(maxV.X, cf.X + sz.X/2), math.max(maxV.Y, cf.Y + sz.Y/2), math.max(maxV.Z, cf.Z + sz.Z/2))
        found = true
    elseif inst:IsA("BasePart") then
        local cf, sz = inst.CFrame, inst.Size
        minV = Vector3.new(math.min(minV.X, cf.X - sz.X/2), math.min(minV.Y, cf.Y - sz.Y/2), math.min(minV.Z, cf.Z - sz.Z/2))
        maxV = Vector3.new(math.max(maxV.X, cf.X + sz.X/2), math.max(maxV.Y, cf.Y + sz.Y/2), math.max(maxV.Z, cf.Z + sz.Z/2))
        found = true
    end
end
if not found then return "NOTHING_SELECTED" end
local center = (minV + maxV) * 0.5
local radius = math.max(5, (maxV - minV).Magnitude * 0.88)
local pos = center + Vector3.new(radius * 0.72, radius * 0.48, radius * 0.72)
cam.CFrame = CFrame.lookAt(pos, center)
cam.Focus = CFrame.new(center)
return "OK"
"""
        elif act == "preset":
            p = (preset or "hero_34").strip().lower()
            presets = {
                "hero_34": (0.75, 0.48, 0.75, 1.0),
                "overview_45": (0.85, 0.98, 0.85, 1.65),
                "top_down": (0.04, 1.85, 0.04, 1.85),
                "front": (0.0, 0.22, 1.0, 1.0),
                "back": (0.0, 0.25, -1.0, 1.0),
                "side_left": (-1.0, 0.25, 0.0, 1.0),
                "side_right": (1.0, 0.25, 0.0, 1.0),
                "closeup": (0.55, 0.25, 0.55, 0.55),
                "first_person": (0.0, 0.08, 1.0, 0.42),
                "reset": (0.72, 0.52, 0.72, 1.0),
            }
            ox, oy, oz, mult = presets.get(p, presets["hero_34"])
            luau = f"""
local cam = workspace.CurrentCamera
if not cam then return "NO_CAMERA" end
local focus = cam.Focus.Position
local baseDist = math.clamp((cam.CFrame.Position - focus).Magnitude, 12, 140)
local dist = baseDist * ({mult:.3f})
local dir = Vector3.new({ox:.3f}, {oy:.3f}, {oz:.3f}).Unit
local pos = focus + dir * dist
cam.CFrame = CFrame.lookAt(pos, focus)
cam.Focus = CFrame.new(focus)
return "OK"
"""
        else:
            return {"ok": False, "error": f"Unsupported camera action: {act}"}

        try:
            res = await self.studio_bridge.execute_luau(luau)
            if not keep_turntable:
                asyncio.create_task(self.refresh_tracking_boxes())
            return {"ok": True, "action": act, "preset": preset, "studioResult": res}
        except Exception as exc:
            return {"ok": False, "action": act, "error": str(exc)}

    # ------------------------------------------------------------------
    # Live 3D Raycast Pick + WorldToViewportPoint Tracking Overlay
    # ------------------------------------------------------------------
    _cameras_drifted = staticmethod(cameras_drifted)

    async def pick_at_uv(
        self,
        u: float,
        v: float,
        *,
        frame_id: int | None = None,
        generation: int | None = None,
        sync_selection: bool = False,
        subimage_point_px: list[float] | tuple[float, float] | None = None,
        viewport_rect_px: list[float] | tuple[float, float, float, float] | None = None,
        crop_rect_px: list[float] | tuple[float, float, float, float] | None = None,
        subimage_size_px: list[int] | tuple[int, int] | None = None,
        content_rect_px: list[float] | tuple[float, float, float, float] | None = None,
        screen_point_px: list[float] | tuple[float, float] | None = None,
        window_origin_px: list[float] | tuple[float, float] | None = None,
        dpi_scale: float = 1.0,
        point_in_logical_px: bool = False,
        max_frame_age_sec: float | None = None,
        studio_id: str | None = None,
        _preallocated_ticket: tuple[int, int, int] | None = None,
    ) -> dict[str, Any]:
        """Cast a 3D ray from normalized (u, v) on the live canvas, returning 3-tier hierarchy & 2D boxes (read-only by default)."""
        if _preallocated_ticket is not None:
            start_gen, start_epoch, req_seq = _preallocated_ticket
        else:
            with self._lock:
                start_gen = self._generation
                start_epoch = self._selection_epoch
                self._selection_request_seq += 1
                req_seq = self._selection_request_seq
                self._pending_pick_seq = req_seq
        try:
            bound: dict[str, Any] | None = None
            if frame_id is not None:
                auth = self.is_frame_write_authorized(
                    frame_id,
                    generation=generation,
                    max_age_sec=float(max_frame_age_sec) if (max_frame_age_sec is not None and max_frame_age_sec > 0) else 0.0,
                    studio_id=studio_id,
                    check_live_camera=False,
                )
                if not auth.get("authorized"):
                    reason_code = str(auth.get("reasonCode") or "STALE_FRAME")
                    if reason_code == "GENERATION_MISMATCH":
                        reason_code = "STALE_FRAME"
                    out_err: dict[str, Any] = {
                        "ok": False,
                        "writeAuthorized": False,
                        "errorCode": reason_code,
                        "error": f"Frame {frame_id} failed pick authorization ({reason_code})",
                        "frameId": frame_id,
                        "generation": generation,
                    }
                    if auth.get("missingFields"):
                        out_err["missingFields"] = auth["missingFields"]
                    if auth.get("alignment"):
                        out_err["alignment"] = auth["alignment"]
                    return out_err
                bound = self.get_frame(frame_id, generation=generation)
                if bound is None:
                    return {
                        "ok": False,
                        "writeAuthorized": False,
                        "errorCode": "STALE_FRAME",
                        "error": f"Frame {frame_id} is unavailable or stream generation changed",
                        "frameId": frame_id,
                        "generation": generation,
                    }
            if screen_point_px is not None or subimage_point_px is not None:
                orig_sz = (bound or {}).get("originalSizePx") or [max(1, self._frame_width), max(1, self._frame_height)]
                bound_crop = (bound or {}).get("cropRectPx")
                crop_r = crop_rect_px or bound_crop or [0, 0, orig_sz[0], orig_sz[1]]
                if crop_rect_px is not None and bound_crop is not None and len(bound_crop) == 4 and len(crop_rect_px) == 4:
                    bx, by, bw, bh = (float(bound_crop[i]) for i in range(4))
                    cx, cy, cw, ch = (float(crop_rect_px[i]) for i in range(4))
                    if cx < bx - 1.0 or cy < by - 1.0 or (cx + cw) > (bx + bw + 1.0) or (cy + ch) > (by + bh + 1.0):
                        return {
                            "ok": False,
                            "writeAuthorized": False,
                            "errorCode": "CROP_CHANGED",
                            "error": "Requested cropRectPx lies outside the captured frame crop bounds",
                            "frameId": frame_id,
                            "generation": generation,
                        }
                vp_r = viewport_rect_px or crop_r
                sub_sz = subimage_size_px or (bound or {}).get("imageSizePx") or [max(1, self._frame_width), max(1, self._frame_height)]
                if screen_point_px is not None:
                    mapped = map_screen_point_to_viewport_uv(
                        screen_point_px,
                        window_origin_px=window_origin_px if window_origin_px is not None else (0.0, 0.0),
                        original_size_px=orig_sz,
                        viewport_rect_px=vp_r,
                        crop_rect_px=crop_r,
                        subimage_size_px=sub_sz,
                        content_rect_px=content_rect_px,
                        dpi_scale=dpi_scale,
                        point_in_logical_px=point_in_logical_px,
                    )
                else:
                    assert subimage_point_px is not None
                    mapped = map_subimage_point_to_viewport_uv(
                        subimage_point_px,
                        original_size_px=orig_sz,
                        viewport_rect_px=vp_r,
                        crop_rect_px=crop_r,
                        subimage_size_px=sub_sz,
                        content_rect_px=content_rect_px,
                        dpi_scale=dpi_scale,
                        point_in_logical_px=point_in_logical_px,
                    )
                if not mapped.get("ok"):
                    return {**mapped, "writeAuthorized": False}
                uv_pair = mapped["uv"]
                u = float(uv_pair[0])
                v = float(uv_pair[1])
            u = max(0.0, min(1.0, float(u)))
            v = max(0.0, min(1.0, float(v)))
            self.boost_activity(3.0)
            selection_stmt = "Selection:Set({target})" if sync_selection else "-- read-only highlight: do not mutate Studio Selection"
            return await self._pick_at_uv_exec(
                u,
                v,
                bound=bound,
                frame_id=frame_id,
                generation=generation,
                sync_selection=sync_selection,
                selection_stmt=selection_stmt,
                start_gen=start_gen,
                start_epoch=start_epoch,
                req_seq=req_seq,
            )
        finally:
            self.cancel_pending_pick(req_seq)

    async def _pick_at_uv_exec(
        self,
        u: float,
        v: float,
        *,
        bound: dict[str, Any] | None,
        frame_id: int | None,
        generation: int | None,
        sync_selection: bool,
        selection_stmt: str,
        start_gen: int,
        start_epoch: int,
        req_seq: int,
    ) -> dict[str, Any]:
        luau = f"""
local HttpService = game:GetService("HttpService")
local Selection = game:GetService("Selection")
local cam = workspace.CurrentCamera
if not cam then return HttpService:JSONEncode({{ok = false, error = "NO_CAMERA"}}) end
local vs = cam.ViewportSize
local camInfo = {{
    position = {{cam.CFrame.Position.X, cam.CFrame.Position.Y, cam.CFrame.Position.Z}},
    lookVector = {{cam.CFrame.LookVector.X, cam.CFrame.LookVector.Y, cam.CFrame.LookVector.Z}},
    fov = cam.FieldOfView,
    viewportSize = {{vs.X, vs.Y}},
}}
local ray = cam:ViewportPointToRay(vs.X * {u:.6f}, vs.Y * {v:.6f})
local params = RaycastParams.new()
params.FilterType = Enum.RaycastFilterType.Exclude
local hit = workspace:Raycast(ray.Origin, ray.Direction * 2000, params)
if not hit or not hit.Instance then
    return HttpService:JSONEncode({{ok = false, error = "MISS", camera = camInfo}})
end
local function _instHandle(obj)
    if not obj then return "" end
    local okDbg, dbg = pcall(function() return obj:GetDebugId(32) end)
    if okDbg and type(dbg) == "string" and #dbg > 0 then return "debug:" .. dbg end
    return ""
end
local function _gcId(obj)
    if not obj then return "" end
    local okG, g = pcall(function() return obj:GetAttribute("GameCraftObjectId") end)
    if okG and type(g) == "string" and #g > 0 then return g end
    local okAttr, attr = pcall(function() return obj:GetAttribute("gc_id") end)
    if okAttr and type(attr) == "string" and #attr > 0 then return attr end
    local h = _instHandle(obj)
    if #h > 0 then return h end
    return obj:GetFullName()
end
local function _projectBox(o)
    if not o then return nil end
    local c, s
    if o:IsA("Model") then
        local okB, bc, bs = pcall(function() return o:GetBoundingBox() end)
        if okB and bs then c, s = bc, bs end
    elseif o:IsA("BasePart") then
        c, s = o.CFrame, o.Size
    end
    if not c or not s then return nil end
    local hx, hy, hz = s.X * 0.5, s.Y * 0.5, s.Z * 0.5
    local minU, minV, maxU, maxV = 1, 1, 0, 0
    local anyIn = false
    for _, sx in ipairs({{-1, 1}}) do
        for _, sy in ipairs({{-1, 1}}) do
            for _, szs in ipairs({{-1, 1}}) do
                local wp = c:PointToWorldSpace(Vector3.new(sx * hx, sy * hy, szs * hz))
                local sp = cam:WorldToViewportPoint(wp)
                if sp.Z > 0 then
                    anyIn = true
                    local pu = sp.X / math.max(1, vs.X)
                    local pv = sp.Y / math.max(1, vs.Y)
                    minU = math.min(minU, pu)
                    minV = math.min(minV, pv)
                    maxU = math.max(maxU, pu)
                    maxV = math.max(maxV, pv)
                end
            end
        end
    end
    if not anyIn then return nil end
    return {{
        u1 = math.clamp(minU, 0, 1),
        v1 = math.clamp(minV, 0, 1),
        u2 = math.clamp(maxU, 0, 1),
        v2 = math.clamp(maxV, 0, 1),
    }}
end
local inst = hit.Instance
local nearestModel = inst
local outerModel = inst
local p = inst.Parent
while p and p ~= workspace do
    if p:IsA("Model") then
        if nearestModel == inst then nearestModel = p end
        outerModel = p
        if p:FindFirstChildOfClass("Humanoid") then
            nearestModel = p
            outerModel = p
            break
        end
    end
    p = p.Parent
end
local target = outerModel
{selection_stmt}
local cf, sz
if target:IsA("Model") then
    cf, sz = target:GetBoundingBox()
else
    cf, sz = target.CFrame, target.Size
end
local partBox = _projectBox(inst)
local nearestBox = _projectBox(nearestModel)
local outerBox = _projectBox(outerModel)
return HttpService:JSONEncode({{
    ok = true,
    name = target.Name,
    partName = inst.Name,
    className = target.ClassName,
    fullName = target:GetFullName(),
    instanceId = _gcId(target),
    instanceHandle = _instHandle(target),
    hitPart = inst:GetFullName(),
    hitPartId = _gcId(inst),
    hitPartHandle = _instHandle(inst),
    nearestModel = nearestModel:GetFullName(),
    nearestModelId = _gcId(nearestModel),
    nearestModelHandle = _instHandle(nearestModel),
    outerModel = outerModel:GetFullName(),
    outerModelId = _gcId(outerModel),
    outerModelHandle = _instHandle(outerModel),
    partBox = partBox,
    nearestBox = nearestBox,
    outerBox = outerBox,
    ancestors = {{
        {{level = "part", name = inst.Name, fullName = inst:GetFullName(), className = inst.ClassName, instanceId = _gcId(inst), instanceHandle = _instHandle(inst), box = partBox}},
        {{level = "nearest", name = nearestModel.Name, fullName = nearestModel:GetFullName(), className = nearestModel.ClassName, instanceId = _gcId(nearestModel), instanceHandle = _instHandle(nearestModel), box = nearestBox}},
        {{level = "outer", name = outerModel.Name, fullName = outerModel:GetFullName(), className = outerModel.ClassName, instanceId = _gcId(outerModel), instanceHandle = _instHandle(outerModel), box = outerBox}},
    }},
    selectionSynced = {'true' if sync_selection else 'false'},
    camera = camInfo,
    center = {{cf.X, cf.Y, cf.Z}},
    size = {{sz.X, sz.Y, sz.Z}},
    hitPos = {{hit.Position.X, hit.Position.Y, hit.Position.Z}},
    box = outerBox,
}})
"""
        try:
            res = await self.studio_bridge.execute_luau(luau)
            data = _extract_luau_json(res)
            if bound is not None and isinstance(data, dict):
                live_cam = data.get("camera")
                live_ok, live_missing = is_complete_camera(live_cam)
                if not live_ok:
                    return {
                        "ok": False,
                        "writeAuthorized": False,
                        "errorCode": "CAMERA_METADATA_MISSING",
                        "missingFields": live_missing,
                        "error": "Live Studio camera metadata is missing or incomplete",
                        "frameId": frame_id,
                        "generation": generation,
                    }
                if cameras_drifted(bound.get("camera"), live_cam):
                    return {
                        "ok": False,
                        "writeAuthorized": False,
                        "errorCode": "CAMERA_DRIFTED",
                        "error": "Studio camera moved after the referenced frame was captured",
                        "frameId": frame_id,
                        "generation": generation,
                    }
            def _to_box2d(raw: Any) -> list[float] | None:
                if isinstance(raw, dict) and all(k in raw for k in ("u1", "v1", "u2", "v2")):
                    return [float(raw["u1"]), float(raw["v1"]), float(raw["u2"]), float(raw["v2"])]
                if isinstance(raw, (list, tuple)) and len(raw) == 4:
                    return [float(raw[0]), float(raw[1]), float(raw[2]), float(raw[3])]
                return None
            with self._lock:
                gen_changed = self._generation != start_gen
                if (
                    gen_changed
                    or self._selection_epoch != start_epoch
                    or req_seq != self._selection_request_seq
                ):
                    return {
                        "ok": False,
                        "stale": True,
                        "writeAuthorized": False,
                        "clearHighlight": gen_changed,
                        "errorCode": "STALE_PICK",
                        "error": "Pick result superseded by a newer selection, clear, or stream reset",
                        "frameId": frame_id,
                        "generation": self._generation if gen_changed else generation,
                    }
                current_fid = self._frame_id
                current_rec = self._frame_ring.get(current_fid) if current_fid else None
                current_frame_hash = current_rec.get("frameHash") if isinstance(current_rec, dict) else None
                current_rendered_seq = current_rec.get("renderedFrameSeq", current_fid) if isinstance(current_rec, dict) else current_fid
                same_gen_advanced = bool(frame_id is not None and current_fid and int(current_fid) != int(frame_id))
                if isinstance(data, dict) and isinstance(data.get("camera"), dict):
                    self._latest_camera = dict(data["camera"])
                    self._latest_camera_ts = time.monotonic()
                    self._latest_camera_wall_ts = time.time()
                if isinstance(data, dict) and data.get("ok"):
                    data["selectionSynced"] = bool(sync_selection)
                    focus = {
                        "fullName": data.get("fullName"),
                        "instanceId": data.get("instanceId"),
                        "name": data.get("name"),
                        "className": data.get("className"),
                        "center": data.get("center"),
                        "size": data.get("size"),
                        "region": "",
                        "regionLabel": "",
                    }
                    boxes = []
                    box2d = _to_box2d(data.get("box"))
                    part_box2d = _to_box2d(data.get("partBox"))
                    nearest_box2d = _to_box2d(data.get("nearestBox"))
                    outer_box2d = _to_box2d(data.get("outerBox")) or box2d
                    if box2d is not None:
                        boxes.append({
                            "label": str(data.get("name") or ""),
                            "fullName": str(data.get("fullName") or ""),
                            "instanceId": str(data.get("instanceId") or ""),
                            "size": data.get("size"),
                            "u1": box2d[0],
                            "v1": box2d[1],
                            "u2": box2d[2],
                            "v2": box2d[3],
                            "primary": True,
                        })
                    self._pick_id_seq += 1
                    pick_id = f"pick_{self._generation}_{self._pick_id_seq}"
                    data["pickId"] = pick_id
                    hit_part_path = str(data.get("hitPart") or data.get("fullName") or "")
                    hit_part_id_val = str(data.get("hitPartId") or data.get("instanceId") or "")
                    hit_part_handle_val = str(data.get("hitPartHandle") or data.get("instanceHandle") or "")
                    nearest_path = str(data.get("nearestModel") or data.get("fullName") or "")
                    nearest_id_val = str(data.get("nearestModelId") or data.get("instanceId") or "")
                    nearest_handle_val = str(data.get("nearestModelHandle") or data.get("instanceHandle") or "")
                    outer_path = str(data.get("outerModel") or data.get("fullName") or "")
                    outer_id_val = str(data.get("outerModelId") or data.get("instanceId") or "")
                    outer_handle_val = str(data.get("outerModelHandle") or data.get("instanceHandle") or "")
                    self._verified_picks[pick_id] = {
                        "pickId": pick_id,
                        "generation": self._generation,
                        "frameId": frame_id,
                        "hitPart": hit_part_path,
                        "hitPartId": hit_part_id_val,
                        "hitPartHandle": hit_part_handle_val,
                        "nearestModel": nearest_path,
                        "nearestModelId": nearest_id_val,
                        "nearestModelHandle": nearest_handle_val,
                        "outerModel": outer_path,
                        "outerModelId": outer_id_val,
                        "outerModelHandle": outer_handle_val,
                    }
                    if len(self._verified_picks) > 32:
                        self._verified_picks.pop(next(iter(self._verified_picks)))
                    self._active_focus = focus
                    self._tracking_boxes = boxes
                    self._set_local_highlight_locked(
                        {
                            "pickId": pick_id,
                            "instanceId": data.get("instanceId"),
                            "instanceHandle": data.get("instanceHandle") or "",
                            "name": data.get("name"),
                            "fullName": data.get("fullName"),
                            "className": data.get("className"),
                            "hitPart": hit_part_path,
                            "hitPartId": hit_part_id_val,
                            "hitPartHandle": hit_part_handle_val,
                            "nearestModel": nearest_path,
                            "nearestModelId": nearest_id_val,
                            "nearestModelHandle": nearest_handle_val,
                            "outerModel": outer_path,
                            "outerModelId": outer_id_val,
                            "outerModelHandle": outer_handle_val,
                            "level": "outer",
                            "box2d": outer_box2d,
                            "partBox2d": part_box2d,
                            "nearestBox2d": nearest_box2d,
                            "outerBox2d": outer_box2d,
                            "frameId": frame_id,
                            "generation": generation,
                        },
                        bump_epoch=False,
                        trust_handles=True,
                    )
                else:
                    focus = None
                    boxes = []
            if focus is not None:
                banner_prefix = "🎯 已同步选中" if sync_selection else "🔎 本地高亮"
                self.set_hud_banner(f"{banner_prefix}：{focus['name']}")
                return {
                    "ok": True,
                    "writeAuthorized": bool(data.get("instanceHandle") or data.get("hitPartHandle")),
                    "pick": data,
                    "trackingBoxes": boxes,
                    "selectionSynced": bool(sync_selection),
                    "frameId": frame_id,
                    "boundFrameId": frame_id,
                    "currentFrameId": current_fid,
                    "currentRenderedFrameSeq": current_rendered_seq,
                    "currentFrameHash": current_frame_hash,
                    "reprojected": same_gen_advanced,
                    "generation": start_gen if generation is None else generation,
                    "frameHash": (bound or {}).get("frameHash"),
                }
            return {"ok": False, "error": (data or {}).get("error") if isinstance(data, dict) else "未点中 3D 物体"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    async def sync_selection_to_studio(
        self,
        *,
        instance_id: str | None = None,
        full_name: str | None = None,
    ) -> dict[str, Any]:
        """Explicitly sync Studio Selection to a specific instance WITHOUT moving the camera."""
        inst_id = str(instance_id or "").strip()
        path = str(full_name or "").strip()
        if not inst_id and not path:
            return {"ok": False, "error": "instanceId or fullName is required"}
        inst_id_json = json.dumps(inst_id, ensure_ascii=False)
        path_json = json.dumps(path, ensure_ascii=False)
        luau = f"""
local HttpService = game:GetService("HttpService")
local Selection = game:GetService("Selection")
local wantId = {inst_id_json}
local wantPath = {path_json}
local function _gcId(obj)
    if not obj then return "" end
    local okG, g = pcall(function() return obj:GetAttribute("GameCraftObjectId") end)
    if okG and type(g) == "string" and #g > 0 then return g end
    local okAttr, attr = pcall(function() return obj:GetAttribute("gc_id") end)
    if okAttr and type(attr) == "string" and #attr > 0 then return attr end
    local okDbg, dbg = pcall(function() return obj:GetDebugId(32) end)
    if okDbg and type(dbg) == "string" and #dbg > 0 then return "debug:" .. dbg end
    return ""
end
local found = nil
if #wantId > 0 then
    for _, d in ipairs(workspace:GetDescendants()) do
        if _gcId(d) == wantId then
            found = d
            break
        end
    end
end
if not found and #wantId == 0 and #wantPath > 0 then
    local cur = game
    local ambiguousCount = 0
    for seg in string.gmatch(wantPath, "[^%.]+") do
        if seg ~= "game" then
            if not cur then break end
            local matches = {{}}
            for _, ch in ipairs(cur:GetChildren()) do
                if ch.Name == seg then
                    table.insert(matches, ch)
                end
            end
            if #matches > 1 then
                ambiguousCount = #matches
                cur = nil
                break
            end
            cur = matches[1]
        end
    end
    if ambiguousCount > 1 then
        return HttpService:JSONEncode({{ok = false, error = "AMBIGUOUS_TARGET", matchCount = ambiguousCount}})
    end
    if cur and cur ~= game then found = cur end
end
if not found then
    return HttpService:JSONEncode({{ok = false, error = "TARGET_NOT_FOUND"}})
end
Selection:Set({{found}})
return HttpService:JSONEncode({{
    ok = true,
    name = found.Name,
    fullName = found:GetFullName(),
    className = found.ClassName,
    instanceId = _gcId(found),
    cameraMoved = false,
}})
"""
        try:
            res = await self.studio_bridge.execute_luau(luau)
            data = _extract_luau_json(res)
            if isinstance(data, dict) and data.get("ok"):
                self.set_hud_banner(f"🎯 已同步选中：{data.get('name', '')}")
                return {"ok": True, "selectionSynced": True, "cameraMoved": False, "target": data}
            return {"ok": False, "error": (data or {}).get("error") if isinstance(data, dict) else "未找到目标物体"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    async def refresh_tracking_boxes(self) -> list[dict[str, Any]]:
        """Re-project currently selected Studio object(s) into live 2D viewport coords."""
        luau = """
local HttpService = game:GetService("HttpService")
local Selection = game:GetService("Selection")
local cam = workspace.CurrentCamera
if not cam then return "[]" end
local vs = cam.ViewportSize
local items = Selection:Get()
local out = {}
for idx, target in ipairs(items) do
    if idx > 4 then break end
    local cf, sz
    if target:IsA("Model") then
        cf, sz = target:GetBoundingBox()
    elseif target:IsA("BasePart") then
        cf, sz = target.CFrame, target.Size
    elseif target:IsA("Light") then
        local holder = target:FindFirstAncestorWhichIsA("BasePart")
        if holder then cf, sz = holder.CFrame, holder.Size end
    end
    if cf and sz then
        local hx, hy, hz = sz.X * 0.5, sz.Y * 0.5, sz.Z * 0.5
        local minU, minV, maxU, maxV = 1, 1, 0, 0
        local anyIn = false
        for _, sx in ipairs({-1, 1}) do
            for _, sy in ipairs({-1, 1}) do
                for _, szs in ipairs({-1, 1}) do
                    local wp = cf:PointToWorldSpace(Vector3.new(sx * hx, sy * hy, szs * hz))
                    local sp = cam:WorldToViewportPoint(wp)
                    if sp.Z > 0 then
                        anyIn = true
                        local pu = sp.X / math.max(1, vs.X)
                        local pv = sp.Y / math.max(1, vs.Y)
                        minU = math.min(minU, pu)
                        minV = math.min(minV, pv)
                        maxU = math.max(maxU, pu)
                        maxV = math.max(maxV, pv)
                    end
                end
            end
        end
        if anyIn and maxU > 0 and minU < 1 and maxV > 0 and minV < 1 then
            table.insert(out, {
                label = target.Name,
                fullName = target:GetFullName(),
                size = {math.floor(sz.X*10+0.5)/10, math.floor(sz.Y*10+0.5)/10, math.floor(sz.Z*10+0.5)/10},
                u1 = math.clamp(minU, 0, 1),
                v1 = math.clamp(minV, 0, 1),
                u2 = math.clamp(maxU, 0, 1),
                v2 = math.clamp(maxV, 0, 1),
                primary = (idx == 1),
            })
        end
    end
end
if #out == 0 then return "[]" end
return HttpService:JSONEncode(out)
"""
        try:
            res = await self.studio_bridge.execute_luau(luau)
            parsed = _extract_luau_json(res)
            if isinstance(parsed, list):
                with self._lock:
                    region_lbl = str(self._active_focus.get("regionLabel") or "")
                    for i, b in enumerate(parsed):
                        if i == 0 and region_lbl and b.get("fullName") == self._active_focus.get("fullName"):
                            b["regionLabel"] = region_lbl
                    self._tracking_boxes = parsed
                return parsed
        except Exception:
            pass
        return []

    # ------------------------------------------------------------------
    # Scenario 1 & 2: Bilingual Semantic Map Search + Anatomical Sub-Region Fly-To
    # ------------------------------------------------------------------
    async def locate_and_focus(
        self,
        *,
        query: str = "",
        region: str = "",
        candidate_index: int | None = None,
    ) -> dict[str, Any]:
        """Find a building/part across the map OR focus an anatomical sub-region of current model."""
        self.stop_turntable()
        self.boost_activity(4.0)

        if candidate_index is not None:
            with self._lock:
                cands = list(self._last_candidates)
            idx = int(candidate_index) - 1
            if 0 <= idx < len(cands):
                chosen = cands[idx]
                reg_spec = detect_region_spec(region or query)
                return await self._fly_to_target(chosen, reg_spec, all_candidates=cands)
            return {"ok": False, "error": f"当前没有第 {candidate_index} 号候选目标。"}

        reg_spec = detect_region_spec(region or query)
        tokens = _expand_query_tokens(query)
        only_region = bool(reg_spec) and (
            not query.strip()
            or all(
                any(t in trig or trig in t for trig in reg_spec["subKeywords"])
                or t in ("细节", "部位", "区域", "视角", "特写", "地方", "这边", "这里")
                for t in tokens
            )
        )

        if only_region and reg_spec is not None:
            cur_target = await self._get_current_focus_target()
            if cur_target:
                return await self._fly_to_target(cur_target, reg_spec, all_candidates=[cur_target])

        scan_luau = """
local HttpService = game:GetService("HttpService")
local cam = workspace.CurrentCamera
local camPos = cam and cam.CFrame.Position or Vector3.new(0, 0, 0)
local items = {}
local count = 0
local function _gcId(obj)
    if not obj then return "" end
    local okG, g = pcall(function() return obj:GetAttribute("GameCraftObjectId") end)
    if okG and type(g) == "string" and #g > 0 then return g end
    local okAttr, attr = pcall(function() return obj:GetAttribute("gc_id") end)
    if okAttr and type(attr) == "string" and #attr > 0 then return attr end
    local okDbg, dbg = pcall(function() return obj:GetDebugId(32) end)
    if okDbg and type(dbg) == "string" and #dbg > 0 then return "debug:" .. dbg end
    return obj:GetFullName()
end
local function _projectBox2d(cf, sz)
    if not cam then return nil end
    local vs = cam.ViewportSize
    if not vs or vs.X <= 0 or vs.Y <= 0 then return nil end
    local hx, hy, hz = sz.X * 0.5, sz.Y * 0.5, sz.Z * 0.5
    local minU, minV, maxU, maxV = 1, 1, 0, 0
    local anyFront = false
    for _, sx in ipairs({-1, 1}) do
        for _, sy in ipairs({-1, 1}) do
            for _, szs in ipairs({-1, 1}) do
                local wp = cf:PointToWorldSpace(Vector3.new(hx * sx, hy * sy, hz * szs))
                local sp = cam:WorldToViewportPoint(wp)
                if sp.Z > 0 then
                    anyFront = true
                    local u = math.clamp(sp.X / vs.X, 0, 1)
                    local v = math.clamp(sp.Y / vs.Y, 0, 1)
                    if u < minU then minU = u end
                    if v < minV then minV = v end
                    if u > maxU then maxU = u end
                    if v > maxV then maxV = v end
                end
            end
        end
    end
    if not anyFront or maxU <= minU or maxV <= minV then return nil end
    return {
        math.floor(minU * 10000) / 10000,
        math.floor(minV * 10000) / 10000,
        math.floor(maxU * 10000) / 10000,
        math.floor(maxV * 10000) / 10000,
    }
end
local function walk(parent, depth)
    if depth > 6 or count >= 450 then return end
    for _, child in ipairs(parent:GetChildren()) do
        if count >= 450 then break end
        if child:IsA("Terrain") or child:IsA("Camera") then
            -- skip
        elseif child:IsA("Model") or child:IsA("Folder") or child:IsA("BasePart") then
            local cf, sz
            if child:IsA("Model") then
                local ok, c, s = pcall(function() return child:GetBoundingBox() end)
                if ok and s and s.Magnitude > 0.1 then cf, sz = c, s end
            elseif child:IsA("BasePart") then
                cf, sz = child.CFrame, child.Size
            end
            if cf and sz then
                count = count + 1
                local dist = (cf.Position - camPos).Magnitude
                local b2d = _projectBox2d(cf, sz)
                table.insert(items, {
                    name = child.Name,
                    fullName = child:GetFullName(),
                    instanceId = _gcId(child),
                    className = child.ClassName,
                    center = {math.floor(cf.X*100)/100, math.floor(cf.Y*100)/100, math.floor(cf.Z*100)/100},
                    size = {math.floor(sz.X*100)/100, math.floor(sz.Y*100)/100, math.floor(sz.Z*100)/100},
                    look = {math.floor(cf.LookVector.X*1000)/1000, math.floor(cf.LookVector.Y*1000)/1000, math.floor(cf.LookVector.Z*1000)/1000},
                    dist = math.floor(dist * 10) / 10,
                    box2d = b2d,
                })
            end
            if child:IsA("Model") or child:IsA("Folder") then
                walk(child, depth + 1)
            end
        end
    end
end
walk(workspace, 0)
return HttpService:JSONEncode(items)
"""
        try:
            res = await self.studio_bridge.execute_luau(scan_luau)
            items = _extract_luau_json(res)
        except Exception as exc:
            return {"ok": False, "error": f"扫描场景失败：{exc}"}

        if not isinstance(items, list) or not items:
            return {"ok": False, "error": "当前 Workspace 里还没有可定位的 3D 物体。"}

        container_tokens: list[str] = []
        leaf_tokens: list[str] = list(tokens)
        m_hier = re.split(r"(?:里的|里面的|中的|内的|的|里的那个)", query.strip())
        if len(m_hier) >= 2:
            container_tokens = _expand_query_tokens(" ".join(m_hier[:-1]))
            leaf_tokens = _expand_query_tokens(m_hier[-1]) or tokens

        scored: list[tuple[float, dict[str, Any]]] = []
        for it in items:
            name_low = str(it.get("name") or "").lower()
            path_low = str(it.get("fullName") or "").lower()
            parent_low = path_low.rsplit(".", 1)[0] if "." in path_low else ""
            score = 0.0

            for tok in leaf_tokens:
                if tok == name_low:
                    score += 12.0
                elif tok in name_low:
                    score += 7.5
                elif tok in path_low:
                    score += 3.5

            for ctok in container_tokens:
                if ctok in parent_low:
                    score += 6.5

            if score <= 0:
                continue

            if it.get("className") == "Model":
                score += 1.2
            dist = float(it.get("dist") or 100.0)
            score += max(0.0, 1.0 - min(dist, 500.0) / 500.0) * 0.6
            scored.append((score, it))

        scored.sort(key=lambda x: -x[0])
        if not scored:
            if reg_spec is not None:
                cur_target = await self._get_current_focus_target()
                if cur_target:
                    return await self._fly_to_target(cur_target, reg_spec, all_candidates=[cur_target])
            return {
                "ok": False,
                "error": f"在当前地图里没找到匹配「{query}」的建筑或部件。",
                "scannedCount": len(items),
            }

        top_candidates = [x[1] for x in scored[:3]]
        with self._lock:
            self._last_candidates = top_candidates

        best = top_candidates[0]
        return await self._fly_to_target(best, reg_spec, all_candidates=top_candidates)

    async def _get_current_focus_target(self) -> dict[str, Any] | None:
        luau = """
local HttpService = game:GetService("HttpService")
local Selection = game:GetService("Selection")
local cam = workspace.CurrentCamera
local target = Selection:Get()[1]
if not target and cam then
    local bestD = math.huge
    local focusPos = cam.Focus.Position
    for _, ch in ipairs(workspace:GetChildren()) do
        if ch:IsA("Model") then
            local ok, cf, sz = pcall(function() return ch:GetBoundingBox() end)
            if ok and sz and sz.Magnitude > 0.5 then
                local d = (cf.Position - focusPos).Magnitude
                if d < bestD then bestD = d; target = ch end
            end
        end
    end
end
if not target then return "null" end
local cf, sz
if target:IsA("Model") then
    cf, sz = target:GetBoundingBox()
elseif target:IsA("BasePart") then
    cf, sz = target.CFrame, target.Size
else
    return "null"
end
return HttpService:JSONEncode({
    name = target.Name,
    fullName = target:GetFullName(),
    className = target.ClassName,
    center = {cf.X, cf.Y, cf.Z},
    size = {sz.X, sz.Y, sz.Z},
    look = {cf.LookVector.X, cf.LookVector.Y, cf.LookVector.Z},
})
"""
        try:
            res = await self.studio_bridge.execute_luau(luau)
            parsed = _extract_luau_json(res)
            if isinstance(parsed, dict) and parsed.get("fullName"):
                return parsed
        except Exception:
            pass
        with self._lock:
            return dict(self._active_focus) if self._active_focus.get("fullName") else None

    async def _fly_to_target(
        self,
        target: dict[str, Any],
        region_spec: dict[str, Any] | None,
        *,
        all_candidates: list[dict[str, Any]],
    ) -> dict[str, Any]:
        full_name = str(target.get("fullName") or "")
        esc_full = full_name.replace("\\", "\\\\").replace('"', '\\"')
        want_id_json = json.dumps(str(target.get("instanceId") or ""), ensure_ascii=False)
        sub_kws_lua = ", ".join(
            f'"{k}"' for k in ((region_spec or {}).get("subKeywords") or ())
        )
        y_min = float((region_spec or {}).get("yMin", 0.0))
        y_max = float((region_spec or {}).get("yMax", 1.0))
        x_bias = float((region_spec or {}).get("xBias", 0.0))
        yaw_deg = float((region_spec or {}).get("yawDeg", 32.0))
        pitch_deg = float((region_spec or {}).get("pitchDeg", 22.0))
        dist_mult = float((region_spec or {}).get("distMult", 1.15))
        has_region = "true" if region_spec else "false"

        luau = f"""
local HttpService = game:GetService("HttpService")
local Selection = game:GetService("Selection")
local cam = workspace.CurrentCamera
if not cam then return HttpService:JSONEncode({{ok = false, error = "NO_CAMERA"}}) end

local function resolveByFullName(path)
    local cur = game
    for seg in string.gmatch(path, "[^%.]+") do
        if seg ~= "game" then
            cur = cur:FindFirstChild(seg)
            if not cur then return nil end
        end
    end
    return cur
end

local wantId = {want_id_json}
local function _gcId(obj)
    if not obj then return "" end
    local okG, g = pcall(function() return obj:GetAttribute("GameCraftObjectId") end)
    if okG and type(g) == "string" and #g > 0 then return g end
    local okAttr, attr = pcall(function() return obj:GetAttribute("gc_id") end)
    if okAttr and type(attr) == "string" and #attr > 0 then return attr end
    local okDbg, dbg = pcall(function() return obj:GetDebugId(32) end)
    if okDbg and type(dbg) == "string" and #dbg > 0 then return "debug:" .. dbg end
    return ""
end
local root = nil
if #wantId > 0 then
    for _, d in ipairs(workspace:GetDescendants()) do
        if _gcId(d) == wantId then
            root = d
            break
        end
    end
elseif #"{esc_full}" > 0 then
    root = resolveByFullName("{esc_full}")
end
if not root then return HttpService:JSONEncode({{ok = false, error = "NOT_FOUND"}}) end

local focusInst = root
local subKws = {{{sub_kws_lua}}}
local usedSubPart = false
if {has_region} and #subKws > 0 then
    for _, desc in ipairs(root:GetDescendants()) do
        if desc:IsA("BasePart") or desc:IsA("Model") then
            local nl = string.lower(desc.Name)
            for _, kw in ipairs(subKws) do
                if string.find(nl, kw, 1, true) then
                    focusInst = desc
                    usedSubPart = true
                    break
                end
            end
        end
        if usedSubPart then break end
    end
end

Selection:Set({{focusInst}})
local cf, sz
if focusInst:IsA("Model") then
    cf, sz = focusInst:GetBoundingBox()
elseif focusInst:IsA("BasePart") then
    cf, sz = focusInst.CFrame, focusInst.Size
else
    return HttpService:JSONEncode({{ok = false, error = "NO_BOUNDS"}})
end

local targetCenter = cf.Position
local effectiveRadius = math.max(2.2, sz.Magnitude * 0.55)

if {has_region} and (not usedSubPart) then
    local yFrac = ({y_min:.3f} + {y_max:.3f}) * 0.5
    local yOffset = (yFrac - 0.5) * sz.Y
    local xOffset = ({x_bias:.3f}) * sz.X
    targetCenter = cf:PointToWorldSpace(Vector3.new(xOffset, yOffset, 0))
    local zoneH = math.max(1.2, sz.Y * ({y_max:.3f} - {y_min:.3f}))
    effectiveRadius = math.max(1.8, math.sqrt(sz.X * sz.X * 0.35 + zoneH * zoneH + sz.Z * sz.Z * 0.35) * 0.72)
end

local dist = math.clamp(effectiveRadius * ({dist_mult:.3f}) * 1.65, 3.2, 220)
local yaw = math.rad({yaw_deg:.2f})
local pitch = math.rad({pitch_deg:.2f})

local forward = Vector3.new(cf.LookVector.X, 0, cf.LookVector.Z)
if forward.Magnitude < 0.05 then forward = Vector3.new(0, 0, -1) else forward = forward.Unit end
local rightV = forward:Cross(Vector3.new(0, 1, 0)).Unit
local cosP, sinP = math.cos(pitch), math.sin(pitch)
local dirHoriz = (forward * math.cos(yaw) + rightV * math.sin(yaw)).Unit
local desiredDir = (dirHoriz * cosP + Vector3.new(0, sinP, 0)).Unit
local desiredPos = targetCenter + desiredDir * dist

local rp = RaycastParams.new()
rp.FilterType = Enum.RaycastFilterType.Exclude
rp.FilterDescendantsInstances = {{root}}
local occ = workspace:Raycast(targetCenter, desiredDir * dist, rp)
if occ and occ.Distance > 2.2 then
    desiredPos = targetCenter + desiredDir * math.max(2.0, occ.Distance - 1.2)
end

local startCF = cam.CFrame
local endCF = CFrame.lookAt(desiredPos, targetCenter)
local steps = 12
for i = 1, steps do
    local t = i / steps
    local ease = 1 - (1 - t) * (1 - t) * (1 - t)
    cam.CFrame = startCF:Lerp(endCF, ease)
    task.wait(0.024)
end
cam.CFrame = endCF
cam.Focus = CFrame.new(targetCenter)

return HttpService:JSONEncode({{
    ok = true,
    name = focusInst.Name,
    rootName = root.Name,
    fullName = focusInst:GetFullName(),
    usedSubPart = usedSubPart,
    center = {{targetCenter.X, targetCenter.Y, targetCenter.Z}},
    size = {{sz.X, sz.Y, sz.Z}},
}})
"""
        try:
            res = await self.studio_bridge.execute_luau(luau)
            data = _extract_luau_json(res)
            if not isinstance(data, dict) or not data.get("ok"):
                err = (data or {}).get("error") if isinstance(data, dict) else "飞镜失败"
                return {"ok": False, "error": str(err)}

            region_label = str((region_spec or {}).get("label") or "")
            focus = {
                "fullName": data.get("fullName") or full_name,
                "name": data.get("name") or target.get("name"),
                "rootName": data.get("rootName") or target.get("name"),
                "region": str((region_spec or {}).get("key") or ""),
                "regionLabel": region_label,
                "usedSubPart": bool(data.get("usedSubPart")),
                "center": data.get("center"),
                "size": data.get("size"),
                "candidates": [
                    {
                        "index": i + 1,
                        "name": c.get("name"),
                        "fullName": c.get("fullName"),
                        "instanceId": c.get("instanceId"),
                        "box2d": c.get("box2d"),
                    }
                    for i, c in enumerate(all_candidates)
                ],
            }
            with self._lock:
                self._active_focus = focus
                self._record_spatial_memory_locked(focus)

            boxes = await self.refresh_tracking_boxes()
            label_txt = f"{focus['name']} · {region_label}" if region_label else str(focus["name"])
            self.set_hud_banner(f"🎯 镜头已定位：{label_txt}")
            return {
                "ok": True,
                "focus": focus,
                "trackingBoxes": boxes,
                "candidates": focus["candidates"],
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _record_spatial_memory_locked(self, focus: dict[str, Any]) -> None:
        fn = str(focus.get("fullName") or "").strip()
        if not fn:
            return
        entry = {
            "fullName": fn,
            "name": str(focus.get("name") or fn.split(".")[-1]),
            "region": str(focus.get("region") or ""),
            "regionLabel": str(focus.get("regionLabel") or ""),
            "at": int(time.time()),
        }
        self._spatial_history = [h for h in self._spatial_history if h.get("fullName") != fn]
        self._spatial_history.append(entry)
        if len(self._spatial_history) > 8:
            self._spatial_history = self._spatial_history[-8:]

    async def focus_previous_target(self) -> dict[str, Any]:
        """Fly back to the previously focused spatial target ('刚才那个 / 回到上一个')."""
        with self._lock:
            cur_fn = str((self._active_focus or {}).get("fullName") or "")
            hist = list(self._spatial_history)
        prev = None
        for item in reversed(hist):
            if item.get("fullName") and item.get("fullName") != cur_fn:
                prev = item
                break
        if not prev:
            return {"ok": False, "error": "还没有上一个定位目标可以回切。"}
        return await self.locate_and_focus(
            query=str(prev.get("name") or prev.get("fullName") or ""),
            region=str(prev.get("region") or ""),
        )

    @staticmethod
    def _scale_polygons(polygons: list[list[list[float]]], factor: float) -> list[list[list[float]]]:
        out: list[list[list[float]]] = []
        for poly in polygons or []:
            if not poly or len(poly) < 3:
                continue
            cx = sum(float(p[0]) for p in poly) / len(poly)
            cy = sum(float(p[1]) for p in poly) / len(poly)
            scaled = []
            for p in poly:
                nx = max(0.005, min(0.995, cx + (float(p[0]) - cx) * factor))
                ny = max(0.005, min(0.995, cy + (float(p[1]) - cy) * factor))
                scaled.append([round(nx, 4), round(ny, 4)])
            out.append(scaled)
        return out

    @staticmethod
    def _box_to_polygon(u1: float, v1: float, u2: float, v2: float) -> list[list[list[float]]]:
        u1 = max(0.005, min(0.99, float(u1)))
        v1 = max(0.005, min(0.99, float(v1)))
        u2 = max(u1 + 0.01, min(0.995, float(u2)))
        v2 = max(v1 + 0.01, min(0.995, float(v2)))
        return [[[round(u1, 4), round(v1, 4)], [round(u2, 4), round(v1, 4)], [round(u2, 4), round(v2, 4)], [round(u1, 4), round(v2, 4)]]]

    async def segment_live_target(
        self,
        *,
        action: str = "select",
        query: str = "",
        candidate_index: int | None = None,
        merge_indices: list[int] | None = None,
        point_uv: list[float] | None = None,
    ) -> dict[str, Any]:
        """Voice/Click Live 3D Fluorescent Contour Selection using local MobileSAM ONNX + 3D raycast priors.
        Supports: select | expand | shrink | merge | exclude | clear.
        Zero cloud API cost!
        """
        act = (action or "select").strip().lower()
        self.boost_activity(3.5)

        if act == "clear":
            with self._lock:
                self._selection_contours = []
            self.set_hud_banner("🧹 已清除实时 3D 选区轮廓")
            return {"ok": True, "action": "clear", "contours": []}

        if act in ("expand", "shrink"):
            factor = 1.15 if act == "expand" else 0.86
            with self._lock:
                if not self._selection_contours:
                    return {"ok": False, "error": "当前还没有激活的轮廓选区。"}
                updated = []
                for c in self._selection_contours:
                    nc = dict(c)
                    nc["polygons"] = self._scale_polygons(c.get("polygons") or [], factor)
                    updated.append(nc)
                self._selection_contours = updated
            self.set_hud_banner("✨ 选区轮廓已扩大一圈" if act == "expand" else "✨ 选区轮廓已收紧一圈")
            return {"ok": True, "action": act, "contours": list(self._selection_contours)}

        if act == "exclude":
            with self._lock:
                if not self._selection_contours:
                    return {"ok": False, "error": "当前没有可剔除的轮廓选区。"}
                if candidate_index is not None and 1 <= int(candidate_index) <= len(self._selection_contours):
                    removed = self._selection_contours.pop(int(candidate_index) - 1)
                    self.set_hud_banner(f"✂️ 已从选区避开：{removed.get('label', '目标')}")
                else:
                    removed = self._selection_contours.pop()
                    self.set_hud_banner(f"✂️ 已剔除选区：{removed.get('label', '目标')}")
                return {"ok": True, "action": "exclude", "contours": list(self._selection_contours)}

        # If query or candidate_index is provided, locate/focus first so tracking boxes are fresh
        if query or candidate_index is not None:
            loc_res = await self.locate_and_focus(query=query, candidate_index=candidate_index)
            if not loc_res.get("ok") and not self._tracking_boxes:
                return {"ok": False, "error": str(loc_res.get("error") or "未找到目标物体")}

        # Refresh 3D projected boxes if needed
        if not self._tracking_boxes and self._active_focus:
            await self.refresh_tracking_boxes()

        # Build prompt targets (supports merge_indices like [1, 2])
        palette = ["#22d3ee", "#f59e0b", "#a78bfa", "#34d399"]
        targets: list[dict[str, Any]] = []
        with self._lock:
            boxes = list(self._tracking_boxes)
            focus = dict(self._active_focus) if self._active_focus else {}
            cands = list(self._last_candidates)

        if act == "merge" and merge_indices:
            for idx in merge_indices:
                if 1 <= int(idx) <= len(boxes):
                    targets.append(boxes[int(idx) - 1])
                elif 1 <= int(idx) <= len(cands):
                    c = cands[int(idx) - 1]
                    targets.append({"label": c.get("name", f"#{idx}"), "fullName": c.get("fullName", ""), "u1": 0.35, "v1": 0.35, "u2": 0.65, "v2": 0.65})
        elif boxes:
            targets.append(boxes[0])
        elif point_uv and len(point_uv) >= 2:
            pu, pv = float(point_uv[0]), float(point_uv[1])
            targets.append({"label": focus.get("name") or "当前选中部件", "fullName": focus.get("fullName") or "", "u1": max(0.05, pu - 0.12), "v1": max(0.05, pv - 0.12), "u2": min(0.95, pu + 0.12), "v2": min(0.95, pv + 0.12), "pt": [pu, pv]})
        else:
            targets.append({"label": focus.get("name") or "画面中心目标", "fullName": focus.get("fullName") or "", "u1": 0.32, "v1": 0.28, "u2": 0.68, "v2": 0.72, "pt": [0.5, 0.5]})

        # Grab latest live frame from memory for local MobileSAM segmentation
        got = self.get_latest_frame_jpeg(max_width=1024)
        tmp_img_path = None
        if got:
            try:
                from ..config import APP_DATA_DIR
                tmp_dir = APP_DATA_DIR / "tmp"
                tmp_dir.mkdir(parents=True, exist_ok=True)
                tmp_img_path = tmp_dir / "live_sam_frame.jpg"
                tmp_img_path.write_bytes(got[0])
            except Exception:
                tmp_img_path = None

        loop = asyncio.get_running_loop()
        new_contours: list[dict[str, Any]] = []

        for idx, t in enumerate(targets):
            u1, v1 = float(t.get("u1", 0.3)), float(t.get("v1", 0.3))
            u2, v2 = float(t.get("u2", 0.7)), float(t.get("v2", 0.7))
            cu, cv = (u1 + u2) * 0.5, (v1 + v2) * 0.5
            if isinstance(t.get("pt"), list) and len(t["pt"]) >= 2:
                cu, cv = float(t["pt"][0]), float(t["pt"][1])

            polys = None
            method = "3d_box_prior"
            if tmp_img_path is not None:
                try:
                    from .sam_engine import is_sam_ready, segment_with_sam_prompts
                    if is_sam_ready():
                        sam_res = await loop.run_in_executor(
                            None,
                            lambda: segment_with_sam_prompts(
                                tmp_img_path,
                                points=[{"u": cu, "v": cv, "label": 1}],
                                box=[u1, v1, u2, v2],
                            ),
                        )
                        if isinstance(sam_res, dict) and sam_res.get("polygons"):
                            polys = sam_res["polygons"]
                            method = "mobilesam_3d"
                except Exception:
                    polys = None

            if not polys:
                polys = self._box_to_polygon(u1, v1, u2, v2)

            new_contours.append({
                "id": f"c_{int(time.time() * 1000)}_{idx}",
                "index": idx + 1,
                "label": str(t.get("label") or focus.get("name") or f"目标 {idx + 1}"),
                "fullName": str(t.get("fullName") or focus.get("fullName") or ""),
                "color": palette[idx % len(palette)],
                "polygons": polys,
                "box": [round(u1, 4), round(v1, 4), round(u2, 4), round(v2, 4)],
                "locked": True,
                "method": method,
            })

        with self._lock:
            if act == "merge" and not merge_indices and self._selection_contours:
                merged = list(self._selection_contours)
                existing_names = {c.get("fullName") for c in merged if c.get("fullName")}
                for nc in new_contours:
                    if not nc.get("fullName") or nc["fullName"] not in existing_names:
                        nc["index"] = len(merged) + 1
                        nc["color"] = palette[(len(merged)) % len(palette)]
                        merged.append(nc)
                self._selection_contours = merged
            else:
                self._selection_contours = new_contours

        labels = "、".join(c["label"] for c in self._selection_contours[:3])
        self.set_hud_banner(f"✨ 已荧光锁定轮廓：{labels}")
        return {
            "ok": True,
            "action": act,
            "contours": list(self._selection_contours),
            "method": new_contours[0]["method"] if new_contours else "none",
        }

    # ------------------------------------------------------------------
    # WebSocket Binary Frame Stream Handler
    # ------------------------------------------------------------------
    async def handle_websocket(self, websocket: Any) -> None:
        await websocket.accept()
        self._register_client(websocket)
        self._ensure_camera_sync_task()
        asyncio.create_task(self.calibrate_from_studio())

        loop = asyncio.get_running_loop()
        stop_ws = asyncio.Event()
        cam_wake = asyncio.Event()
        pending_cam: dict[str, dict[str, float]] = {}
        active_pick_task: asyncio.Task[Any] | None = None
        active_pick_req_seq: Any = None
        active_pick_ticket: tuple[int, int, int] | None = None

        async def _cancel_active_pick(*, send_stale_ack: bool) -> None:
            nonlocal active_pick_task, active_pick_req_seq, active_pick_ticket
            old_task = active_pick_task
            old_req_seq = active_pick_req_seq
            old_ticket = active_pick_ticket
            active_pick_task = None
            active_pick_req_seq = None
            active_pick_ticket = None
            if old_ticket is not None:
                self.cancel_pending_pick(old_ticket[2])
            if old_task is not None and not old_task.done():
                old_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await old_task
                if send_stale_ack and not stop_ws.is_set():
                    stale_ack: dict[str, Any] = {
                        "type": "pick_ack",
                        "ok": False,
                        "stale": True,
                        "errorCode": "STALE_PICK",
                        "error": "Pick superseded by a newer click or highlight change",
                    }
                    if old_req_seq is not None:
                        stale_ack["requestSeq"] = old_req_seq
                    with contextlib.suppress(Exception):
                        await websocket.send_json(stale_ack)

        async def _run_pick(msg: dict[str, Any], ticket: tuple[int, int, int]) -> None:
            nonlocal active_pick_task, active_pick_req_seq, active_pick_ticket
            raw_fid = msg.get("frameId")
            raw_gen = msg.get("generation")
            raw_req_seq = msg.get("requestSeq")
            try:
                res = await self.pick_at_uv(
                    float(msg.get("u", 0.5)),
                    float(msg.get("v", 0.5)),
                    frame_id=int(raw_fid) if raw_fid is not None else None,
                    generation=int(raw_gen) if raw_gen is not None else None,
                    sync_selection=bool(msg.get("syncSelection", False)),
                    subimage_point_px=msg.get("subimagePointPx"),
                    viewport_rect_px=msg.get("viewportRectPx"),
                    crop_rect_px=msg.get("cropRectPx"),
                    subimage_size_px=msg.get("subimageSizePx"),
                    content_rect_px=msg.get("contentRectPx"),
                    screen_point_px=msg.get("screenPointPx"),
                    window_origin_px=msg.get("windowOriginPx"),
                    dpi_scale=float(msg.get("dpiScale") or 1.0),
                    point_in_logical_px=bool(msg.get("pointInLogicalPx", False)),
                    max_frame_age_sec=float(msg["maxFrameAgeSec"]) if msg.get("maxFrameAgeSec") is not None else None,
                    studio_id=str(msg["studioId"]) if msg.get("studioId") is not None else None,
                    _preallocated_ticket=ticket,
                )
                if stop_ws.is_set() or active_pick_ticket != ticket:
                    return
                ack_payload = {"type": "pick_ack", **res}
                if raw_req_seq is not None:
                    ack_payload["requestSeq"] = raw_req_seq
                await websocket.send_json(ack_payload)
                await websocket.send_json({"type": "status", **self.status()})
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            finally:
                if active_pick_ticket == ticket:
                    active_pick_task = None
                    active_pick_req_seq = None
                    active_pick_ticket = None

        async def _camera_flush_loop() -> None:
            while not stop_ws.is_set():
                await cam_wake.wait()
                cam_wake.clear()
                while pending_cam and not stop_ws.is_set():
                    act = next(iter(pending_cam.keys()))
                    acc = pending_cam.pop(act)
                    try:
                        res = await self.control_camera(
                            action=act, yaw_deg=acc.get("yawDeg", 0.0), pitch_deg=acc.get("pitchDeg", 0.0),
                            delta=acc.get("delta", 0.0), dx=acc.get("dx", 0.0), dy=acc.get("dy", 0.0),
                            forward=acc.get("forward", 0.0), right=acc.get("right", 0.0), up=acc.get("up", 0.0),
                        )
                        await websocket.send_json({"type": "camera_ack", **res})
                    except Exception:
                        break

        async def _recv_loop() -> None:
            nonlocal active_pick_task, active_pick_req_seq, active_pick_ticket
            try:
                while not stop_ws.is_set():
                    msg = await websocket.receive_json()
                    if not isinstance(msg, dict):
                        continue
                    mtype = str(msg.get("type") or "")
                    if mtype == "config":
                        st = self.update_config(
                            fps=msg.get("fps"),
                            quality=msg.get("quality"),
                            max_width=msg.get("maxWidth"),
                            crop_mode=msg.get("cropMode"),
                            crop_rect=msg.get("cropRect"),
                            smart_throttle=msg.get("smartThrottle"),
                            quality_preset=msg.get("qualityPreset"),
                            adaptive_hd=msg.get("adaptiveHd"),
                        )
                        self._ensure_camera_sync_task()
                        await websocket.send_json({"type": "status", **st})
                    elif mtype == "calibrate":
                        st = await self.calibrate_from_studio()
                        await websocket.send_json({"type": "status", **st})
                    elif mtype == "camera":
                        c_act = str(msg.get("action") or "").strip().lower()
                        if c_act in ("orbit", "pan", "zoom", "fly"):
                            slot_acc = pending_cam.setdefault(c_act, {})
                            for k in ("yawDeg", "pitchDeg", "delta", "dx", "dy", "forward", "right", "up"):
                                v = float(msg.get(k) or 0.0)
                                if v:
                                    slot_acc[k] = slot_acc.get(k, 0.0) + v
                            cam_wake.set()
                        else:
                            pending_cam.clear()
                            res = await self.control_camera(
                                action=c_act,
                                yaw_deg=float(msg.get("yawDeg") or 0.0),
                                pitch_deg=float(msg.get("pitchDeg") or 0.0),
                                delta=float(msg.get("delta") or 0.0),
                                dx=float(msg.get("dx") or 0.0),
                                dy=float(msg.get("dy") or 0.0),
                                preset=str(msg.get("preset") or ""),
                            )
                            await websocket.send_json({"type": "camera_ack", **res})
                    elif mtype == "bookmark":
                        b_act = str(msg.get("action") or "goto").strip().lower()
                        b_slot = msg.get("slot")
                        if b_act == "save":
                            res = await self.save_bookmark(slot=int(b_slot) if b_slot else None, label=str(msg.get("label") or ""))
                        elif b_act == "delete" and b_slot:
                            res = self.delete_bookmark(int(b_slot))
                        elif b_act == "list":
                            res = {"ok": True, "bookmarks": self.list_bookmarks()}
                        else:
                            res = await self.goto_bookmark(slot=int(b_slot) if b_slot else None, query=str(msg.get("query") or ""))
                        await websocket.send_json({"type": "bookmark_ack", **res})
                        await websocket.send_json({"type": "status", **self.status()})
                    elif mtype == "pick":
                        ticket = self.begin_pick_request()
                        await _cancel_active_pick(send_stale_ack=True)
                        active_pick_ticket = ticket
                        active_pick_req_seq = msg.get("requestSeq")
                        active_pick_task = asyncio.create_task(_run_pick(msg, ticket))
                    elif mtype == "sync_selection":
                        res = await self.sync_selection_to_studio(
                            instance_id=msg.get("instanceId"),
                            full_name=msg.get("fullName") or msg.get("query"),
                        )
                        await websocket.send_json({"type": "sync_selection_ack", **res})
                        await websocket.send_json({"type": "status", **self.status()})
                    elif mtype == "set_highlight":
                        await _cancel_active_pick(send_stale_ack=True)
                        stored = self.set_local_highlight(msg.get("highlight"))
                        await websocket.send_json({"type": "set_highlight_ack", "ok": True, "highlight": stored})
                    elif mtype == "studio_switched":
                        await _cancel_active_pick(send_stale_ack=True)
                        new_gen = self.notify_studio_switched(str(msg.get("studioId") or ""))
                        await websocket.send_json({"type": "studio_switched_ack", "ok": True, "generation": new_gen, "clearHighlight": True})
                        await websocket.send_json({"type": "status", **self.status()})
                    elif mtype == "studio_disconnected":
                        await _cancel_active_pick(send_stale_ack=True)
                        new_gen = self.handle_studio_disconnect(str(msg.get("reason") or "disconnected"))
                        await websocket.send_json({"type": "studio_disconnected_ack", "ok": True, "generation": new_gen, "clearHighlight": True})
                        await websocket.send_json({"type": "status", **self.status()})
                    elif mtype == "locate":
                        res = await self.locate_and_focus(
                            query=str(msg.get("query") or ""),
                            region=str(msg.get("region") or ""),
                            candidate_index=msg.get("candidateIndex"),
                        )
                        await websocket.send_json({"type": "locate_ack", **res})
                        await websocket.send_json({"type": "status", **self.status()})
                    elif mtype == "segment":
                        res = await self.segment_live_target(
                            action=str(msg.get("action") or "select"),
                            query=str(msg.get("query") or ""),
                            candidate_index=msg.get("candidateIndex"),
                            merge_indices=msg.get("mergeIndices"),
                            point_uv=msg.get("pointUv"),
                        )
                        await websocket.send_json({"type": "segment_ack", **res})
                        await websocket.send_json({"type": "status", **self.status()})
                    elif mtype == "ping":
                        await websocket.send_json({"type": "status", **self.status()})
            except Exception:
                stop_ws.set()
                with self._frame_cond:
                    self._frame_cond.notify_all()

        recv_task = asyncio.create_task(_recv_loop())
        cam_task = asyncio.create_task(_camera_flush_loop())
        last_sent_id = 0
        last_status_ts = 0.0
        last_track_ts = 0.0

        def _wait_next_frame(prev_id: int) -> tuple[int, bytes, dict[str, Any]]:
            with self._frame_cond:
                if (
                    (not self._running or self._frame_id == prev_id or not self._latest_jpeg)
                    and not self._stop_event.is_set()
                    and not stop_ws.is_set()
                ):
                    self._frame_cond.wait(timeout=0.35)
                if stop_ws.is_set():
                    return prev_id, b"", {}
                with self._lock:
                    if not self._running or self._stop_event.is_set() or not self._latest_jpeg:
                        return prev_id, b"", {}
                    fid = self._frame_id
                    rec = self._frame_ring.get(fid)
                    if rec is None or int(rec.get("generation", -1)) != int(self._generation):
                        return prev_id, b"", {}
                    jpg = rec["jpeg"]
                    meta = {
                        "frameId": fid,
                        "generation": rec["generation"],
                        "sourceSequence": rec["sourceSequence"],
                        "renderedFrameSeq": rec.get("renderedFrameSeq", rec["sourceSequence"]),
                        "frameHash": rec.get("frameHash"),
                        "imageSizePx": list(rec["imageSizePx"]),
                        "capturedAt": rec["capturedAt"],
                        "cameraCapturedAt": rec.get("cameraCapturedAt"),
                        "cameraAgeMs": rec.get("cameraAgeMs"),
                        "alignment": rec.get("alignment", "image_only"),
                    }
                return fid, jpg, meta

        try:
            await websocket.send_json({"type": "status", **self.status()})
            while not stop_ws.is_set():
                fid, jpg, frame_meta = await loop.run_in_executor(None, _wait_next_frame, last_sent_id)
                now = time.monotonic()
                if fid != last_sent_id and jpg:
                    last_sent_id = fid
                    await websocket.send_json({"type": "frame_meta", **frame_meta})
                    await websocket.send_bytes(jpg)
                if now - last_track_ts >= 0.45 and self._active_focus:
                    last_track_ts = now
                    asyncio.create_task(self.refresh_tracking_boxes())
                if now - last_status_ts >= 0.7:
                    last_status_ts = now
                    await websocket.send_json({"type": "status", **self.status()})
        except Exception:
            pass
        finally:
            stop_ws.set()
            if active_pick_ticket is not None:
                self.cancel_pending_pick(active_pick_ticket[2])
            if active_pick_task is not None and not active_pick_task.done():
                active_pick_task.cancel()
            recv_task.cancel()
            cam_wake.set()
            cam_task.cancel()
            self._unregister_client(websocket)
            with self._lock:
                no_clients = not self._clients
            if no_clients:
                await self._stop_camera_sync_task()
