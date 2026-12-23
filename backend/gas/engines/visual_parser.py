"""Smart content classification, pixel-hugging silhouette segmentation, palette extraction, and inspection sheets."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

class _LazyOptionalCv2:
    _mod: Any = None
    _loaded: bool = False

    def _ensure(self) -> Any:
        if not self._loaded:
            self._loaded = True
            try:
                import cv2 as _cv2  # type: ignore
                self._mod = _cv2
            except ImportError:
                self._mod = None
        return self._mod

    def __getattr__(self, item: str) -> Any:
        mod = self._ensure()
        if mod is None:
            raise ImportError("Module 'cv2' is not installed")
        return getattr(mod, item)

    def __bool__(self) -> bool:
        return self._ensure() is not None


cv2: Any = _LazyOptionalCv2()

TERRAIN_MAP_HINTS = (
    "map", "sector", "island", "terrain", "playtest", "world", "meadow", "homestead",
    "archipelago", "screen_capture", "studio", "before-after", "before_after", "live",
    "walk", "bridge", "ranch", "shore", "summit", "creek", "overlook", "village", "biome",
    "landscape", "panorama", "exterior", "scene", "level", "grass", "forest",
)

MODELING_HINTS = (
    "quad", "cycles", "showcase", "turntable", "render", "slime", "statue", "tower",
    "pillar", "arch", "tree", "willow", "pine", "glb", "model", "mesh", "prop", "deco",
    "aqueduct", "lighthouse", "windmill", "stele", "planter", "dish", "food", "cooking",
    "mushroom", "crystal", "gate", "shrine", "house", "cabin", "fence", "lamp", "rock",
    "boulder", "shrub", "bush", "flower", "vine",
)

CONCEPT_ART_HINTS = (
    "concept", "ref", "reference", "mood", "palette", "keyart", "target", "style",
    "sheet", "actual", "art", "bible", "lookdev", "inspiration", "env", "key_art",
    "mockup", "draft", "design", "compare",
)

UI_HUD_HINTS = (
    "hud", "icon", "ui", "popup", "drawer", "toolbar", "button", "atlas", "vfx",
    "particle", "texture", "normal", "roughness", "metalness", "albedo", "sprite",
    "menu", "inventory", "modal", "badge",
)


def classify_visual_asset(rel_path: str, *, source: str = "", title: str = "") -> dict[str, Any]:
    """Classify an image/asset to decide whether opening it triggers automatic visual decomposition.

    Auto-decompose categories (per user workflow):
      - terrain_map (地形 / 地图图)
      - modeling (3D 建模图 / 单模型隔离渲染)
      - concept_art (效果图 / 概念图)
    Click-to-decompose categories:
      - ui_hud (UI / 贴图 / 特效)
      - other (其他素材)
    """
    src = (source or "").lower()
    hay = f"{rel_path} {title}".lower().replace("\\", "/")

    if src == "isolated_model":
        return {"kind": "modeling", "label": "隔离模型", "autoDecompose": True}
    if src == "roblox_studio":
        return {"kind": "terrain_map", "label": "地形图", "autoDecompose": True}
    if src == "model_3d":
        return {"kind": "modeling", "label": "建模图", "autoDecompose": True}

    ui_hits = sum(1 for k in UI_HUD_HINTS if k in hay)
    concept_hits = sum(1 for k in CONCEPT_ART_HINTS if k in hay)
    terrain_hits = sum(1 for k in TERRAIN_MAP_HINTS if k in hay)
    model_hits = sum(1 for k in MODELING_HINTS if k in hay)

    if any(
        tok in hay
        for tok in (
            "_normal.", "_roughness.", "_metalness.", "_color.", "/icons/", "/vfx",
            "/clay-ui/", "clay-0", "hud-clay", "-hud-", "_hud_", "hud-pc", "hud-mobile",
            "toolbar", "drawer", "popup", "inventory", "modal",
        )
    ):
        return {"kind": "ui_hud", "label": "UI / 贴图", "autoDecompose": False}

    if any(tok in hay for tok in ("concept", "reference", "keyart", "mood", "lookdev", "actual-sheet", "compare-sheet")):
        return {"kind": "concept_art", "label": "效果图", "autoDecompose": True}

    if any(tok in hay for tok in ("_quad.", "_cycles.", "showcase", "turntable", "/exported/", "00_sr_deco", "_slime", "_preview.", "_inspect.")):
        return {"kind": "modeling", "label": "建模图", "autoDecompose": True}

    if terrain_hits > 0 and terrain_hits >= model_hits and terrain_hits >= ui_hits:
        return {"kind": "terrain_map", "label": "地形图", "autoDecompose": True}
    if model_hits > 0 and model_hits >= ui_hits:
        return {"kind": "modeling", "label": "建模图", "autoDecompose": True}
    if concept_hits > 0 and concept_hits >= ui_hits:
        return {"kind": "concept_art", "label": "效果图", "autoDecompose": True}
    if ui_hits > 0:
        return {"kind": "ui_hud", "label": "UI / 贴图", "autoDecompose": False}

    if hay.startswith("docs/design/"):
        return {"kind": "concept_art", "label": "效果图", "autoDecompose": True}
    if hay.startswith("docs/proof/"):
        return {"kind": "terrain_map", "label": "地形图", "autoDecompose": True}

    return {"kind": "other", "label": "其他", "autoDecompose": False}


def extract_palette_summary(image_path: Path, count: int = 6) -> dict[str, Any]:
    """Extract dominant RGB hex palette & brightness/saturation metrics from a reference/live image."""
    with Image.open(image_path) as im:
        rgb = im.convert("RGB")
        small = rgb.resize((160, 90))
        arr = np.asarray(small, dtype=np.float32) / 255.0
        mean_luma = float(np.mean(0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.7220 * arr[:, :, 2]))
        cmax = np.max(arr, axis=2)
        cmin = np.min(arr, axis=2)
        sat = np.where(cmax > 1e-4, (cmax - cmin) / np.maximum(cmax, 1e-4), 0.0)
        mean_sat = float(np.mean(sat))

        quant = small.quantize(colors=max(count, 8), method=Image.Quantize.MEDIANCUT)
        pal = quant.getpalette() or []
        counts = sorted(quant.getcolors() or [], key=lambda x: x[0], reverse=True)
        total_px = sum(c for c, _ in counts) or 1
        swatches: list[dict[str, Any]] = []
        for cnt, idx in counts[:count]:
            r, g, b = pal[idx * 3 : idx * 3 + 3]
            swatches.append(
                {
                    "hex": f"#{r:02X}{g:02X}{b:02X}",
                    "rgb": [int(r), int(g), int(b)],
                    "ratio": round(cnt / total_px, 3),
                }
            )

        sky_rgb = np.mean(arr[: int(arr.shape[0] * 0.28), :, :], axis=(0, 1)) * 255.0
        gnd_rgb = np.mean(arr[int(arr.shape[0] * 0.65) :, :, :], axis=(0, 1)) * 255.0
        return {
            "width": rgb.width,
            "height": rgb.height,
            "meanLuminance": round(mean_luma, 3),
            "meanSaturation": round(mean_sat, 3),
            "skyAvgHex": f"#{int(sky_rgb[0]):02X}{int(sky_rgb[1]):02X}{int(sky_rgb[2]):02X}",
            "groundAvgHex": f"#{int(gnd_rgb[0]):02X}{int(gnd_rgb[1]):02X}{int(gnd_rgb[2]):02X}",
            "dominantColors": swatches,
        }


# ---------------------------------------------------------------------------
# Pixel-Hugging Contour Silhouette Engine (OpenCV + Pure-NumPy Fallback)
# ---------------------------------------------------------------------------

def _load_bgr_work(image_path: Path, max_side: int = 440) -> np.ndarray:
    """Load any image (supports Unicode Windows paths) as a fast working BGR numpy array."""
    with Image.open(image_path) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        scale = min(1.0, max_side / max(1, max(w, h)))
        nw = max(48, int(round(w * scale)))
        nh = max(48, int(round(h * scale)))
        if scale < 1.0:
            rgb = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
        arr = np.asarray(rgb, dtype=np.uint8)
        return arr[:, :, ::-1].copy()  # RGB -> BGR


def _chaikin_smooth_closed(pts: np.ndarray, iterations: int = 1) -> np.ndarray:
    """Apply subtle Chaikin corner-cutting to a closed Nx2 polygon for silky contour edges."""
    cur = pts.astype(np.float32)
    for _ in range(iterations):
        if len(cur) < 4 or len(cur) > 70:
            break
        nxt = np.roll(cur, -1, axis=0)
        q = 0.75 * cur + 0.25 * nxt
        r = 0.25 * cur + 0.75 * nxt
        out = np.empty((len(cur) * 2, 2), dtype=np.float32)
        out[0::2] = q
        out[1::2] = r
        cur = out
    return cur


def _mask_to_polygons(
    mask: np.ndarray,
    *,
    min_area_ratio: float = 0.0018,
    max_polys: int = 3,
    smooth: bool = True,
) -> tuple[list[list[list[float]]], list[float], list[float], float]:
    """Convert a binary uint8 mask (0/255) into tight normalized contour polygons [[u,v],...]."""
    h, w = mask.shape[:2]
    total = float(max(1, w * h))
    bin_mask = ((mask > 0).astype(np.uint8)) * 255

    if cv2:
        contours, _ = cv2.findContours(bin_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        scored: list[tuple[float, np.ndarray]] = []
        for cnt in contours:
            area = float(cv2.contourArea(cnt))
            if area / total < min_area_ratio or len(cnt) < 4:
                continue
            scored.append((area, cnt))
        scored.sort(key=lambda x: x[0], reverse=True)

        polys: list[list[list[float]]] = []
        all_u: list[float] = []
        all_v: list[float] = []
        total_area = 0.0
        best_centroid = [0.5, 0.5]

        for idx, (area, cnt) in enumerate(scored[:max_polys]):
            peri = float(cv2.arcLength(cnt, True))
            # Tight Douglas-Peucker preserves sharp architectural/geometric corners AND smooth curves without Chaikin corner-chopping
            eps = max(0.75, 0.0014 * peri)
            approx = cv2.approxPolyDP(cnt, eps, True).reshape(-1, 2)
            if len(approx) < 3:
                continue
            if len(approx) > 160:
                eps2 = max(1.2, 0.0024 * peri)
                approx = cv2.approxPolyDP(cnt, eps2, True).reshape(-1, 2)
            if len(approx) > 180:
                step = max(1, len(approx) // 160)
                approx = approx[::step]

            norm_poly: list[list[float]] = []
            for px, py in approx:
                u = round(float(np.clip(px / max(1, w - 1), 0.0, 1.0)), 4)
                v = round(float(np.clip(py / max(1, h - 1), 0.0, 1.0)), 4)
                norm_poly.append([u, v])
                all_u.append(u)
                all_v.append(v)
            if len(norm_poly) >= 3:
                polys.append(norm_poly)
                total_area += area
                if idx == 0:
                    m = cv2.moments(cnt)
                    if m["m00"] > 1e-4:
                        best_centroid = [
                            round(float(np.clip((m["m10"] / m["m00"]) / max(1, w - 1), 0.0, 1.0)), 4),
                            round(float(np.clip((m["m01"] / m["m00"]) / max(1, h - 1), 0.0, 1.0)), 4),
                        ]

        if polys and all_u:
            tight_box = [min(all_u), min(all_v), max(all_u), max(all_v)]
            return polys, tight_box, best_centroid, total_area / total

    # Pure-NumPy fallback (boundary convex-ish polar contour around mask pixels)
    ys, xs = np.where(bin_mask > 0)
    if len(xs) < 12:
        return [], [0.0, 0.0, 0.0, 0.0], [0.5, 0.5], 0.0
    cx = float(xs.mean())
    cy = float(ys.mean())
    angles = np.arctan2(ys - cy, xs - cx)
    bins = 36
    poly: list[list[float]] = []
    for bi in range(bins):
        a0 = -np.pi + (2 * np.pi * bi) / bins
        a1 = -np.pi + (2 * np.pi * (bi + 1)) / bins
        sel = (angles >= a0) & (angles < a1)
        if np.any(sel):
            r2 = (xs[sel] - cx) ** 2 + (ys[sel] - cy) ** 2
            k = int(np.argmax(r2))
            u = round(float(xs[sel][k] / max(1, w - 1)), 4)
            v = round(float(ys[sel][k] / max(1, h - 1)), 4)
            poly.append([u, v])
    if len(poly) < 3:
        return [], [0.0, 0.0, 0.0, 0.0], [0.5, 0.5], 0.0
    u1, v1 = round(float(xs.min() / max(1, w - 1)), 4), round(float(ys.min() / max(1, h - 1)), 4)
    u2, v2 = round(float(xs.max() / max(1, w - 1)), 4), round(float(ys.max() / max(1, h - 1)), 4)
    return [poly], [u1, v1, u2, v2], [round(cx / max(1, w - 1), 4), round(cy / max(1, h - 1), 4)], len(xs) / total


def _clean_binary_mask(mask: np.ndarray, *, kernel_close: int = 5, kernel_open: int = 3) -> np.ndarray:
    """Smooth jagged mask edges and remove speckle noise."""
    if not cv2:
        return mask
    out = ((mask > 0).astype(np.uint8)) * 255
    if kernel_close >= 3:
        kc = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kernel_close, kernel_close))
        out = cv2.morphologyEx(out, cv2.MORPH_CLOSE, kc)
    if kernel_open >= 3:
        ko = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kernel_open, kernel_open))
        out = cv2.morphologyEx(out, cv2.MORPH_OPEN, ko)
    return out


def _keep_primary_components(mask: np.ndarray, *, anchor_xy: tuple[int, int] | None = None, min_ratio: float = 0.14) -> np.ndarray:
    """Keep the main foreground connected component(s), preferring the one touching anchor_xy."""
    if not cv2:
        return mask
    bin_m = (mask > 0).astype(np.uint8)
    n_labels, labels, stats, _ = cv2.connectedComponentsWithStats(bin_m, connectivity=8)
    if n_labels <= 1:
        return bin_m * 255

    areas = [(int(stats[i, cv2.CC_STAT_AREA]), i) for i in range(1, n_labels)]
    areas.sort(reverse=True)
    max_area = areas[0][0]
    keep = set()

    if anchor_xy is not None:
        ax, ay = anchor_xy
        h, w = bin_m.shape[:2]
        ax = max(0, min(w - 1, ax))
        ay = max(0, min(h - 1, ay))
        lbl = int(labels[ay, ax])
        if lbl > 0 and stats[lbl, cv2.CC_STAT_AREA] >= max(16, int(max_area * 0.08)):
            keep.add(lbl)

    if not keep:
        keep.add(areas[0][1])

    for area, lbl in areas[:3]:
        if area >= max_area * min_ratio:
            keep.add(lbl)

    out = np.zeros_like(bin_m)
    for lbl in keep:
        out[labels == lbl] = 255
    return out


def _box_fallback_polygon(box: list[float]) -> list[list[list[float]]]:
    u1, v1, u2, v2 = [round(float(x), 4) for x in box]
    return [[[u1, v1], [u2, v1], [u2, v2], [u1, v2]]]


def fit_region_contour(
    bgr: np.ndarray,
    box: list[float],
    *,
    category: str = "",
    seed_points: list[list[float]] | None = None,
    prior_mask: np.ndarray | None = None,
) -> tuple[list[list[list[float]]], list[float], list[float]]:
    """Extract a pixel-hugging contour silhouette for a given region box or 3D prior mask."""
    h, w = bgr.shape[:2]
    cat = (category or "").lower()

    # Path A: Live Studio 3D multi-part Z-buffered prior mask -> edge-snapped GrabCut
    if prior_mask is not None and cv2:
        pm = ((prior_mask > 0).astype(np.uint8)) * 255
        prior_area = int(np.count_nonzero(pm))
        if prior_area >= 24:
            ys, xs = np.where(pm > 0)
            pad = max(10, int(0.12 * max(int(xs.max() - xs.min()), int(ys.max() - ys.min()))))
            rx1 = max(0, int(xs.min()) - pad)
            ry1 = max(0, int(ys.min()) - pad)
            rx2 = min(w, int(xs.max()) + pad + 1)
            ry2 = min(h, int(ys.max()) + pad + 1)
            roi = bgr[ry1:ry2, rx1:rx2]
            roi_pm = pm[ry1:ry2, rx1:rx2]
            refined_full = pm
            try:
                if roi.shape[0] >= 12 and roi.shape[1] >= 12:
                    gc_mask = np.full(roi_pm.shape, cv2.GC_BGD, dtype=np.uint8)
                    k_dil = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
                    k_ero = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
                    dil = cv2.dilate(roi_pm, k_dil)
                    ero = cv2.erode(roi_pm, k_ero)
                    gc_mask[dil > 0] = cv2.GC_PR_BGD
                    gc_mask[roi_pm > 0] = cv2.GC_PR_FGD
                    if int(np.count_nonzero(ero)) >= 12:
                        gc_mask[ero > 0] = cv2.GC_FGD
                    if np.any((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD)) and np.any(
                        (gc_mask == cv2.GC_BGD) | (gc_mask == cv2.GC_PR_BGD)
                    ):
                        bgd = np.zeros((1, 65), np.float64)
                        fgd = np.zeros((1, 65), np.float64)
                        cv2.grabCut(roi, gc_mask, None, bgd, fgd, 3, cv2.GC_INIT_WITH_MASK)
                        fg = np.where((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
                        fg = _clean_binary_mask(fg, kernel_close=5, kernel_open=3)
                        fg_area = int(np.count_nonzero(fg))
                        if 0.22 * prior_area <= fg_area <= 1.38 * prior_area:
                            refined_full = np.zeros((h, w), dtype=np.uint8)
                            refined_full[ry1:ry2, rx1:rx2] = _keep_primary_components(fg, min_ratio=0.12)
            except Exception:
                refined_full = pm

            polys, tight_box, centroid, _ = _mask_to_polygons(refined_full, min_area_ratio=0.0008, max_polys=3)
            if polys:
                return polys, tight_box, centroid

    # Path B: Box-seeded contour extraction (concept art / modeling / terrain map)
    u1, v1, u2, v2 = [float(np.clip(x, 0.0, 1.0)) for x in box]
    if u2 <= u1 or v2 <= v1:
        return [], box, [0.5, 0.5]

    x1 = int(round(u1 * (w - 1)))
    y1 = int(round(v1 * (h - 1)))
    x2 = int(round(u2 * (w - 1)))
    y2 = int(round(v2 * (h - 1)))
    bw = max(4, x2 - x1)
    bh = max(4, y2 - y1)

    if not cv2 or bw < 8 or bh < 8:
        return _box_fallback_polygon(box), box, [round((u1 + u2) * 0.5, 4), round((v1 + v2) * 0.5, 4)]

    # Special skyline contour hugging for sky / atmosphere bands
    if cat in ("atmosphere", "sky") and v1 < 0.15:
        lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
        top_strip = lab[max(0, y1) : max(y1 + 4, int(y1 + bh * 0.35)), x1 : x2 + 1]
        if top_strip.size > 0:
            med = np.median(top_strip.reshape(-1, 3), axis=0)
            dist = np.linalg.norm(lab - med[None, None, :], axis=2)
            roi_dist = dist[y1 : min(h, int(y2 + bh * 0.35)), x1 : x2 + 1]
            thresh = max(18.0, float(np.percentile(dist[max(0, y1) : max(y1 + 4, int(y1 + bh * 0.35)), x1 : x2 + 1], 88)) * 1.35)
            sky_roi = (roi_dist <= min(42.0, thresh)).astype(np.uint8) * 255
            sky_roi = _clean_binary_mask(sky_roi, kernel_close=7, kernel_open=3)
            full_sky = np.zeros((h, w), dtype=np.uint8)
            full_sky[y1 : y1 + sky_roi.shape[0], x1 : x1 + sky_roi.shape[1]] = sky_roi
            full_sky = _keep_primary_components(full_sky, anchor_xy=((x1 + x2) // 2, min(h - 1, y1 + 3)), min_ratio=0.18)
            polys, tight_box, centroid, area_r = _mask_to_polygons(full_sky, min_area_ratio=0.004, max_polys=2)
            if polys and area_r >= 0.01:
                return polys, tight_box, centroid

    # General foreground/object GrabCut with anti-rectangle border peeling
    pad_x = max(8, int(bw * 0.16))
    pad_y = max(8, int(bh * 0.16))
    rx1 = max(0, x1 - pad_x)
    ry1 = max(0, y1 - pad_y)
    rx2 = min(w, x2 + pad_x)
    ry2 = min(h, y2 + pad_y)
    roi = bgr[ry1:ry2, rx1:rx2]
    rh, rw = roi.shape[:2]
    bx1, by1 = x1 - rx1, y1 - ry1
    bx2, by2 = min(rw, x2 - rx1), min(rh, y2 - ry1)

    fg_mask: np.ndarray | None = None
    try:
        gc_mask = np.full((rh, rw), cv2.GC_PR_BGD, dtype=np.uint8)
        # Outer 2px border is sure background unless box touches image edge
        if rx1 > 0:
            gc_mask[:, :2] = cv2.GC_BGD
        if rx2 < w:
            gc_mask[:, -2:] = cv2.GC_BGD
        if ry1 > 0:
            gc_mask[:2, :] = cv2.GC_BGD
        if ry2 < h:
            gc_mask[-2:, :] = cv2.GC_BGD

        gc_mask[by1:by2, bx1:bx2] = cv2.GC_PR_FGD

        # Seed sure foreground using VLM seed points or an inscribed inner ellipse
        if seed_points:
            for sp in seed_points:
                sx = int(round(float(sp[0]) * (w - 1))) - rx1
                sy = int(round(float(sp[1]) * (h - 1))) - ry1
                if 0 <= sx < rw and 0 <= sy < rh:
                    cv2.circle(gc_mask, (sx, sy), max(3, int(min(bw, bh) * 0.12)), int(cv2.GC_FGD), -1)
        else:
            cx_r = (bx1 + bx2) // 2
            cy_r = (by1 + by2) // 2
            ax_x = max(2, int((bx2 - bx1) * 0.24))
            ax_y = max(2, int((by2 - by1) * 0.24))
            cv2.ellipse(gc_mask, (cx_r, cy_r), (ax_x, ax_y), 0, 0, 360, int(cv2.GC_FGD), -1)

        if np.any(gc_mask == cv2.GC_BGD) or np.any(gc_mask == cv2.GC_PR_BGD):
            bgd = np.zeros((1, 65), np.float64)
            fgd = np.zeros((1, 65), np.float64)
            cv2.grabCut(roi, gc_mask, None, bgd, fgd, 4, cv2.GC_INIT_WITH_MASK)
            cand = np.where((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
            cand = _clean_binary_mask(cand, kernel_close=5, kernel_open=3)
            box_area = max(1, (bx2 - bx1) * (by2 - by1))
            fill_ratio = float(np.count_nonzero(cand[by1:by2, bx1:bx2])) / box_area

            # Anti-box guard: if GrabCut stayed boxy (>88% of box filled), peel border-like colors in Lab space
            if fill_ratio > 0.88 and cat not in ("ui", "ui_hud"):
                lab_roi = cv2.cvtColor(roi, cv2.COLOR_BGR2LAB).astype(np.float32)
                ring = np.concatenate(
                    [lab_roi[0, :, :], lab_roi[-1, :, :], lab_roi[:, 0, :], lab_roi[:, -1, :]],
                    axis=0,
                )
                bg_med = np.median(ring, axis=0)
                center_patch = lab_roi[
                    max(0, (by1 + by2) // 2 - max(2, bh // 8)) : min(rh, (by1 + by2) // 2 + max(2, bh // 8)),
                    max(0, (bx1 + bx2) // 2 - max(2, bw // 8)) : min(rw, (bx1 + bx2) // 2 + max(2, bw // 8)),
                ]
                fg_med = np.median(center_patch.reshape(-1, 3), axis=0) if center_patch.size > 0 else bg_med
                if float(np.linalg.norm(fg_med - bg_med)) > 11.0:
                    d_fg = np.linalg.norm(lab_roi - fg_med[None, None, :], axis=2)
                    d_bg = np.linalg.norm(lab_roi - bg_med[None, None, :], axis=2)
                    peeled = ((d_fg < d_bg * 1.08) & (cand > 0)).astype(np.uint8) * 255
                    peeled = _clean_binary_mask(peeled, kernel_close=5, kernel_open=3)
                    if int(np.count_nonzero(peeled)) >= int(box_area * 0.14):
                        cand = peeled

            if int(np.count_nonzero(cand)) >= max(24, int(box_area * 0.08)):
                fg_mask = _keep_primary_components(cand, anchor_xy=((bx1 + bx2) // 2, (by1 + by2) // 2), min_ratio=0.14)
    except Exception:
        fg_mask = None

    if fg_mask is not None:
        full_mask = np.zeros((h, w), dtype=np.uint8)
        full_mask[ry1:ry2, rx1:rx2] = fg_mask
        polys, tight_box, centroid, area_r = _mask_to_polygons(full_mask, min_area_ratio=0.0012, max_polys=2)
        if polys and area_r >= 0.0015:
            return polys, tight_box, centroid

    return _box_fallback_polygon(box), box, [round((u1 + u2) * 0.5, 4), round((v1 + v2) * 0.5, 4)]


def _build_zbuffer_masks_from_studio_objects(
    objects: list[dict[str, Any]],
    w: int,
    h: int,
) -> dict[str, np.ndarray]:
    """Rasterize Studio 3D projected multi-part hulls far-to-near to produce occlusion-accurate object masks."""
    if not cv2 or not objects:
        return {}
    label_canvas = np.zeros((h, w), dtype=np.int32)
    indexed: list[tuple[int, dict[str, Any]]] = []
    # Sort FAR to NEAR so closer models cleanly occlude distant models
    sorted_objs = sorted(objects, key=lambda o: float(o.get("depth") or 9999.0), reverse=True)
    for idx, obj in enumerate(sorted_objs, start=1):
        full = str(obj.get("fullName") or obj.get("name") or f"obj_{idx}")
        hulls = obj.get("partHulls")
        painted = False
        if isinstance(hulls, list) and hulls:
            for hull in hulls:
                if isinstance(hull, list) and len(hull) >= 3:
                    pts = np.array(
                        [[int(round(float(p[0]) * (w - 1))), int(round(float(p[1]) * (h - 1)))] for p in hull],
                        dtype=np.int32,
                    )
                    cv2.fillConvexPoly(label_canvas, pts, idx)
                    painted = True
        if not painted:
            box = obj.get("box")
            if isinstance(box, list) and len(box) == 4:
                x1, y1 = int(round(float(box[0]) * (w - 1))), int(round(float(box[1]) * (h - 1)))
                x2, y2 = int(round(float(box[2]) * (w - 1))), int(round(float(box[3]) * (h - 1)))
                if x2 > x1 and y2 > y1:
                    cv2.rectangle(label_canvas, (x1, y1), (x2, y2), idx, -1)
        indexed.append((idx, obj))

    out: dict[str, np.ndarray] = {}
    for idx, obj in indexed:
        key = str(obj.get("fullName") or obj.get("name") or "")
        if not key:
            continue
        m = (label_canvas == idx).astype(np.uint8) * 255
        if int(np.count_nonzero(m)) >= 20:
            out[key] = m
    return out


def _build_raygrid_masks_from_studio_payload(
    ray_grid: dict[str, Any] | None,
    w: int,
    h: int,
) -> tuple[dict[str, np.ndarray], list[dict[str, Any]]]:
    """Decode Studio's compact RLE adaptive raycast ID buffer into occlusion-exact per-instance masks."""
    if not cv2 or not isinstance(ray_grid, dict):
        return {}, []
    gw = int(ray_grid.get("w") or 0)
    gh = int(ray_grid.get("h") or 0)
    runs = ray_grid.get("runs")
    palette = ray_grid.get("palette")
    if gw <= 4 or gh <= 4 or not isinstance(runs, list) or not isinstance(palette, list):
        return {}, []

    total = gw * gh
    flat = np.zeros(total, dtype=np.int32)
    pos = 0
    for item in runs:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        val = int(item[0])
        cnt = int(item[1])
        if cnt <= 0:
            continue
        end = min(total, pos + cnt)
        if val > 0:
            flat[pos:end] = val
        pos = end
        if pos >= total:
            break

    grid = flat.reshape(gh, gw)
    up = cv2.resize(grid.astype(np.int32), (w, h), interpolation=cv2.INTER_NEAREST)

    full_counts: dict[str, int] = {}
    for entry in palette:
        if isinstance(entry, dict):
            full_name = str(entry.get("fullName") or entry.get("name") or "")
            if full_name:
                full_counts[full_name] = full_counts.get(full_name, 0) + 1

    masks: dict[str, np.ndarray] = {}
    discovered: list[dict[str, Any]] = []
    for entry in palette:
        if not isinstance(entry, dict):
            continue
        oid = int(entry.get("id") or 0)
        full = str(entry.get("fullName") or entry.get("name") or "")
        if oid <= 0 or not full:
            continue
        m = (up == oid).astype(np.uint8) * 255
        px_cnt = int(np.count_nonzero(m))
        if px_cnt < max(20, int(w * h * 0.0005)):
            continue
        m = _clean_binary_mask(m, kernel_close=5, kernel_open=3)
        if int(np.count_nonzero(m)) < 16:
            continue
        cid = str(entry.get("candidateId") or f"{oid:02d}")
        masks[f"id:{oid}"] = m
        masks[f"cid:{cid}"] = m
        if full_counts.get(full, 0) == 1:
            masks[full] = m
        ys, xs = np.where(m > 0)
        box = [
            round(float(xs.min()) / max(1, w - 1), 4),
            round(float(ys.min()) / max(1, h - 1), 4),
            round(float(xs.max()) / max(1, w - 1), 4),
            round(float(ys.max()) / max(1, h - 1), 4),
        ]
        discovered.append({**entry, "rayId": oid, "candidateId": cid, "box": box, "pixelArea": px_cnt})
    return masks, discovered


def refine_regions_with_contours(
    image_path: Path,
    regions: list[dict[str, Any]],
    *,
    studio_objects: list[dict[str, Any]] | None = None,
    ray_grid: dict[str, Any] | None = None,
    use_sam: bool = True,
) -> list[dict[str, Any]]:
    """Attach pixel-hugging silhouette polygons to every region (Studio RayGrid + MobileSAM ONNX + GrabCut fallback)."""
    if not regions or not image_path.is_file():
        return regions

    from .sam_engine import is_sam_ready, refine_prior_mask_with_sam, segment_with_sam_prompts

    sam_ok = bool(use_sam and is_sam_ready())
    bgr = _load_bgr_work(image_path, max_side=440)
    h, w = bgr.shape[:2]
    ray_masks, _ = _build_raygrid_masks_from_studio_payload(ray_grid, w, h)
    z_masks = _build_zbuffer_masks_from_studio_objects(studio_objects or [], w, h)

    enriched: list[dict[str, Any]] = []
    for reg in regions:
        item = dict(reg)
        if isinstance(item.get("polygons"), list) and item["polygons"] and item.get("contourFitted"):
            enriched.append(item)
            continue

        box = item.get("box")
        if not isinstance(box, list) or len(box) != 4:
            enriched.append(item)
            continue

        full_name = str(item.get("fullName") or "")
        ray_id = item.get("rayId")
        cand_id = item.get("candidateId")
        ray_prior = None
        if ray_id is not None:
            ray_prior = ray_masks.get(f"id:{ray_id}")
        if ray_prior is None and cand_id is not None:
            ray_prior = ray_masks.get(f"cid:{cand_id}")
        if ray_prior is None:
            ray_prior = ray_masks.get(full_name)
        hull_prior = z_masks.get(full_name)
        prior = ray_prior if ray_prior is not None else hull_prior

        # Priority 1: Physics-verified SAM edge snap on Studio 3D raycast/hull prior
        if prior is not None and sam_ok:
            sam_res = refine_prior_mask_with_sam(
                image_path,
                prior,
                min_prior_iou=0.42 if ray_prior is not None else 0.35,
            )
            if sam_res and sam_res.get("polygons"):
                item["polygons"] = sam_res["polygons"]
                item["box"] = sam_res["box"]
                item["centroid"] = sam_res["centroid"]
                item["contourFitted"] = True
                item["source"] = "studio_ray_sam" if ray_prior is not None else "studio_hull_sam"
                enriched.append(item)
                continue

        # Priority 2: SAM box+seed refinement for VLM / concept art / modeling regions
        if prior is None and sam_ok:
            pts: list[dict[str, Any]] = []
            if isinstance(item.get("seedPoints"), list):
                for sp in item["seedPoints"][:4]:
                    if isinstance(sp, (list, tuple)) and len(sp) == 2:
                        pts.append({"u": float(sp[0]), "v": float(sp[1]), "label": 1})
            sam_res = segment_with_sam_prompts(image_path, points=pts or None, box=box)
            if sam_res and sam_res.get("polygons"):
                item["polygons"] = sam_res["polygons"]
                item["box"] = sam_res["box"]
                item["centroid"] = sam_res["centroid"]
                item["contourFitted"] = True
                if item.get("source") == "vlm_semantic":
                    item["source"] = "vlm_sam"
                enriched.append(item)
                continue

        # Priority 3: Enhanced OpenCV prior-mask / GrabCut fallback
        polys, tight_box, centroid = fit_region_contour(
            bgr,
            box,
            category=str(item.get("category") or ""),
            seed_points=item.get("seedPoints") if isinstance(item.get("seedPoints"), list) else None,
            prior_mask=prior,
        )
        if polys:
            item["polygons"] = polys
            item["box"] = [round(float(x), 4) for x in tight_box]
            item["centroid"] = centroid
            item["contourFitted"] = True
            if ray_prior is not None:
                item["source"] = "studio_raycast"
        enriched.append(item)
    return enriched


def build_hybrid_studio_regions(
    image_path: Path,
    *,
    meta: dict[str, Any],
    base_regions: list[dict[str, Any]] | None = None,
    include_sam_fill: bool = True,
) -> list[dict[str, Any]]:
    """Scheme D hybrid pipeline for live Roblox Studio captures:
    1) Adaptive 3D Raycast ID Buffer -> 100% occlusion-accurate named physical models
    2) MobileSAM ONNX physics-checked edge snapping for razor-sharp silhouettes
    3) Optional SAM fill for uncovered foreground / sky / terrain visual zones
    """
    from .sam_engine import auto_segment_image_with_sam, is_sam_ready

    if not image_path.is_file():
        return list(base_regions or [])

    bgr = _load_bgr_work(image_path, max_side=440)
    h, w = bgr.shape[:2]
    ray_grid = meta.get("rayGrid") if isinstance(meta.get("rayGrid"), dict) else None
    studio_objs = meta.get("objects") if isinstance(meta.get("objects"), list) else []
    ray_masks, ray_discovered = _build_raygrid_masks_from_studio_payload(ray_grid, w, h)

    merged_inputs: list[dict[str, Any]] = []
    seen_ray_keys: set[str] = set()
    seen_full: set[str] = set()

    # First: instances physically hit by adaptive viewport rays (sorted by visible screen area desc)
    ray_discovered.sort(key=lambda x: int(x.get("pixelArea") or 0), reverse=True)
    for idx, rd in enumerate(ray_discovered[:26], start=1):
        full = str(rd.get("fullName") or "")
        oid = int(rd.get("rayId") or rd.get("id") or 0)
        cid = str(rd.get("candidateId") or (f"{oid:02d}" if oid > 0 else f"{idx:02d}"))
        dedupe_key = f"id:{oid}" if oid > 0 else full
        if not full or dedupe_key in seen_ray_keys:
            continue
        # Skip massive generic Terrain from swallowing every model click (still pickable by direct raycast)
        if str(rd.get("className") or "") == "Terrain" and int(rd.get("pixelArea") or 0) > int(w * h * 0.45):
            continue
        seen_ray_keys.add(dedupe_key)
        seen_full.add(full)
        merged_inputs.append(
            {
                "id": f"ray_{idx}",
                "rayId": oid or None,
                "candidateId": cid,
                "label": str(rd.get("name") or f"Object {idx}"),
                "category": str(rd.get("className") or "Model"),
                "fullName": full,
                "box": rd["box"],
                "worldPos": rd.get("worldPos"),
                "worldSize": rd.get("worldSize"),
                "childCount": rd.get("childCount", 0),
                "hitPart": rd.get("hitPart"),
                "nearestModel": rd.get("nearestModel"),
                "outerModel": rd.get("outerModel"),
                "source": "studio_raycast",
            }
        )

    # Second: add remaining projected Studio regions not already covered by rayGrid
    for r in base_regions or []:
        full = str(r.get("fullName") or "")
        if full and full in seen_full:
            continue
        if full:
            seen_full.add(full)
        merged_inputs.append(dict(r))

    refined = refine_regions_with_contours(
        image_path,
        merged_inputs[:28],
        studio_objects=studio_objs,
        ray_grid=ray_grid,
        use_sam=True,
    )

    # Third: if few physical objects were hit (e.g. terrain/sky/distant vista) and SAM is ready, add non-overlapping SAM regions
    if include_sam_fill and is_sam_ready() and len(refined) < 10:
        sam_extra = auto_segment_image_with_sam(image_path, content_kind="terrain_map", max_regions=12)
        for sr in sam_extra:
            sb = sr.get("box")
            if not isinstance(sb, list) or len(sb) != 4:
                continue
            scx, scy = (sb[0] + sb[2]) * 0.5, (sb[1] + sb[3]) * 0.5
            # Keep SAM region if its center isn't already inside a named Studio model box of similar size
            overlap = False
            for er in refined:
                eb = er.get("box")
                if not isinstance(eb, list) or len(eb) != 4:
                    continue
                ix1, iy1 = max(sb[0], eb[0]), max(sb[1], eb[1])
                ix2, iy2 = min(sb[2], eb[2]), min(sb[3], eb[3])
                if ix2 > ix1 and iy2 > iy1:
                    inter = (ix2 - ix1) * (iy2 - iy1)
                    a_s = max(1e-6, (sb[2] - sb[0]) * (sb[3] - sb[1]))
                    a_e = max(1e-6, (eb[2] - eb[0]) * (eb[3] - eb[1]))
                    if (inter / max(1e-6, a_s + a_e - inter)) > 0.45:
                        overlap = True
                        break
                if eb[0] <= scx <= eb[2] and eb[1] <= scy <= eb[3] and (eb[2] - eb[0]) * (eb[3] - eb[1]) < 0.25:
                    overlap = True
                    break
            if not overlap:
                refined.append(sr)
            if len(refined) >= 20:
                break

    return refined


def segment_object_at_point(
    image_path: Path,
    u: float,
    v: float,
    *,
    box: list[float] | None = None,
    prompt_points: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Photoshop/SAM-style instant click-to-hug segmentation with MobileSAM ONNX primary + OpenCV fallback."""
    if not image_path.is_file():
        return {"polygons": [], "box": [u, v, u, v], "centroid": [u, v]}

    try:
        from .sam_engine import is_sam_ready, segment_with_sam_prompts

        if is_sam_ready():
            pts = prompt_points if prompt_points else (None if box else [{"u": u, "v": v, "label": 1}])
            sam_res = segment_with_sam_prompts(image_path, points=pts, box=box)
            if sam_res and sam_res.get("polygons"):
                return {
                    "polygons": sam_res["polygons"],
                    "box": sam_res["box"],
                    "centroid": sam_res["centroid"],
                    "iou": sam_res.get("iou"),
                    "engine": sam_res.get("engine"),
                    "provider": sam_res.get("provider"),
                    "providerLabel": sam_res.get("providerLabel"),
                    "decodeMs": sam_res.get("decodeMs"),
                }
    except Exception:
        pass

    bgr = _load_bgr_work(image_path, max_side=420)
    h, w = bgr.shape[:2]
    px = int(np.clip(round(u * (w - 1)), 0, w - 1))
    py = int(np.clip(round(v * (h - 1)), 0, h - 1))

    if box and len(box) == 4:
        polys, tight_box, centroid = fit_region_contour(bgr, box, seed_points=[[u, v]])
        if polys:
            return {"polygons": polys, "box": tight_box, "centroid": centroid, "engine": "opencv_grabcut"}

    if not cv2:
        r = 0.06
        b = [max(0.0, u - r), max(0.0, v - r), min(1.0, u + r), min(1.0, v + r)]
        return {"polygons": _box_fallback_polygon(b), "box": b, "centroid": [round(u, 4), round(v, 4)]}

    # Smooth edges while preserving crisp object boundaries
    smooth = cv2.bilateralFilter(bgr, d=7, sigmaColor=42, sigmaSpace=42)
    lab = cv2.cvtColor(smooth, cv2.COLOR_BGR2LAB).astype(np.float32)

    # Local seed color from 5x5 patch around click
    patch = lab[max(0, py - 2) : min(h, py + 3), max(0, px - 2) : min(w, px + 3)]
    seed_col = np.median(patch.reshape(-1, 3), axis=0)
    dist = np.linalg.norm(lab - seed_col[None, None, :], axis=2)

    # Edge barrier stops flood from leaking across strong object borders
    gray = cv2.cvtColor(smooth, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 55, 140)
    # Adaptive similarity mask connected to (px, py)
    tol = 22.0
    cand = ((dist <= tol) & (edges == 0)).astype(np.uint8) * 255
    cand[py, px] = 255
    n_lbl, labels, stats, _ = cv2.connectedComponentsWithStats((cand > 0).astype(np.uint8), connectivity=4)
    lbl = int(labels[py, px])
    comp = (labels == lbl).astype(np.uint8) * 255 if lbl > 0 else np.zeros((h, w), dtype=np.uint8)
    comp = _clean_binary_mask(comp, kernel_close=5, kernel_open=3)
    area_r = float(np.count_nonzero(comp)) / max(1, w * h)

    # If color flood was too tiny or too giant, refine locally with GrabCut box around click
    if area_r < 0.002 or area_r > 0.45:
        rad = 0.14
        box = [max(0.0, u - rad), max(0.0, v - rad), min(1.0, u + rad), min(1.0, v + rad)]
        polys, tight_box, centroid = fit_region_contour(bgr, box, seed_points=[[u, v]])
        return {"polygons": polys, "box": tight_box, "centroid": centroid}

    polys, tight_box, centroid, _ = _mask_to_polygons(comp, min_area_ratio=0.001, max_polys=1)
    if not polys:
        rad = 0.1
        box = [max(0.0, u - rad), max(0.0, v - rad), min(1.0, u + rad), min(1.0, v + rad)]
        return {"polygons": _box_fallback_polygon(box), "box": box, "centroid": [round(u, 4), round(v, 4)]}
    return {"polygons": polys, "box": tight_box, "centroid": centroid}


def _name_organic_region(
    bgr: np.ndarray,
    edges: np.ndarray,
    mask: np.ndarray,
    centroid: list[float],
    box: list[float],
    idx: int,
) -> tuple[str, str]:
    """Assign a human-friendly Chinese game-art label and category from visual features."""
    sel = bgr[mask > 0]
    if len(sel) == 0:
        return f"场景区域 {idx}", "region"
    mean_bgr = sel.mean(axis=0)
    b, g, r = float(mean_bgr[0]), float(mean_bgr[1]), float(mean_bgr[2])
    luma = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
    edge_density = float(edges[mask > 0].mean()) / 255.0
    cu, cv = centroid[0], centroid[1]
    v1, v2 = box[1], box[3]

    if v1 < 0.08 and cv < 0.30 and (b >= r - 8 or luma > 0.62):
        return "天空与远景氛围", "atmosphere"
    if b > r + 18 and g > r + 6 and cv > 0.28:
        return "水域 / 梦幻青蓝植被", "water"
    if g > r + 10 and g > b + 6:
        if edge_density > 0.13 and cv < 0.72:
            return "树冠与林木群", "tree"
        return "草坡与地表植被", "terrain"
    if edge_density > 0.12 and 0.14 < cu < 0.86 and 0.16 < cv < 0.82:
        return "核心建筑 / 地标主体", "landmark"
    if cv > 0.68:
        return "前景地面 / 小路细节", "terrain"
    if cv < 0.42:
        return "远景山体 / 轮廓层", "terrain"
    if r > b + 20 and g > b + 12:
        return "暖色建筑 / 木石构件", "building"
    return f"中景视觉主体 {idx}", "region"


def fallback_local_regions(image_path: Path, content_kind: str = "terrain_map") -> list[dict[str, Any]]:
    """Fast pixel-hugging local object contour decomposition (MobileSAM ONNX primary -> OpenCV fallback)."""
    sam_regions: list[dict[str, Any]] = []
    try:
        from .sam_engine import auto_segment_image_with_sam, is_sam_ready

        if is_sam_ready():
            sam_regions = auto_segment_image_with_sam(image_path, content_kind=content_kind, max_regions=18)
            if len(sam_regions) >= 2:
                return sam_regions
    except Exception:
        pass

    bgr = _load_bgr_work(image_path, max_side=360)
    h, w = bgr.shape[:2]

    if not cv2:
        return []

    smooth = cv2.bilateralFilter(bgr, d=9, sigmaColor=52, sigmaSpace=52)
    lab = cv2.cvtColor(smooth, cv2.COLOR_BGR2LAB).astype(np.float32)
    gray = cv2.cvtColor(smooth, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 45, 130)

    # Mode 1: 3D Modeling render / Isolated prop / 4-view sheet -> exact foreground silhouette(s)
    if content_kind == "modeling":
        border = np.concatenate([lab[0, :, :], lab[-1, :, :], lab[:, 0, :], lab[:, -1, :]], axis=0)
        bg_med = np.median(border, axis=0)
        # Weight chroma (a, b) higher than lightness (L) so soft grey studio cast shadows peel off cleanly
        diff = lab - bg_med[None, None, :]
        dist = np.sqrt((0.55 * diff[:, :, 0]) ** 2 + (1.75 * diff[:, :, 1]) ** 2 + (1.75 * diff[:, :, 2]) ** 2)
        b_diff = border - bg_med[None, :]
        b_dist = np.sqrt((0.55 * b_diff[:, 0]) ** 2 + (1.75 * b_diff[:, 1]) ** 2 + (1.75 * b_diff[:, 2]) ** 2)
        bg_spread = max(13.5, float(np.percentile(b_dist, 94)) * 1.45)
        fg = (dist > min(32.0, bg_spread)).astype(np.uint8) * 255
        fg = _clean_binary_mask(fg, kernel_close=5, kernel_open=3)

        n_lbl, labels, stats, _ = cv2.connectedComponentsWithStats((fg > 0).astype(np.uint8), connectivity=8)
        blobs = [
            (int(stats[i, cv2.CC_STAT_AREA]), i)
            for i in range(1, n_lbl)
            if int(stats[i, cv2.CC_STAT_AREA]) >= int(w * h * 0.012)
        ]
        blobs.sort(reverse=True)

        # Case 1A: Multi-view / quad sheet (2~6 separated foreground silhouettes)
        if 2 <= len(blobs) <= 6:
            out: list[dict[str, Any]] = []
            for idx, (_, lbl_id) in enumerate(blobs):
                m = (labels == lbl_id).astype(np.uint8) * 255
                polys, tight_box, centroid, _ = _mask_to_polygons(m, min_area_ratio=0.004, max_polys=1)
                if not polys:
                    continue
                q_x = "左" if centroid[0] < 0.5 else "右"
                q_y = "上" if centroid[1] < 0.5 else "下"
                label = f"{q_x}{q_y}视角模型" if len(blobs) == 4 else f"独立模型 #{idx + 1}"
                out.append(
                    {
                        "id": f"seg_m_{idx + 1}",
                        "label": label,
                        "category": "model_part",
                        "box": tight_box,
                        "polygons": polys,
                        "centroid": centroid,
                        "contourFitted": True,
                        "source": "local_contour",
                    }
                )
            if out:
                return out

        # Case 1B: Single hero 3D model -> split foreground silhouette by material color + height (Lab + Y K-Means)
        if len(blobs) >= 1:
            hero_mask = (labels == blobs[0][1]).astype(np.uint8) * 255
            ys, xs = np.where(hero_mask > 0)
            if len(xs) >= 120:
                y_min, y_max = float(ys.min()), float(ys.max())
                y_norm = ((ys - y_min) / max(1.0, y_max - y_min)) * 75.0
                feats = np.column_stack([lab[ys, xs, :], y_norm]).astype(np.float32)
                k = 4 if len(xs) > 900 else 3
                criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 18, 0.8)
                _, km_labels, _ = cv2.kmeans(feats, k, None, criteria, 3, cv2.KMEANS_PP_CENTERS)
                km_flat = km_labels.ravel()

                part_regions: list[tuple[float, dict[str, Any]]] = []
                for ci in range(k):
                    pm = np.zeros((h, w), dtype=np.uint8)
                    sel = km_flat == ci
                    pm[ys[sel], xs[sel]] = 255
                    pm = _clean_binary_mask(pm, kernel_close=5, kernel_open=3)
                    polys, tight_box, centroid, area_r = _mask_to_polygons(pm, min_area_ratio=0.0025, max_polys=2)
                    if not polys:
                        continue
                    part_regions.append((centroid[1], {"polys": polys, "box": tight_box, "centroid": centroid}))

                part_regions.sort(key=lambda t: t[0])
                names = ["模型顶部 / 冠部结构", "模型中上主体", "模型中下主体", "模型底座 / 支撑部"]
                out = []
                for idx, (_, pr) in enumerate(part_regions):
                    out.append(
                        {
                            "id": f"seg_part_{idx + 1}",
                            "label": names[min(idx, len(names) - 1)],
                            "category": "model_part",
                            "box": pr["box"],
                            "polygons": pr["polys"],
                            "centroid": pr["centroid"],
                            "contourFitted": True,
                            "source": "local_contour",
                        }
                    )
                if out:
                    return out

    # Mode 2: Landscape / Terrain Map / Concept Art -> Lab + spatial organic contour super-regions
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    feats = np.stack(
        [
            lab[:, :, 0],
            lab[:, :, 1],
            lab[:, :, 2],
            (xx / max(1, w - 1)) * 42.0,
            (yy / max(1, h - 1)) * 68.0,
        ],
        axis=2,
    ).reshape(-1, 5)

    k = 10
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 16, 1.0)
    _, labels_flat, _ = cv2.kmeans(feats, k, None, criteria, 3, cv2.KMEANS_PP_CENTERS)
    seg_map = labels_flat.reshape(h, w)

    raw_comps: list[tuple[float, np.ndarray]] = []
    min_px = int(w * h * 0.0075)
    for ci in range(k):
        cm = (seg_map == ci).astype(np.uint8) * 255
        cm = _clean_binary_mask(cm, kernel_close=5, kernel_open=3)
        n_l, cc_lbl, stats, _ = cv2.connectedComponentsWithStats((cm > 0).astype(np.uint8), connectivity=8)
        for li in range(1, n_l):
            area = int(stats[li, cv2.CC_STAT_AREA])
            if area >= min_px:
                raw_comps.append((float(area), (cc_lbl == li).astype(np.uint8) * 255))

    raw_comps.sort(key=lambda x: x[0], reverse=True)
    used_labels: dict[str, int] = {}
    out_regions: list[dict[str, Any]] = []
    for idx, (_, cmask) in enumerate(raw_comps[:16], start=1):
        polys, tight_box, centroid, area_r = _mask_to_polygons(cmask, min_area_ratio=0.005, max_polys=2)
        if not polys:
            continue
        base_label, cat = _name_organic_region(bgr, edges, cmask, centroid, tight_box, idx)
        used_labels[base_label] = used_labels.get(base_label, 0) + 1
        final_label = base_label if used_labels[base_label] == 1 else f"{base_label} #{used_labels[base_label]}"
        out_regions.append(
            {
                "id": f"seg_{idx}",
                "label": final_label,
                "category": cat,
                "box": tight_box,
                "polygons": polys,
                "centroid": centroid,
                "contourFitted": True,
                "description": f"贴合轮廓占比 {round(area_r * 100, 1)}%",
                "source": "local_contour",
            }
        )
    if sam_regions:
        return sam_regions + out_regions[: max(0, 16 - len(sam_regions))]
    return out_regions


_CJK_FONT_CACHE: dict[int, Any] = {}


def _load_cjk_font(size: int = 15) -> Any:
    """Load a system TrueType/OpenType font supporting Chinese glyphs so contact sheets never draw tofu boxes."""
    if size in _CJK_FONT_CACHE:
        return _CJK_FONT_CACHE[size]
    candidates: list[str] = []
    if os.name == "nt":
        win_dir = os.environ.get("WINDIR") or "C:/Windows"
        candidates.extend([
            f"{win_dir}/Fonts/msyh.ttc",
            f"{win_dir}/Fonts/msyhbd.ttc",
            f"{win_dir}/Fonts/simhei.ttf",
            f"{win_dir}/Fonts/simsun.ttc",
            f"{win_dir}/Fonts/segoeui.ttf",
        ])
    else:
        candidates.extend([
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/STHeiti Medium.ttc",
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ])
    font: Any = None
    for cand in candidates:
        if os.path.isfile(cand):
            try:
                font = ImageFont.truetype(cand, size=size)
                break
            except Exception:
                continue
    if font is None:
        font = ImageFont.load_default()
    _CJK_FONT_CACHE[size] = font
    return font


def _draw_pill_label(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    *,
    font: Any,
    text_fill: tuple[int, int, int],
    bg_fill: tuple[int, int, int] = (10, 14, 22),
    pad_x: int = 8,
    pad_y: int = 4,
    min_w: int = 72,
) -> None:
    try:
        bbox = draw.textbbox((0, 0), text, font=font)
        tw = max(min_w, int(bbox[2] - bbox[0]) + pad_x * 2)
        th = max(22, int(bbox[3] - bbox[1]) + pad_y * 2)
    except Exception:
        tw, th = max(min_w, len(text) * 10 + pad_x * 2), 24
    draw.rectangle([x, y, x + tw, y + th], fill=bg_fill)
    draw.text((x + pad_x, y + pad_y - 1), text, fill=text_fill, font=font)


def render_side_by_side_compare(
    reference_path: Path,
    live_path: Path,
    out_path: Path,
    *,
    left_label: str = "TARGET CONCEPT (目标效果图)",
    right_label: str = "CURRENT STUDIO (当前实机)",
) -> Path:
    """Create a crisp side-by-side comparison PNG for AI Visual Critic & user inspection."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    target_h = 640
    header_h = 34
    gap = 10

    with Image.open(reference_path) as im_l, Image.open(live_path) as im_r:
        l_rgb = im_l.convert("RGB")
        r_rgb = im_r.convert("RGB")
        lw = max(240, int(round(l_rgb.width * (target_h / max(1, l_rgb.height)))))
        rw = max(240, int(round(r_rgb.width * (target_h / max(1, r_rgb.height)))))
        lw = min(lw, 1140)
        rw = min(rw, 1140)
        l_res = l_rgb.resize((lw, target_h), Image.Resampling.LANCZOS)
        r_res = r_rgb.resize((rw, target_h), Image.Resampling.LANCZOS)

    canvas = Image.new("RGB", (lw + gap + rw, header_h + target_h), (14, 16, 22))
    canvas.paste(l_res, (0, header_h))
    canvas.paste(r_res, (lw + gap, header_h))

    draw = ImageDraw.Draw(canvas)
    hdr_font = _load_cjk_font(15)
    draw.rectangle([0, 0, lw, header_h], fill=(24, 34, 58))
    draw.rectangle([lw + gap, 0, lw + gap + rw, header_h], fill=(20, 44, 42))
    draw.text((12, 7), left_label, fill=(235, 242, 255), font=hdr_font)
    draw.text((lw + gap + 12, 7), right_label, fill=(195, 255, 232), font=hdr_font)

    canvas.save(out_path, format="PNG")
    return out_path


def render_four_view_inspection_sheet(
    views: list[tuple[str, Path]],
    out_path: Path,
    *,
    title: str = "Isolated Model Inspection",
    subtitle: str = "",
) -> Path:
    """Stitch up to 4 isolated Studio turntable views into a crisp 2x2 inspection sheet."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cell_w, cell_h = 700, 420
    top_bar = 44
    gap = 8
    total_w = cell_w * 2 + gap * 3
    total_h = top_bar + cell_h * 2 + gap * 3

    canvas = Image.new("RGB", (total_w, total_h), (16, 19, 27))
    draw = ImageDraw.Draw(canvas)
    hdr_font = _load_cjk_font(16)
    lbl_font = _load_cjk_font(13)
    draw.rectangle([0, 0, total_w, top_bar], fill=(22, 27, 39))
    draw.text((16, 11), f"{title}   |   {subtitle}" if subtitle else title, fill=(232, 240, 255), font=hdr_font)

    coords = [
        (gap, top_bar + gap),
        (gap * 2 + cell_w, top_bar + gap),
        (gap, top_bar + gap * 2 + cell_h),
        (gap * 2 + cell_w, top_bar + gap * 2 + cell_h),
    ]
    for idx, (label, vpath) in enumerate(views[:4]):
        cx, cy = coords[idx]
        draw.rectangle([cx, cy, cx + cell_w, cy + cell_h], fill=(25, 30, 42))
        if vpath.is_file():
            with Image.open(vpath) as im:
                rgb = im.convert("RGB")
                scale = min(cell_w / max(1, rgb.width), cell_h / max(1, rgb.height))
                nw = max(1, int(round(rgb.width * scale)))
                nh = max(1, int(round(rgb.height * scale)))
                res = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
                ox = cx + (cell_w - nw) // 2
                oy = cy + (cell_h - nh) // 2
                canvas.paste(res, (ox, oy))
        _draw_pill_label(draw, cx + 8, cy + 8, label, font=lbl_font, text_fill=(125, 211, 252), bg_fill=(12, 16, 24))

    canvas.save(out_path, format="PNG")
    return out_path


def render_motion_strip_and_animated_preview(
    frames: list[tuple[str, Path]],
    out_strip_path: Path,
    out_anim_path: Path,
    *,
    title: str = "MOTION & GAMEPLAY VERIFICATION",
    subtitle: str = "",
    frame_duration_ms: int = 180,
) -> tuple[Path, Path]:
    """Build BOTH a labeled multi-frame contact sheet PNG (for AI & frame critique) and a looping animated WebP preview."""
    out_strip_path.parent.mkdir(parents=True, exist_ok=True)
    out_anim_path.parent.mkdir(parents=True, exist_ok=True)

    valid: list[tuple[str, Image.Image]] = []
    for label, fpath in frames:
        if fpath.is_file():
            with Image.open(fpath) as im:
                valid.append((label, im.convert("RGB")))

    if not valid:
        raise ValueError("No valid frame images available for motion verification.")

    cols = 4 if len(valid) >= 4 else len(valid)
    rows = (len(valid) + cols - 1) // cols
    cell_w, cell_h = 460, 276
    top_bar = 42
    gap = 8
    total_w = cols * cell_w + (cols + 1) * gap
    total_h = top_bar + rows * cell_h + (rows + 1) * gap

    sheet = Image.new("RGB", (total_w, total_h), (14, 17, 24))
    draw = ImageDraw.Draw(sheet)
    hdr_font = _load_cjk_font(16)
    lbl_font = _load_cjk_font(13)
    draw.rectangle([0, 0, total_w, top_bar], fill=(22, 27, 39))
    draw.text((14, 10), f"{title}   |   {subtitle}" if subtitle else title, fill=(232, 240, 255), font=hdr_font)

    anim_frames: list[Image.Image] = []
    anim_w, anim_h = 720, 432
    for idx, (label, rgb) in enumerate(valid):
        r = idx // cols
        c = idx % cols
        cx = gap + c * (cell_w + gap)
        cy = top_bar + gap + r * (cell_h + gap)
        draw.rectangle([cx, cy, cx + cell_w, cy + cell_h], fill=(22, 26, 36))
        scale = min(cell_w / max(1, rgb.width), cell_h / max(1, rgb.height))
        nw = max(1, int(round(rgb.width * scale)))
        nh = max(1, int(round(rgb.height * scale)))
        cell_im = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
        sheet.paste(cell_im, (cx + (cell_w - nw) // 2, cy + (cell_h - nh) // 2))
        _draw_pill_label(draw, cx + 6, cy + 6, label[:24], font=lbl_font, text_fill=(110, 231, 183), bg_fill=(10, 14, 22))

        # Resize consistently for smooth animated WebP loop
        asc = min(anim_w / max(1, rgb.width), anim_h / max(1, rgb.height))
        aw = max(1, int(round(rgb.width * asc)))
        ah = max(1, int(round(rgb.height * asc)))
        a_canvas = Image.new("RGB", (anim_w, anim_h), (12, 14, 20))
        a_canvas.paste(rgb.resize((aw, ah), Image.Resampling.LANCZOS), ((anim_w - aw) // 2, (anim_h - ah) // 2))
        adraw = ImageDraw.Draw(a_canvas)
        _draw_pill_label(adraw, 10, 10, label[:28], font=lbl_font, text_fill=(125, 211, 252), bg_fill=(12, 16, 26))
        anim_frames.append(a_canvas)

    sheet.save(out_strip_path, format="PNG")
    anim_frames[0].save(
        out_anim_path,
        format="WEBP",
        save_all=True,
        append_images=anim_frames[1:],
        duration=max(80, int(frame_duration_ms)),
        loop=0,
        quality=84,
    )
    for _, im in valid:
        im.close()
    return out_strip_path, out_anim_path
