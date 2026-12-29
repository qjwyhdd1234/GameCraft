"""Deterministic 2D sprite frame post-processing: border-connected keying, quantization, outline, and anchor alignment."""

from __future__ import annotations

from typing import Any

import numpy as np
from PIL import Image

from .pixelspec import apply_pixel_outline
from .types import MAX_ATLAS_SIZE, MAX_FRAMES, bounded_int, parse_hex_rgba


def slice_grid_sheet(img: Image.Image, cols: int, rows: int) -> list[tuple[str, Image.Image]]:
    """Slice a uniform cols x rows sprite sheet into individual RGBA frames."""
    c = bounded_int(cols, "frameGrid.cols", 1, MAX_FRAMES)
    r = bounded_int(rows, "frameGrid.rows", 1, MAX_FRAMES)
    if c * r > MAX_FRAMES:
        raise ValueError(f"网格切帧总数 {c * r} 超过上限 {MAX_FRAMES}。")
    rgba = img.convert("RGBA")
    w, h = rgba.size
    if w < c or h < r:
        raise ValueError(f"图像尺寸 {w}x{h} 小于网格 {c}x{r}。")
    cw = w // c
    ch = h // r
    frames: list[tuple[str, Image.Image]] = []
    idx = 0
    for ry in range(r):
        for cx in range(c):
            crop = rgba.crop((cx * cw, ry * ch, (cx + 1) * cw, (ry + 1) * ch))
            frames.append((f"frame_{idx}", crop))
            idx += 1
    return frames


def key_background_border_connected(
    img: Image.Image,
    *,
    mode: str = "corner_auto",
    key_color: str | None = None,
    tolerance: int = 24,
    binary_alpha: bool = True,
) -> Image.Image:
    """Key out solid/noisy background connected to image borders using OpenCV connectedComponents.

    Using border-connected components protects interior pixels that happen to share the background hue.
    """
    rgba = img.convert("RGBA")
    arr = np.asarray(rgba, dtype=np.uint8).copy()
    h, w = arr.shape[:2]
    if h == 0 or w == 0:
        return rgba

    tol = bounded_int(tolerance, "keyBackground.tolerance", 0, 128)
    m = str(mode or "corner_auto").strip().lower()
    if m == "none":
        return rgba

    if m == "chroma" and key_color:
        kr, kg, kb, _ = parse_hex_rgba(key_color, "keyBackground.color")
        ref_rgb = np.array([kr, kg, kb], dtype=np.int16)
    else:
        # Median of 4 corners for noise robustness
        corners = np.array(
            [arr[0, 0, :3], arr[0, w - 1, :3], arr[h - 1, 0, :3], arr[h - 1, w - 1, :3]],
            dtype=np.int16,
        )
        ref_rgb = np.median(corners, axis=0).astype(np.int16)

    rgb = arr[:, :, :3].astype(np.int16)
    dist = np.max(np.abs(rgb - ref_rgb), axis=2)
    candidate_bg = ((dist <= tol) | (arr[:, :, 3] == 0)).astype(np.uint8)

    # Keep application startup and tool discovery independent of OpenCV.
    import cv2

    num_labels, labels = cv2.connectedComponents(candidate_bg, connectivity=4)
    if num_labels <= 1:
        return rgba

    border_labels: set[int] = set()
    border_labels.update(int(x) for x in labels[0, :] if x > 0)
    border_labels.update(int(x) for x in labels[h - 1, :] if x > 0)
    border_labels.update(int(x) for x in labels[:, 0] if x > 0)
    border_labels.update(int(x) for x in labels[:, w - 1] if x > 0)

    if not border_labels:
        return rgba

    bg_mask = np.isin(labels, list(border_labels))
    arr[bg_mask, 3] = 0
    arr[bg_mask, :3] = 0

    if binary_alpha:
        arr[:, :, 3] = np.where(arr[:, :, 3] >= 128, 255, 0).astype(np.uint8)
        arr[arr[:, :, 3] == 0, :3] = 0
    return Image.fromarray(arr, mode="RGBA")


def quantize_palette_rgba(frames: list[Image.Image], max_colors: int) -> list[Image.Image]:
    """Quantize opaque pixels across all frames to a single shared <= max_colors palette."""
    k = bounded_int(max_colors, "maxColors", 2, 256)
    # Build a horizontal strip of all opaque pixels to fit one consistent shared palette
    opaque_chunks = []
    for im in frames:
        arr = np.asarray(im.convert("RGBA"), dtype=np.uint8)
        vis = arr[arr[:, :, 3] > 0][:, :3]
        if vis.size > 0:
            opaque_chunks.append(vis)
    if not opaque_chunks:
        return [im.convert("RGBA") for im in frames]

    all_rgb = np.concatenate(opaque_chunks, axis=0)
    uniq = np.unique(all_rgb, axis=0)
    if len(uniq) <= k:
        return [im.convert("RGBA") for im in frames]

    # Deterministic Pillow MEDIANCUT on a compact RGB image containing all opaque pixels
    n = len(all_rgb)
    side = max(1, int(np.ceil(np.sqrt(n))))
    padded = np.zeros((side * side, 3), dtype=np.uint8)
    padded[:n] = all_rgb
    sample_im = Image.fromarray(padded.reshape((side, side, 3)), mode="RGB")
    quant_pal_im = sample_im.quantize(colors=k, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    raw_pal = quant_pal_im.getpalette()[: k * 3]
    pal_rgb = np.array(raw_pal, dtype=np.int16).reshape(-1, 3)

    out_frames: list[Image.Image] = []
    for im in frames:
        arr = np.asarray(im.convert("RGBA"), dtype=np.uint8).copy()
        vis_mask = arr[:, :, 3] > 0
        if vis_mask.any():
            px = arr[:, :, :3][vis_mask].astype(np.int16)
            # Squared Euclidean distance to shared palette entries
            diffs = px[:, None, :] - pal_rgb[None, :, :]
            dists = np.sum(diffs * diffs, axis=2)
            nearest = np.argmin(dists, axis=1)
            arr[:, :, :3][vis_mask] = pal_rgb[nearest].astype(np.uint8)
        out_frames.append(Image.fromarray(arr, mode="RGBA"))
    return out_frames


def align_frames_to_anchor(
    frames: list[Image.Image],
    *,
    anchor: str = "bottom_center",
    pad: int = 1,
) -> tuple[list[Image.Image], tuple[int, int]]:
    """Register all frames onto a uniform canvas aligned by bottom_center or center to prevent animation jitter."""
    if not frames:
        return [], (0, 0)
    crops: list[Image.Image | None] = []
    max_w = 1
    max_h = 1
    for im in frames:
        rgba = im.convert("RGBA")
        bbox = rgba.getbbox()
        if bbox is None:
            crops.append(None)
            continue
        cropped = rgba.crop(bbox)
        crops.append(cropped)
        max_w = max(max_w, cropped.width)
        max_h = max(max_h, cropped.height)

    p = max(0, min(16, int(pad)))
    cell_w = min(MAX_ATLAS_SIZE, max_w + p * 2)
    cell_h = min(MAX_ATLAS_SIZE, max_h + p * 2)
    mode = str(anchor or "bottom_center").strip().lower()

    aligned: list[Image.Image] = []
    for cropped in crops:
        cell = Image.new("RGBA", (cell_w, cell_h), (0, 0, 0, 0))
        if cropped is not None:
            ox = (cell_w - cropped.width) // 2
            if mode == "center":
                oy = (cell_h - cropped.height) // 2
            else:
                oy = cell_h - p - cropped.height
            cell.paste(cropped, (ox, oy), cropped)
        aligned.append(cell)
    return aligned, (cell_w, cell_h)


def process_sprite_frames(
    named_frames: list[tuple[str, Image.Image]],
    *,
    key_background: dict[str, Any] | None = None,
    max_colors: int | None = None,
    outline: dict[str, Any] | None = None,
    align_anchor: str | None = "bottom_center",
    binary_alpha: bool = True,
) -> tuple[list[tuple[str, Image.Image]], tuple[int, int]]:
    """Run full deterministic sprite cleanup pipeline on named RGBA frames."""
    names = [n for n, _ in named_frames]
    imgs = [im.convert("RGBA") for _, im in named_frames]

    if isinstance(key_background, dict) and str(key_background.get("mode") or "none").lower() != "none":
        mode = str(key_background.get("mode") or "corner_auto")
        tol = int(key_background.get("tolerance", 24))
        kcol = key_background.get("color")
        imgs = [
            key_background_border_connected(im, mode=mode, key_color=kcol, tolerance=tol, binary_alpha=binary_alpha)
            for im in imgs
        ]

    if max_colors is not None:
        imgs = quantize_palette_rgba(imgs, max_colors)

    if align_anchor and str(align_anchor).strip().lower() != "none":
        pad = 2 if (isinstance(outline, dict) and outline.get("enabled")) else 1
        imgs, cell_size = align_frames_to_anchor(imgs, anchor=str(align_anchor), pad=pad)
    else:
        cell_size = imgs[0].size if imgs else (0, 0)

    if isinstance(outline, dict) and outline.get("enabled"):
        out_rgba = parse_hex_rgba(outline.get("color", "#111118"), "outline.color")
        imgs = [apply_pixel_outline(im, out_rgba) for im in imgs]

    return list(zip(names, imgs)), cell_size
