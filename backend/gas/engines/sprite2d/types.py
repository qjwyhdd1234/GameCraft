"""Shared constants, validation helpers, and engine texture budgets for GameCraft 2D sprite pipeline."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from PIL import Image

SCHEMA_VERSION = "1.0"

MAX_PIXELSPEC_SIZE = 1024
MAX_INPUT_FRAME_SIZE = 2048
MAX_ATLAS_SIZE = 4096
MAX_PARALLAX_WIDTH = 2048
MAX_PARALLAX_HEIGHT = 1024
MAX_TILE_SIZE = 128
MAX_LAYOUT_DIM = 256
MAX_FRAMES = 64
MAX_LAYERS = 256
MAX_OPS_PER_LAYER = 512
MAX_PALETTE_COLORS = 64
DEFAULT_PIXEL_QA_MAX_COLORS = 32
MAX_SCALE = 8
MAX_IMAGE_PIXELS = 4096 * 4096  # 16.7M pixels decompression bomb ceiling

_HEX_RGBA_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_SLUG_RE = re.compile(r"[^A-Za-z0-9_-]+")


def parse_hex_rgba(value: Any, field: str = "color") -> tuple[int, int, int, int]:
    """Parse #RGB, #RGBA, #RRGGBB, or #RRGGBBAA into (r, g, b, a) 0..255 tuple."""
    if not isinstance(value, str):
        raise ValueError(f"{field} 必须为 #RRGGBB 或 #RRGGBBAA 颜色字符串。")
    raw = value.strip()
    m = _HEX_RGBA_RE.match(raw)
    if not m:
        raise ValueError(f"{field} 颜色格式无效（需要 #RRGGBB 或 #RRGGBBAA）：{raw!r}")
    hx = m.group(1)
    if len(hx) in (3, 4):
        hx = "".join(ch * 2 for ch in hx)
    r = int(hx[0:2], 16)
    g = int(hx[2:4], 16)
    b = int(hx[4:6], 16)
    a = int(hx[6:8], 16) if len(hx) == 8 else 255
    return (r, g, b, a)


def rgba_to_hex(rgba: tuple[int, int, int, int]) -> str:
    r, g, b, a = [max(0, min(255, int(c))) for c in rgba]
    if a == 255:
        return f"#{r:02x}{g:02x}{b:02x}"
    return f"#{r:02x}{g:02x}{b:02x}{a:02x}"


def sanitize_slug(raw: Any, fallback: str = "sprite") -> str:
    txt = str(raw or "").strip()
    ascii_part = _SLUG_RE.sub("_", txt).strip("_-").lower()
    if not ascii_part:
        return fallback
    return ascii_part[:48]


def bounded_int(val: Any, field: str, lo: int, hi: int) -> int:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{field} 必须为整数（范围 {lo}..{hi}）。")
    if isinstance(val, float) and (not math.isfinite(val) or int(val) != val):
        raise ValueError(f"{field} 必须为整数（范围 {lo}..{hi}）。")
    iv = int(val)
    if iv < lo or iv > hi:
        raise ValueError(f"{field} 超出范围 {lo}..{hi}（实际 {iv}）。")
    return iv


def bounded_float(val: Any, field: str, lo: float, hi: float) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{field} 必须为有限数值（范围 {lo}..{hi}）。")
    fv = float(val)
    if not math.isfinite(fv) or fv < lo or fv > hi:
        raise ValueError(f"{field} 超出范围 {lo}..{hi}（实际 {fv}）。")
    return fv


def safe_open_image(path: Path, *, max_dim: int = MAX_ATLAS_SIZE) -> Image.Image:
    """Safely open and fully decode an image with decompression-bomb protection."""
    old_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(path) as im:
            w, h = im.size
            if w <= 0 or h <= 0 or w > max_dim or h > max_dim:
                raise ValueError(f"图像尺寸超限：{w}x{h}（上限 {max_dim}x{max_dim}）")
            if w * h > MAX_IMAGE_PIXELS:
                raise ValueError(f"图像像素总量超限：{w * h}")
            im.load()
            return im.convert("RGBA")
    finally:
        Image.MAX_IMAGE_PIXELS = old_limit


_MINI_ENGINE_KINDS = frozenset({"mini_wx", "mini_tt", "wechat_minigame", "douyin_minigame"})


def resolve_engine_budget(
    engine_kind: str,
    *,
    total_bytes: int = 0,
    max_dimension: int = 0,
) -> dict[str, Any]:
    """Compute advisory engine-specific texture & package budget telemetry (never silently mutates art)."""
    ek = str(engine_kind or "web").strip().lower()
    warnings: list[str] = []
    if ek in _MINI_ENGINE_KINDS:
        pkg_limit = 4 * 1024 * 1024  # 4MB main package budget
        single_warn = 512 * 1024
        max_tex = 2048
        pct = round((total_bytes / pkg_limit) * 100.0, 2) if total_bytes > 0 else 0.0
        if total_bytes > single_warn:
            warnings.append(f"本次 2D 资产总计 {total_bytes} 字节（占小游戏 4MB 主包预算 {pct}%），建议启用调色板量化或拆入分包。")
        if max_dimension > max_tex:
            warnings.append(f"纹理最大边 {max_dimension}px 超过小游戏推荐上限 {max_tex}px。")
        return {
            "engineKind": ek,
            "mainPackageBudgetBytes": pkg_limit,
            "totalBytes": total_bytes,
            "mainPackageBudgetPct": pct,
            "recommendedMaxTexturePx": max_tex,
            "warnings": warnings,
        }
    if ek == "roblox":
        max_tex = 1024
        if max_dimension > max_tex:
            warnings.append(f"纹理最大边 {max_dimension}px 超过 Roblox Decal/ImageLabel 1024px 上限，上传时可能被平台缩放。")
        return {
            "engineKind": ek,
            "totalBytes": total_bytes,
            "recommendedMaxTexturePx": max_tex,
            "warnings": warnings,
        }
    max_tex = 2048
    if max_dimension > max_tex:
        warnings.append(f"纹理最大边 {max_dimension}px 超过移动端 WebGL 通用推荐上限 {max_tex}px。")
    return {
        "engineKind": ek,
        "totalBytes": total_bytes,
        "recommendedMaxTexturePx": max_tex,
        "warnings": warnings,
    }
