"""Deterministic horizontally-seamless multi-layer parallax background generator."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from PIL import Image

from .qa import audit_horizontal_seam
from .types import (
    MAX_PARALLAX_HEIGHT,
    MAX_PARALLAX_WIDTH,
    bounded_float,
    bounded_int,
    parse_hex_rgba,
    sanitize_slug,
)

_ALLOWED_PATTERNS = frozenset({"sky", "hills", "mountains", "forest", "clouds", "city"})


def _periodic_profile(width: int, *, seed: int, freq_base: float = 2.0, amp: float = 0.22) -> np.ndarray:
    """Generate a strictly periodic 1D curve on [0, width) so f(0) seamlessly wraps to f(width-1)."""
    xs = np.arange(width, dtype=np.float32)
    theta = (2.0 * math.pi * xs) / float(width)
    p1 = (seed * 1.37) % (2.0 * math.pi)
    p2 = (seed * 2.71 + 0.8) % (2.0 * math.pi)
    p3 = (seed * 4.13 + 1.9) % (2.0 * math.pi)
    curve = (
        0.55 * np.sin(max(1, round(freq_base)) * theta + p1)
        + 0.30 * np.cos(max(2, round(freq_base * 2)) * theta + p2)
        + 0.15 * np.sin(max(3, round(freq_base * 3)) * theta + p3)
    )
    return curve * amp


def render_parallax_layer(
    width: int,
    height: int,
    *,
    pattern: str,
    base_rgba: tuple[int, int, int, int],
    accent_rgba: tuple[int, int, int, int],
    depth: float,
    seed: int,
) -> Image.Image:
    """Render one horizontally seamless RGBA parallax layer."""
    arr = np.zeros((height, width, 4), dtype=np.uint8)
    b = np.array(base_rgba, dtype=np.float32)
    a = np.array(accent_rgba, dtype=np.float32)

    if pattern == "sky":
        ys = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None, None]
        grad = b[None, None, :] * (1.0 - ys) + a[None, None, :] * ys
        arr[:] = np.clip(grad, 0, 255).astype(np.uint8)
        arr[:, :, 3] = 255
        return Image.fromarray(arr, mode="RGBA")

    if pattern == "clouds":
        ridge = _periodic_profile(width, seed=seed, freq_base=3.0, amp=0.12)
        center_y = int(height * 0.28)
        for x in range(width):
            cy = int(center_y + ridge[x] * height)
            band_h = max(3, int(height * (0.08 + 0.05 * math.sin(2.0 * math.pi * 2 * x / width + seed))))
            y0 = max(0, cy - band_h // 2)
            y1 = min(height, cy + band_h // 2)
            arr[y0:y1, x] = np.array(accent_rgba[:3] + (220,), dtype=np.uint8)
        return Image.fromarray(arr, mode="RGBA")

    if pattern == "city":
        blocks = max(6, min(24, width // 12))
        block_w = max(4, width // blocks)
        rng = np.random.default_rng(seed)
        heights = rng.integers(int(height * 0.25), int(height * 0.65), size=blocks)
        for x in range(width):
            bi = (x // block_w) % blocks
            bh = int(heights[bi])
            y0 = max(0, height - bh)
            arr[y0:height, x] = np.array(base_rgba[:3] + (255,), dtype=np.uint8)
            if (x % block_w) in (2, block_w - 3) and bh > 10:
                for wy in range(y0 + 3, height - 3, 5):
                    arr[wy : wy + 2, x] = np.array(accent_rgba[:3] + (255,), dtype=np.uint8)
        return Image.fromarray(arr, mode="RGBA")

    # hills / mountains / forest silhouettes using strictly periodic harmonics
    freq = 2.0 if pattern in ("hills", "mountains") else 5.0
    amp = 0.18 if pattern == "hills" else (0.24 if pattern == "mountains" else 0.12)
    base_line = 0.56 if pattern in ("hills", "mountains") else 0.68
    curve = _periodic_profile(width, seed=seed, freq_base=freq, amp=amp)
    for x in range(width):
        y_top = int(np.clip((base_line + curve[x]) * height, 2, height - 2))
        arr[y_top:height, x] = np.array(base_rgba[:3] + (255,), dtype=np.uint8)
        rim_end = min(height, y_top + max(2, height // 24))
        arr[y_top:rim_end, x] = np.array(accent_rgba[:3] + (255,), dtype=np.uint8)

    return Image.fromarray(arr, mode="RGBA")


def build_parallax_bundle(
    *,
    width: int = 256,
    height: int = 128,
    layers: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build multi-layer horizontally seamless parallax images + seam proofs."""
    w = bounded_int(width, "width", 32, MAX_PARALLAX_WIDTH)
    h = bounded_int(height, "height", 16, MAX_PARALLAX_HEIGHT)
    raw_layers = layers if isinstance(layers, list) and layers else [
        {"name": "sky", "depth": 0.1, "baseColor": "#1d2b53", "accentColor": "#ff77a8", "pattern": "sky"},
        {"name": "mountains", "depth": 0.35, "baseColor": "#403353", "accentColor": "#6b5478", "pattern": "mountains"},
        {"name": "forest", "depth": 0.7, "baseColor": "#1d4d38", "accentColor": "#357a55", "pattern": "forest"},
    ]
    if len(raw_layers) > 8:
        raise ValueError("视差背景最多支持 8 层。")

    out_layers: list[dict[str, Any]] = []
    all_seams_ok = True
    seen: set[str] = set()
    for idx, ly in enumerate(raw_layers):
        if not isinstance(ly, dict):
            raise ValueError(f"layers[{idx}] 必须为对象。")
        lname = sanitize_slug(ly.get("name"), f"layer_{idx}")
        if lname in seen:
            lname = f"{lname}_{idx}"
        seen.add(lname)
        depth = bounded_float(ly.get("depth", round((idx + 1) / (len(raw_layers) + 1), 2)), f"layers[{idx}].depth", 0.0, 2.0)
        pattern = str(ly.get("pattern") or ("sky" if idx == 0 else "hills")).strip().lower()
        if pattern not in _ALLOWED_PATTERNS:
            raise ValueError(f"layers[{idx}].pattern 不支持：{pattern!r}（允许 {sorted(_ALLOWED_PATTERNS)}）")
        base_rgba = parse_hex_rgba(ly.get("baseColor", "#2d2a55"), f"layers[{idx}].baseColor")
        accent_rgba = parse_hex_rgba(ly.get("accentColor", "#5f5585"), f"layers[{idx}].accentColor")
        img = render_parallax_layer(
            w,
            h,
            pattern=pattern,
            base_rgba=base_rgba,
            accent_rgba=accent_rgba,
            depth=depth,
            seed=17 + idx * 31,
        )
        seam = audit_horizontal_seam(img)
        if not seam["passed"]:
            all_seams_ok = False
        out_layers.append(
            {
                "name": lname,
                "depth": depth,
                "pattern": pattern,
                "image": img,
                "seam": seam,
            }
        )
    return {
        "width": w,
        "height": h,
        "layers": out_layers,
        "seamProofPassed": all_seams_ok,
    }
