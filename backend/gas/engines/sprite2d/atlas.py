"""Deterministic sprite-sheet atlas packer and multi-engine metadata exporters (Web/Phaser, Aseprite, Godot)."""

from __future__ import annotations

import math
from typing import Any

from PIL import Image

from .types import MAX_ATLAS_SIZE, MAX_FRAMES, bounded_int


def pack_uniform_atlas(
    named_frames: list[tuple[str, Image.Image]],
    *,
    padding: int = 0,
    max_cols: int | None = None,
) -> tuple[Image.Image, list[dict[str, Any]]]:
    """Pack uniform-or-padded frames into a compact deterministic RGBA atlas PNG."""
    if not named_frames:
        raise ValueError("无法打包空帧序列。")
    if len(named_frames) > MAX_FRAMES:
        raise ValueError(f"帧数 {len(named_frames)} 超过上限 {MAX_FRAMES}。")
    pad = bounded_int(padding, "padding", 0, 16)
    cell_w = max(im.width for _, im in named_frames)
    cell_h = max(im.height for _, im in named_frames)
    count = len(named_frames)
    cols = min(count, max_cols) if (max_cols and max_cols > 0) else min(count, max(1, int(math.ceil(math.sqrt(count)))))
    rows = int(math.ceil(count / cols))

    atlas_w = cols * cell_w + max(0, cols - 1) * pad
    atlas_h = rows * cell_h + max(0, rows - 1) * pad
    if atlas_w > MAX_ATLAS_SIZE or atlas_h > MAX_ATLAS_SIZE:
        raise ValueError(f"打包后图集尺寸 {atlas_w}x{atlas_h} 超过上限 {MAX_ATLAS_SIZE}x{MAX_ATLAS_SIZE}。")

    atlas = Image.new("RGBA", (atlas_w, atlas_h), (0, 0, 0, 0))
    rects: list[dict[str, Any]] = []
    for idx, (fname, im) in enumerate(named_frames):
        col = idx % cols
        row = idx // cols
        x = col * (cell_w + pad)
        y = row * (cell_h + pad)
        rgba = im.convert("RGBA")
        # Bottom-center inside cell if frame is smaller than max cell
        ox = x + (cell_w - rgba.width) // 2
        oy = y + (cell_h - rgba.height)
        atlas.paste(rgba, (ox, oy), rgba)
        rects.append(
            {
                "index": idx,
                "name": str(fname),
                "x": x,
                "y": y,
                "w": cell_w,
                "h": cell_h,
                "sourceW": rgba.width,
                "sourceH": rgba.height,
            }
        )
    return atlas, rects


def build_web_animation_json(
    *,
    title: str,
    sheet_filename: str,
    atlas_size: tuple[int, int],
    frame_rects: list[dict[str, Any]],
    fps: int = 8,
    loop: bool = True,
    anchor: str = "bottom_center",
) -> dict[str, Any]:
    """Build standard GameCraft/Web animation.json directly consumable by Canvas/Phaser/WebGL."""
    eff_fps = max(1, min(60, int(fps)))
    dur_ms = int(round(1000.0 / eff_fps))
    anchor_uv = [0.5, 1.0] if anchor == "bottom_center" else [0.5, 0.5]
    return {
        "schemaVersion": "gamecraft.sprite_animation.v1",
        "title": title,
        "image": sheet_filename,
        "size": {"w": atlas_size[0], "h": atlas_size[1]},
        "fps": eff_fps,
        "loop": bool(loop),
        "anchor": {"name": anchor, "u": anchor_uv[0], "v": anchor_uv[1]},
        "frames": [
            {
                "name": r["name"],
                "frame": {"x": r["x"], "y": r["y"], "w": r["w"], "h": r["h"]},
                "durationMs": dur_ms,
            }
            for r in frame_rects
        ],
        "animations": {
            "default": {
                "frames": [r["name"] for r in frame_rects],
                "fps": eff_fps,
                "loop": bool(loop),
            }
        },
    }


def build_aseprite_json(
    *,
    sheet_filename: str,
    atlas_size: tuple[int, int],
    frame_rects: list[dict[str, Any]],
    fps: int = 8,
) -> dict[str, Any]:
    """Build Aseprite-compatible JSON hash metadata."""
    dur_ms = int(round(1000.0 / max(1, min(60, int(fps)))))
    frames_map: dict[str, Any] = {}
    for r in frame_rects:
        frames_map[r["name"]] = {
            "frame": {"x": r["x"], "y": r["y"], "w": r["w"], "h": r["h"]},
            "rotated": False,
            "trimmed": False,
            "spriteSourceSize": {"x": 0, "y": 0, "w": r["w"], "h": r["h"]},
            "sourceSize": {"w": r["w"], "h": r["h"]},
            "duration": dur_ms,
        }
    return {
        "frames": frames_map,
        "meta": {
            "app": "GameCraft Sprite2D",
            "version": "1.0",
            "image": sheet_filename,
            "format": "RGBA8888",
            "size": {"w": atlas_size[0], "h": atlas_size[1]},
            "scale": "1",
        },
    }


def build_godot_spriteframes_tres(
    *,
    sheet_filename: str,
    frame_rects: list[dict[str, Any]],
    fps: int = 8,
    loop: bool = True,
) -> str:
    """Build Godot 4 SpriteFrames .tres text resource using AtlasTexture sub-resources."""
    path = sheet_filename.replace("\\", "/").removeprefix("res://")
    if (any(part in ("", ".", "..") for part in path.split("/"))
            or any(ord(c) < 32 or c in '":' for c in path)):
        raise ValueError("Invalid Godot resource path")
    sheet_filename = f"res://{path}"
    lines: list[str] = [
        f'[gd_resource type="SpriteFrames" load_steps={len(frame_rects) + 2} format=3]',
        "",
        f'[ext_resource type="Texture2D" path="{sheet_filename}" id="1_sheet"]',
        "",
    ]
    sub_refs: list[str] = []
    for idx, r in enumerate(frame_rects):
        sid = f"AtlasTexture_{idx}"
        lines.append(f'[sub_resource type="AtlasTexture" id="{sid}"]')
        lines.append('atlas = ExtResource("1_sheet")')
        lines.append(f'region = Rect2({r["x"]}, {r["y"]}, {r["w"]}, {r["h"]})')
        lines.append("")
        sub_refs.append(f'{{\n"duration": 1.0,\n"texture": SubResource("{sid}")\n}}')

    frames_block = ", ".join(sub_refs)
    lines.append("[resource]")
    lines.append(
        "animations = [{\n"
        f'"frames": [{frames_block}],\n'
        f'"loop": {"true" if loop else "false"},\n'
        '"name": &"default",\n'
        f'"speed": {float(max(1, min(60, int(fps)))):.1f}\n'
        "}]"
    )
    return "\n".join(lines) + "\n"
