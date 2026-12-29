"""Deterministic 2D pixel-art, sprite-sheet, and tileset/parallax seam QA gates."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from .types import DEFAULT_PIXEL_QA_MAX_COLORS, MAX_ATLAS_SIZE, MAX_IMAGE_PIXELS


def audit_png_integrity(
    png_path: Path,
    *,
    expected_size: tuple[int, int] | None = None,
) -> tuple[bool, str, tuple[int, int] | None]:
    """Strictly verify PNG header, full decode, and optional exact dimensions."""
    if not png_path.is_file():
        return False, f"PNG 文件不存在：{png_path.name}", None
    try:
        if png_path.stat().st_size <= 0:
            return False, f"PNG 文件为空：{png_path.name}", None
    except OSError as exc:
        return False, f"无法读取 PNG：{exc}", None

    old_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(png_path) as im:
            im.verify()
        with Image.open(png_path) as im2:
            im2.load()
            if str(im2.format or "").upper() != "PNG":
                return False, f"文件并非有效 PNG 格式：{im2.format}", None
            w, h = im2.size
            if w <= 0 or h <= 0 or w > MAX_ATLAS_SIZE or h > MAX_ATLAS_SIZE:
                return False, f"PNG 尺寸超限：{w}x{h}", None
            if expected_size is not None and (w, h) != expected_size:
                return False, f"PNG 尺寸不匹配（期望 {expected_size[0]}x{expected_size[1]}，实际 {w}x{h}）", (w, h)
            return True, "", (w, h)
    except Exception as exc:
        return False, f"PNG 解码失败：{exc}", None
    finally:
        Image.MAX_IMAGE_PIXELS = old_limit


def audit_sprite_frames(
    frames: list[Image.Image],
    *,
    profile: str = "pixel",
    max_colors: int = DEFAULT_PIXEL_QA_MAX_COLORS,
    expected_size: tuple[int, int] | None = None,
    require_binary_alpha: bool | None = None,
) -> dict[str, Any]:
    """Run deterministic quality checks across one or more RGBA sprite frames."""
    errors: list[str] = []
    warnings: list[str] = []
    if not frames:
        return {
            "passed": False,
            "profile": profile,
            "errors": ["EMPTY_FRAMES: 未提供任何有效帧。"],
            "warnings": [],
            "metrics": {"frameCount": 0},
        }

    eff_binary = (profile == "pixel") if require_binary_alpha is None else bool(require_binary_alpha)
    all_rgb_colors: set[tuple[int, int, int]] = set()
    foot_ys: list[int] = []
    center_xs: list[float] = []
    semi_ratios: list[float] = []
    opaque_counts: list[int] = []
    sizes: list[tuple[int, int]] = []

    for idx, im in enumerate(frames):
        rgba = im.convert("RGBA")
        w, h = rgba.size
        sizes.append((w, h))
        if expected_size is not None and (w, h) != expected_size:
            errors.append(f"SIZE_MISMATCH: frame[{idx}] 尺寸 {w}x{h} 与期望 {expected_size[0]}x{expected_size[1]} 不符。")

        arr = np.asarray(rgba, dtype=np.uint8)
        alpha = arr[:, :, 3]
        visible_mask = alpha > 0
        vis_count = int(visible_mask.sum())
        opaque_counts.append(vis_count)

        if vis_count == 0:
            errors.append(f"EMPTY_OR_BLANK_IMAGE: frame[{idx}] 全透明无可见像素。")
            continue

        semi_mask = (alpha > 0) & (alpha < 255)
        semi_count = int(semi_mask.sum())
        semi_ratio = semi_count / max(1, vis_count)
        semi_ratios.append(semi_ratio)
        if eff_binary and semi_ratio > 0.02:
            errors.append(
                f"ALPHA_HALO: frame[{idx}] 存在 {semi_count} 个半透明杂边像素（占比 {semi_ratio:.1%}，像素风要求二值透明）。"
            )
        elif semi_ratio > 0.15:
            warnings.append(f"frame[{idx}] 半透明像素占比较高（{semi_ratio:.1%}），请检查抠图边缘。")

        rgb_vis = arr[:, :, :3][visible_mask]
        if rgb_vis.size > 0:
            uniq = np.unique(rgb_vis.reshape(-1, 3), axis=0)
            for row in uniq:
                all_rgb_colors.add((int(row[0]), int(row[1]), int(row[2])))
            if len(uniq) == 1 and vis_count == w * h:
                errors.append(f"EMPTY_OR_BLANK_IMAGE: frame[{idx}] 整幅画布为单一纯色填充，无有效图形轮廓。")

        ys, xs = np.nonzero(visible_mask)
        foot_ys.append(int(ys.max()))
        center_xs.append(float(xs.mean()))

    unique_colors = len(all_rgb_colors)
    if profile == "pixel" and max_colors > 0 and unique_colors > max_colors:
        errors.append(f"PALETTE_LIMIT_EXCEEDED: 总色数 {unique_colors} 超过像素预算上限 {max_colors}。")

    foot_drift = (max(foot_ys) - min(foot_ys)) if len(foot_ys) >= 2 else 0
    cx_drift = round(max(center_xs) - min(center_xs), 2) if len(center_xs) >= 2 else 0.0
    if len(foot_ys) >= 2 and sizes:
        max_allow_foot = max(3, int(sizes[0][1] * 0.2))
        if foot_drift > max_allow_foot:
            warnings.append(f"脚底锚点垂直抖动 {foot_drift}px（建议对齐到统一脚底基线）。")

    return {
        "passed": len(errors) == 0,
        "profile": profile,
        "errors": errors,
        "warnings": warnings,
        "metrics": {
            "frameCount": len(frames),
            "size": list(sizes[0]) if sizes else [0, 0],
            "uniqueColorCount": unique_colors,
            "maxColorsBudget": max_colors,
            "minVisiblePixels": min(opaque_counts) if opaque_counts else 0,
            "maxSemiAlphaRatio": round(max(semi_ratios), 4) if semi_ratios else 0.0,
            "footAnchorDriftPx": foot_drift,
            "centerXDriftPx": cx_drift,
        },
    }


def audit_horizontal_seam(img: Image.Image, *, max_mean_diff: float = 18.0) -> dict[str, Any]:
    """Verify horizontal tileability by comparing left edge (x=0) and right edge (x=w-1)."""
    rgba = img.convert("RGBA")
    arr = np.asarray(rgba, dtype=np.float32)
    if arr.shape[1] < 2:
        return {"passed": False, "meanEdgeDiff": 255.0, "reason": "宽度不足 2px"}
    left = arr[:, 0, :]
    right = arr[:, -1, :]
    mean_diff = float(np.abs(left - right).mean())
    passed = mean_diff <= max_mean_diff
    return {
        "passed": passed,
        "meanEdgeDiff": round(mean_diff, 3),
        "threshold": max_mean_diff,
    }


def audit_autotile_seams(
    tiles: dict[int, Image.Image],
    *,
    max_edge_diff: float = 8.0,
) -> dict[str, Any]:
    """Mathematically verify matching N/E/S/W bitmask edges across all Wang-16 / Blob-47 tile pairs.

    Bit convention: N=1, E=2, S=4, W=8.
    When tile A has E-bit == tile B has W-bit, A's right edge must match B's left edge.
    When tile A has S-bit == tile B has N-bit, A's bottom edge must match B's top edge.
    """
    arrays = {mask: np.asarray(im.convert("RGBA"), dtype=np.float32) for mask, im in tiles.items()}
    masks = sorted(arrays.keys())
    checked_pairs = 0
    mismatches: list[str] = []
    worst_diff = 0.0

    for a in masks:
        arr_a = arrays[a]
        a_e = bool(a & 2)
        a_s = bool(a & 4)
        for b in masks:
            arr_b = arrays[b]
            b_w = bool(b & 8)
            b_n = bool(b & 1)
            if a_e == b_w:
                diff_ew = float(np.abs(arr_a[:, -1, :] - arr_b[:, 0, :]).mean())
                checked_pairs += 1
                worst_diff = max(worst_diff, diff_ew)
                if diff_ew > max_edge_diff and len(mismatches) < 12:
                    mismatches.append(f"E/W seam mismatch mask {a}->{b}: diff={diff_ew:.2f}")
            if a_s == b_n:
                diff_sn = float(np.abs(arr_a[-1, :, :] - arr_b[0, :, :]).mean())
                checked_pairs += 1
                worst_diff = max(worst_diff, diff_sn)
                if diff_sn > max_edge_diff and len(mismatches) < 12:
                    mismatches.append(f"S/N seam mismatch mask {a}->{b}: diff={diff_sn:.2f}")

    return {
        "passed": len(mismatches) == 0 and checked_pairs > 0,
        "checkedPairs": checked_pairs,
        "worstEdgeDiff": round(worst_diff, 3),
        "threshold": max_edge_diff,
        "mismatches": mismatches,
    }
