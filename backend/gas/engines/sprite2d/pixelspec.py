"""Deterministic PixelSpec 2D/pixel-art layered renderer & patch applicator."""

from __future__ import annotations

import copy
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

from .types import (
    MAX_FRAMES,
    MAX_LAYERS,
    MAX_OPS_PER_LAYER,
    MAX_PALETTE_COLORS,
    MAX_PIXELSPEC_SIZE,
    MAX_SCALE,
    bounded_int,
    parse_hex_rgba,
    sanitize_slug,
)

_ALLOWED_OPS = frozenset({"rect", "ellipse", "polygon", "line", "pixel", "pixel_stamp"})
_ALLOWED_FRAME_KEYS = frozenset({"name", "offsets", "layerOffsets", "hideLayers", "showLayers"})


def _resolve_color(color_ref: Any, palette: dict[str, tuple[int, int, int, int]], field: str) -> tuple[int, int, int, int]:
    if not isinstance(color_ref, str) or not color_ref.strip():
        raise ValueError(f"{field} 缺少颜色键或十六进制颜色。")
    key = color_ref.strip()
    if key in palette:
        return palette[key]
    return parse_hex_rgba(key, field)


def normalize_pixelspec(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a structured PixelSpec into a canonical, deterministic dict."""
    if not isinstance(raw, dict):
        raise ValueError("PixelSpec 必须为对象。")
    title = str(raw.get("title") or raw.get("name") or "").strip()
    if not title:
        raise ValueError("缺少资产标题 title。")
    title = title[:80]

    width = bounded_int(raw.get("width", 32), "width", 4, MAX_PIXELSPEC_SIZE)
    height = bounded_int(raw.get("height", 32), "height", 4, MAX_PIXELSPEC_SIZE)
    scale = bounded_int(raw.get("scale", 1), "scale", 1, MAX_SCALE)
    if width * scale > MAX_PIXELSPEC_SIZE * 2 or height * scale > MAX_PIXELSPEC_SIZE * 2:
        raise ValueError(f"放大后尺寸过大：{width * scale}x{height * scale}。")

    raw_palette = raw.get("palette") or {}
    if not isinstance(raw_palette, dict):
        raise ValueError("palette 必须为键值对对象。")
    if len(raw_palette) > MAX_PALETTE_COLORS:
        raise ValueError(f"palette 颜色数超限（上限 {MAX_PALETTE_COLORS}）。")
    palette_hex: dict[str, str] = {}
    palette_rgba: dict[str, tuple[int, int, int, int]] = {}
    for k, v in raw_palette.items():
        ks = str(k).strip()
        if not ks:
            continue
        rgba = parse_hex_rgba(v, f"palette.{ks}")
        palette_hex[ks] = str(v).strip().lower()
        palette_rgba[ks] = rgba

    raw_layers = raw.get("layers")
    if not isinstance(raw_layers, list) or not raw_layers:
        raise ValueError("layers 必须为非空数组。")
    if len(raw_layers) > MAX_LAYERS:
        raise ValueError(f"layers 数量超限（上限 {MAX_LAYERS}）。")

    norm_layers: list[dict[str, Any]] = []
    seen_layer_names: set[str] = set()
    for li, lyr in enumerate(raw_layers):
        if not isinstance(lyr, dict):
            raise ValueError(f"layers[{li}] 必须为对象。")
        lname = sanitize_slug(lyr.get("name"), f"layer_{li + 1}")
        if lname in seen_layer_names:
            lname = f"{lname}_{li + 1}"
        seen_layer_names.add(lname)
        ops = lyr.get("ops")
        if ops is None:
            ops = []
        if not isinstance(ops, list):
            raise ValueError(f"layers[{li}].ops 必须为数组。")
        if len(ops) > MAX_OPS_PER_LAYER:
            raise ValueError(f"layers[{li}].ops 超过上限 {MAX_OPS_PER_LAYER}。")

        norm_ops: list[dict[str, Any]] = []
        for oi, op_obj in enumerate(ops):
            if not isinstance(op_obj, dict):
                raise ValueError(f"layers[{li}].ops[{oi}] 必须为对象。")
            op_kind = str(op_obj.get("op") or op_obj.get("type") or "").strip().lower()
            if op_kind not in _ALLOWED_OPS:
                raise ValueError(f"layers[{li}].ops[{oi}].op 不支持：{op_kind!r}（允许 {sorted(_ALLOWED_OPS)}）")
            if op_kind in ("rect", "ellipse"):
                x = bounded_int(op_obj.get("x", 0), f"ops[{oi}].x", -width, width * 2)
                y = bounded_int(op_obj.get("y", 0), f"ops[{oi}].y", -height, height * 2)
                w_raw = op_obj["w"] if "w" in op_obj else op_obj.get("width", 1)
                h_raw = op_obj["h"] if "h" in op_obj else op_obj.get("height", 1)
                w = bounded_int(w_raw, f"ops[{oi}].w", 1, width * 2)
                h = bounded_int(h_raw, f"ops[{oi}].h", 1, height * 2)
                _resolve_color(op_obj.get("color"), palette_rgba, f"ops[{oi}].color")
                norm_ops.append({"op": op_kind, "x": x, "y": y, "w": w, "h": h, "color": str(op_obj["color"]).strip()})
            elif op_kind == "pixel":
                x = bounded_int(op_obj.get("x", 0), f"ops[{oi}].x", -width, width * 2)
                y = bounded_int(op_obj.get("y", 0), f"ops[{oi}].y", -height, height * 2)
                _resolve_color(op_obj.get("color"), palette_rgba, f"ops[{oi}].color")
                norm_ops.append({"op": "pixel", "x": x, "y": y, "color": str(op_obj["color"]).strip()})
            elif op_kind == "line":
                x0 = bounded_int(op_obj.get("x0", 0), f"ops[{oi}].x0", -width, width * 2)
                y0 = bounded_int(op_obj.get("y0", 0), f"ops[{oi}].y0", -height, height * 2)
                x1 = bounded_int(op_obj.get("x1", 0), f"ops[{oi}].x1", -width, width * 2)
                y1 = bounded_int(op_obj.get("y1", 0), f"ops[{oi}].y1", -height, height * 2)
                lw = bounded_int(op_obj.get("width", 1), f"ops[{oi}].width", 1, 32)
                _resolve_color(op_obj.get("color"), palette_rgba, f"ops[{oi}].color")
                norm_ops.append({"op": "line", "x0": x0, "y0": y0, "x1": x1, "y1": y1, "width": lw, "color": str(op_obj["color"]).strip()})
            elif op_kind == "polygon":
                pts = op_obj.get("points")
                if not isinstance(pts, list) or len(pts) < 3 or len(pts) > 64:
                    raise ValueError(f"ops[{oi}].points 必须包含 3..64 个二维坐标。")
                clean_pts = []
                for pi, pt in enumerate(pts):
                    if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                        raise ValueError(f"ops[{oi}].points[{pi}] 必须为 [x, y]。")
                    px = bounded_int(pt[0], f"points[{pi}][0]", -width, width * 2)
                    py = bounded_int(pt[1], f"points[{pi}][1]", -height, height * 2)
                    clean_pts.append([px, py])
                _resolve_color(op_obj.get("color"), palette_rgba, f"ops[{oi}].color")
                norm_ops.append({"op": "polygon", "points": clean_pts, "color": str(op_obj["color"]).strip()})
            elif op_kind == "pixel_stamp":
                x = bounded_int(op_obj.get("x", 0), f"ops[{oi}].x", -width, width * 2)
                y = bounded_int(op_obj.get("y", 0), f"ops[{oi}].y", -height, height * 2)
                rows = op_obj.get("rows")
                cmap = op_obj.get("colorMap")
                if not isinstance(rows, list) or not rows or len(rows) > 64:
                    raise ValueError(f"ops[{oi}].rows 必须为 1..64 行字符串。")
                if not isinstance(cmap, dict) or not cmap:
                    raise ValueError(f"ops[{oi}].colorMap 必须为非空字符映射。")
                clean_rows: list[str] = []
                for ri, row in enumerate(rows):
                    if not isinstance(row, str) or len(row) > 64:
                        raise ValueError(f"ops[{oi}].rows[{ri}] 必须为 <=64 字符的字符串。")
                    clean_rows.append(row)
                clean_cmap: dict[str, str] = {}
                for ch, cref in cmap.items():
                    if not isinstance(ch, str) or len(ch) != 1:
                        raise ValueError(f"ops[{oi}].colorMap 键必须为单字符：{ch!r}")
                    if cref is None or (isinstance(cref, str) and cref.strip().lower() in ("", "transparent", "none")):
                        continue
                    _resolve_color(cref, palette_rgba, f"ops[{oi}].colorMap.{ch}")
                    clean_cmap[ch] = str(cref).strip()
                if not clean_cmap:
                    raise ValueError(f"ops[{oi}].colorMap 必须至少包含一个非透明颜色映射。")
                norm_ops.append({"op": "pixel_stamp", "x": x, "y": y, "rows": clean_rows, "colorMap": clean_cmap})

        norm_layers.append(
            {
                "name": lname,
                "visible": bool(lyr.get("visible", True)),
                "mirrorX": bool(lyr.get("mirrorX", False)),
                "mirrorY": bool(lyr.get("mirrorY", False)),
                "ops": norm_ops,
            }
        )

    raw_frames = raw.get("frames")
    norm_frames: list[dict[str, Any]] = []
    if raw_frames is None:
        norm_frames = [{"name": "frame_0", "offsets": {}, "hideLayers": [], "showLayers": []}]
    else:
        if not isinstance(raw_frames, list) or not raw_frames:
            raise ValueError("frames 必须为非空数组。")
        if len(raw_frames) > MAX_FRAMES:
            raise ValueError(f"frames 数量超限（上限 {MAX_FRAMES}）。")
        seen_fnames: set[str] = set()
        for fi, fr in enumerate(raw_frames):
            if not isinstance(fr, dict):
                raise ValueError(f"frames[{fi}] 必须为对象。")
            unknown_fr_keys = sorted(set(fr.keys()) - _ALLOWED_FRAME_KEYS)
            if unknown_fr_keys:
                raise ValueError(
                    f"frames[{fi}] 包含不支持的字段：{', '.join(unknown_fr_keys)}"
                    "（允许字段：name, offsets, hideLayers, showLayers）。"
                )
            if "offsets" in fr and "layerOffsets" in fr:
                raise ValueError(f"frames[{fi}] 不能同时传入 offsets 与 layerOffsets。")
            fname = sanitize_slug(fr.get("name"), f"frame_{fi}")
            if fname in seen_fnames:
                fname = f"{fname}_{fi}"
            seen_fnames.add(fname)
            offsets_raw = fr.get("offsets") if "offsets" in fr else (fr.get("layerOffsets") or {})
            if offsets_raw is None:
                offsets_raw = {}
            if not isinstance(offsets_raw, dict):
                raise ValueError(f"frames[{fi}].offsets 必须为对象（{{layerName: [dx, dy]}}）。")
            clean_offsets: dict[str, list[int]] = {}
            for lk, lv in offsets_raw.items():
                lkey = str(lk).strip()
                if lkey not in seen_layer_names:
                    raise ValueError(
                        f"frames[{fi}].offsets 引用了不存在的图层 '{lkey}'"
                        f"（可用图层：{', '.join(sorted(seen_layer_names))}）。"
                    )
                if not isinstance(lv, (list, tuple)) or len(lv) != 2:
                    raise ValueError(f"frames[{fi}].offsets.{lkey} 必须为 [dx, dy]。")
                clean_offsets[lkey] = [
                    bounded_int(lv[0], "dx", -width, width),
                    bounded_int(lv[1], "dy", -height, height),
                ]
            raw_hide = fr.get("hideLayers") or []
            raw_show = fr.get("showLayers") or []
            if not isinstance(raw_hide, list) or not isinstance(raw_show, list):
                raise ValueError(f"frames[{fi}].hideLayers/showLayers 必须为图层名数组。")
            clean_hide: list[str] = []
            for hname in raw_hide:
                hs = str(hname).strip() if isinstance(hname, str) else ""
                if hs and hs not in seen_layer_names:
                    raise ValueError(
                        f"frames[{fi}].hideLayers 引用了不存在的图层 '{hs}'"
                        f"（可用图层：{', '.join(sorted(seen_layer_names))}）。"
                    )
                if hs:
                    clean_hide.append(hs)
            clean_show: list[str] = []
            for sname in raw_show:
                ss = str(sname).strip() if isinstance(sname, str) else ""
                if ss and ss not in seen_layer_names:
                    raise ValueError(
                        f"frames[{fi}].showLayers 引用了不存在的图层 '{ss}'"
                        f"（可用图层：{', '.join(sorted(seen_layer_names))}）。"
                    )
                if ss:
                    clean_show.append(ss)
            norm_frames.append(
                {
                    "name": fname,
                    "offsets": clean_offsets,
                    "hideLayers": clean_hide,
                    "showLayers": clean_show,
                }
            )

    raw_outline = raw.get("outline")
    outline_cfg = {"enabled": False, "color": "#111118"}
    if isinstance(raw_outline, dict):
        en = bool(raw_outline.get("enabled", False))
        col_ref = str(raw_outline.get("color") or "#111118").strip()
        if en:
            _resolve_color(col_ref, palette_rgba, "outline.color")
        outline_cfg = {"enabled": en, "color": col_ref}

    return {
        "schemaVersion": "gamecraft.pixelspec.v1",
        "title": title,
        "width": width,
        "height": height,
        "scale": scale,
        "palette": palette_hex,
        "layers": norm_layers,
        "frames": norm_frames,
        "outline": outline_cfg,
    }


def apply_pixelspec_patches(base_spec: dict[str, Any], args: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Apply partial patches (palette merge, layerPatches, removeLayers, addLayers, etc.) atomically."""
    merged = copy.deepcopy(base_spec)
    issues: list[str] = []

    for scalar_k in ("title", "width", "height", "scale", "outline", "frames"):
        if scalar_k in args and args[scalar_k] is not None:
            merged[scalar_k] = copy.deepcopy(args[scalar_k])

    if isinstance(args.get("palette"), dict):
        pal = dict(merged.get("palette") or {})
        pal.update(copy.deepcopy(args["palette"]))
        merged["palette"] = pal

    if args.get("layers") is not None:
        merged["layers"] = copy.deepcopy(args["layers"])
        return merged, issues

    layers = copy.deepcopy(merged.get("layers") or [])

    def _find_layer(ref: Any) -> int | None:
        if isinstance(ref, int) and not isinstance(ref, bool):
            return ref if 0 <= ref < len(layers) else None
        if isinstance(ref, str):
            s = ref.strip()
            for i, ly in enumerate(layers):
                if isinstance(ly, dict) and str(ly.get("name") or "") == s:
                    return i
        return None

    if args.get("layerPatches") is not None:
        patches = args["layerPatches"]
        if not isinstance(patches, list):
            issues.append("layerPatches 必须为数组。")
        else:
            for pi, p in enumerate(patches):
                if not isinstance(p, dict):
                    issues.append(f"layerPatches[{pi}] 必须为对象。")
                    continue
                target_idx = _find_layer(p.get("name") if p.get("name") is not None else p.get("index"))
                if target_idx is None:
                    issues.append(f"layerPatches[{pi}] 未找到目标图层：{p.get('name') or p.get('index')}")
                    continue
                ly = layers[target_idx]
                for k, v in p.items():
                    if k in ("index",):
                        continue
                    ly[k] = copy.deepcopy(v)

    if args.get("removeLayers") is not None:
        rems = args["removeLayers"]
        if not isinstance(rems, list):
            issues.append("removeLayers 必须为数组。")
        else:
            drop: set[int] = set()
            for ri, ref in enumerate(rems):
                idx = _find_layer(ref)
                if idx is None:
                    issues.append(f"removeLayers[{ri}] 未找到目标图层：{ref}")
                else:
                    drop.add(idx)
            if drop:
                layers = [ly for i, ly in enumerate(layers) if i not in drop]

    if args.get("addLayers") is not None:
        adds = args["addLayers"]
        if not isinstance(adds, list):
            issues.append("addLayers 必须为数组。")
        else:
            layers.extend(copy.deepcopy(adds))

    merged["layers"] = layers
    if issues:
        return copy.deepcopy(base_spec), issues
    return merged, issues


def _draw_layer_ops(
    width: int,
    height: int,
    ops: list[dict[str, Any]],
    palette_rgba: dict[str, tuple[int, int, int, int]],
    *,
    dx: int = 0,
    dy: int = 0,
    mirror_x: bool = False,
    mirror_y: bool = False,
) -> Image.Image:
    layer_img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer_img, "RGBA")

    for op_obj in ops:
        kind = op_obj["op"]
        if kind == "rect":
            col = _resolve_color(op_obj["color"], palette_rgba, "color")
            x0, y0 = op_obj["x"] + dx, op_obj["y"] + dy
            x1, y1 = x0 + op_obj["w"] - 1, y0 + op_obj["h"] - 1
            draw.rectangle([x0, y0, x1, y1], fill=col)
        elif kind == "ellipse":
            col = _resolve_color(op_obj["color"], palette_rgba, "color")
            x0, y0 = op_obj["x"] + dx, op_obj["y"] + dy
            x1, y1 = x0 + op_obj["w"] - 1, y0 + op_obj["h"] - 1
            draw.ellipse([x0, y0, x1, y1], fill=col)
        elif kind == "pixel":
            col = _resolve_color(op_obj["color"], palette_rgba, "color")
            px, py = op_obj["x"] + dx, op_obj["y"] + dy
            if 0 <= px < width and 0 <= py < height:
                layer_img.putpixel((px, py), col)
        elif kind == "line":
            col = _resolve_color(op_obj["color"], palette_rgba, "color")
            draw.line(
                [op_obj["x0"] + dx, op_obj["y0"] + dy, op_obj["x1"] + dx, op_obj["y1"] + dy],
                fill=col,
                width=int(op_obj.get("width", 1)),
            )
        elif kind == "polygon":
            col = _resolve_color(op_obj["color"], palette_rgba, "color")
            pts = [(p[0] + dx, p[1] + dy) for p in op_obj["points"]]
            draw.polygon(pts, fill=col)
        elif kind == "pixel_stamp":
            ox, oy = op_obj["x"] + dx, op_obj["y"] + dy
            cmap = {ch: _resolve_color(ref, palette_rgba, f"colorMap.{ch}") for ch, ref in op_obj["colorMap"].items()}
            for ry, row in enumerate(op_obj["rows"]):
                py = oy + ry
                if not (0 <= py < height):
                    continue
                for rx, ch in enumerate(row):
                    if ch in cmap:
                        px = ox + rx
                        if 0 <= px < width:
                            layer_img.putpixel((px, py), cmap[ch])

    if mirror_x:
        flipped = layer_img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        layer_img = Image.alpha_composite(layer_img, flipped)
    if mirror_y:
        flipped_y = layer_img.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        layer_img = Image.alpha_composite(layer_img, flipped_y)
    return layer_img


def apply_pixel_outline(img: Image.Image, outline_rgba: tuple[int, int, int, int]) -> Image.Image:
    """Add crisp 1px 4-neighbor outer outline on transparent pixels bordering opaque pixels."""
    arr = np.asarray(img.convert("RGBA"), dtype=np.uint8).copy()
    opaque = arr[:, :, 3] > 0
    if not opaque.any():
        return img
    padded = np.pad(opaque, 1, mode="constant", constant_values=False)
    dilated = (
        padded[:-2, 1:-1]
        | padded[2:, 1:-1]
        | padded[1:-1, :-2]
        | padded[1:-1, 2:]
    )
    border = dilated & (~opaque)
    arr[border] = np.array(outline_rgba, dtype=np.uint8)
    return Image.fromarray(arr, mode="RGBA")


def render_pixelspec_frames(spec: dict[str, Any]) -> list[tuple[str, Image.Image]]:
    """Deterministically render all frames defined in a normalized PixelSpec."""
    w = int(spec["width"])
    h = int(spec["height"])
    scale = int(spec.get("scale", 1))
    palette_rgba = {k: parse_hex_rgba(v, f"palette.{k}") for k, v in (spec.get("palette") or {}).items()}
    outline = spec.get("outline") or {}
    outline_en = bool(outline.get("enabled", False))
    outline_rgba = _resolve_color(outline.get("color", "#111118"), palette_rgba, "outline.color") if outline_en else None

    rendered: list[tuple[str, Image.Image]] = []
    for frame in spec.get("frames") or [{"name": "frame_0", "offsets": {}, "hideLayers": [], "showLayers": []}]:
        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        offsets = frame.get("offsets") or {}
        hidden = set(frame.get("hideLayers") or [])
        shown = set(frame.get("showLayers") or [])
        for lyr in spec["layers"]:
            lname = lyr["name"]
            visible = lyr.get("visible", True)
            if lname in hidden:
                visible = False
            if lname in shown:
                visible = True
            if not visible:
                continue
            dx, dy = offsets.get(lname, (0, 0))
            layer_img = _draw_layer_ops(
                w,
                h,
                lyr.get("ops") or [],
                palette_rgba,
                dx=int(dx),
                dy=int(dy),
                mirror_x=bool(lyr.get("mirrorX", False)),
                mirror_y=bool(lyr.get("mirrorY", False)),
            )
            canvas = Image.alpha_composite(canvas, layer_img)
        if outline_en and outline_rgba is not None:
            canvas = apply_pixel_outline(canvas, outline_rgba)
        if scale > 1:
            canvas = canvas.resize((w * scale, h * scale), resample=Image.Resampling.NEAREST)
        rendered.append((str(frame["name"]), canvas))
    return rendered
