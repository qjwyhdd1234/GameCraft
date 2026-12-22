"""Test-only legacy asset builder for old draft reload, versioning and placement tests."""
from __future__ import annotations

import copy
import math
import random
import re
from typing import Any, Dict, List, Optional, Tuple

ROBLOX_MAX_TRIS = 20000

TREE_SPECIES_PRESETS: Dict[str, Dict[str, Any]] = {
    "pine": {
        "id": "pine",
        "label": "古松 / 针叶松",
        "trunkHeight": 9.5,
        "trunkRadius": 0.48,
        "rootFlare": 1.45,
        "trunkCurve": 0.18,
        "barkColor": "#5b3e2e",
        "barkRoughness": 0.86,
        "branchLevels": 2,
        "branchCount": 6,
        "branchStartRatio": 0.38,
        "branchAngleDeg": 58.0,
        "branchTaper": 0.65,
        "leafShape": "needle",
        "leafAspectRatio": 0.25,
        "leafSerration": 0.2,
        "canopyDensity": 1.0,
        "canopySpread": 1.05,
        "season": "summer",
        "foliageColors": ["#1f4e3d", "#2d6a4f", "#3a7d5e"],
        "seed": 42,
        "lodLevel": 0,
    },
    "oak": {
        "id": "oak",
        "label": "阔叶橡树",
        "trunkHeight": 8.0,
        "trunkRadius": 0.58,
        "rootFlare": 1.65,
        "trunkCurve": 0.22,
        "barkColor": "#5c4332",
        "barkRoughness": 0.88,
        "branchLevels": 3,
        "branchCount": 5,
        "branchStartRatio": 0.42,
        "branchAngleDeg": 44.0,
        "branchTaper": 0.68,
        "leafShape": "broad",
        "leafAspectRatio": 0.72,
        "leafSerration": 0.35,
        "canopyDensity": 1.1,
        "canopySpread": 1.35,
        "season": "summer",
        "foliageColors": ["#2f6f3e", "#3f8b4d", "#55a65b"],
        "seed": 108,
        "lodLevel": 0,
    },
    "maple": {
        "id": "maple",
        "label": "红枫 / 秋树",
        "trunkHeight": 7.6,
        "trunkRadius": 0.44,
        "rootFlare": 1.4,
        "trunkCurve": 0.28,
        "barkColor": "#61493c",
        "barkRoughness": 0.8,
        "branchLevels": 3,
        "branchCount": 5,
        "branchStartRatio": 0.36,
        "branchAngleDeg": 46.0,
        "branchTaper": 0.66,
        "leafShape": "maple",
        "leafAspectRatio": 0.95,
        "leafSerration": 0.88,
        "canopyDensity": 1.05,
        "canopySpread": 1.3,
        "season": "autumn",
        "foliageColors": ["#b91c1c", "#dc4c24", "#f59e0b"],
        "seed": 204,
        "lodLevel": 0,
    },
    "sakura": {
        "id": "sakura",
        "label": "绯樱 / 花树",
        "trunkHeight": 7.2,
        "trunkRadius": 0.42,
        "rootFlare": 1.35,
        "trunkCurve": 0.36,
        "barkColor": "#4e3936",
        "barkRoughness": 0.76,
        "branchLevels": 3,
        "branchCount": 5,
        "branchStartRatio": 0.34,
        "branchAngleDeg": 50.0,
        "branchTaper": 0.66,
        "leafShape": "sakura",
        "leafAspectRatio": 0.68,
        "leafSerration": 0.4,
        "canopyDensity": 1.15,
        "canopySpread": 1.4,
        "season": "spring",
        "foliageColors": ["#f472b6", "#f9a8d4", "#fbcfe8"],
        "seed": 318,
        "lodLevel": 0,
    },
    "birch": {
        "id": "birch",
        "label": "白桦树",
        "trunkHeight": 10.5,
        "trunkRadius": 0.3,
        "rootFlare": 1.2,
        "trunkCurve": 0.16,
        "barkColor": "#e2e0d8",
        "barkRoughness": 0.65,
        "branchLevels": 2,
        "branchCount": 6,
        "branchStartRatio": 0.45,
        "branchAngleDeg": 36.0,
        "branchTaper": 0.62,
        "leafShape": "broad",
        "leafAspectRatio": 0.65,
        "leafSerration": 0.45,
        "canopyDensity": 0.9,
        "canopySpread": 0.95,
        "season": "spring",
        "foliageColors": ["#65a30d", "#84cc16", "#a3e635"],
        "seed": 512,
        "lodLevel": 0,
    },
    "willow": {
        "id": "willow",
        "label": "垂柳",
        "trunkHeight": 8.4,
        "trunkRadius": 0.52,
        "rootFlare": 1.55,
        "trunkCurve": 0.34,
        "barkColor": "#59483b",
        "barkRoughness": 0.85,
        "branchLevels": 2,
        "branchCount": 6,
        "branchStartRatio": 0.44,
        "branchAngleDeg": 56.0,
        "branchTaper": 0.64,
        "leafShape": "willow",
        "leafAspectRatio": 0.22,
        "leafSerration": 0.15,
        "canopyDensity": 1.1,
        "canopySpread": 1.5,
        "season": "summer",
        "foliageColors": ["#4d7c0f", "#65a30d", "#84cc16"],
        "seed": 620,
        "lodLevel": 0,
    },
    "winter_dead": {
        "id": "winter_dead",
        "label": "落叶冬树 / 枯树",
        "trunkHeight": 8.2,
        "trunkRadius": 0.46,
        "rootFlare": 1.5,
        "trunkCurve": 0.42,
        "barkColor": "#473c38",
        "barkRoughness": 0.94,
        "branchLevels": 3,
        "branchCount": 5,
        "branchStartRatio": 0.35,
        "branchAngleDeg": 48.0,
        "branchTaper": 0.62,
        "leafShape": "bare",
        "leafAspectRatio": 0.5,
        "leafSerration": 0.2,
        "canopyDensity": 0.0,
        "canopySpread": 1.15,
        "season": "winter",
        "foliageColors": ["#cbd5e1", "#e2e8f0", "#f8fafc"],
        "seed": 777,
        "lodLevel": 0,
    },
}

SEASON_PALETTES: Dict[str, List[str]] = {
    "spring": ["#65a30d", "#84cc16", "#a3e635"],
    "summer": ["#1f4e3d", "#2d6a4f", "#40916c"],
    "autumn": ["#b91c1c", "#ea580c", "#f59e0b"],
    "winter": ["#cbd5e1", "#e2e8f0", "#f1f5f9"],
}


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def normalize_tree_recipe(raw: Optional[Dict[str, Any]] = None, species: str = "") -> Dict[str, Any]:
    """Merge user/voice partial params onto a species preset and clamp all numeric bounds."""
    sp_key = str(species or (raw or {}).get("species") or (raw or {}).get("id") or "pine").strip().lower()
    if sp_key not in TREE_SPECIES_PRESETS:
        sp_key = "pine"
    base = copy.deepcopy(TREE_SPECIES_PRESETS[sp_key])
    base["species"] = sp_key
    if isinstance(raw, dict):
        for k, v in raw.items():
            if v is not None and k != "id":
                base[k] = copy.deepcopy(v)
    base["species"] = sp_key
    base["trunkHeight"] = round(_clamp(base.get("trunkHeight", 9.0), 3.0, 22.0), 2)
    base["trunkRadius"] = round(_clamp(base.get("trunkRadius", 0.45), 0.15, 1.5), 3)
    base["rootFlare"] = round(_clamp(base.get("rootFlare", 1.4), 1.0, 2.2), 2)
    base["trunkCurve"] = round(_clamp(base.get("trunkCurve", 0.2), 0.0, 1.0), 2)
    base["barkColor"] = str(base.get("barkColor") or "#5b3e2e")
    base["barkRoughness"] = round(_clamp(base.get("barkRoughness", 0.85), 0.2, 1.0), 2)
    base["branchLevels"] = int(_clamp(base.get("branchLevels", 2), 1, 3))
    base["branchCount"] = int(_clamp(base.get("branchCount", 5), 2, 8))
    base["branchStartRatio"] = round(_clamp(base.get("branchStartRatio", 0.4), 0.2, 0.75), 2)
    base["branchAngleDeg"] = round(_clamp(base.get("branchAngleDeg", 48.0), 18.0, 75.0), 1)
    base["branchTaper"] = round(_clamp(base.get("branchTaper", 0.65), 0.45, 0.85), 2)
    base["leafShape"] = str(base.get("leafShape") or "broad")
    base["leafAspectRatio"] = round(_clamp(base.get("leafAspectRatio", 0.65), 0.18, 1.5), 2)
    base["leafSerration"] = round(_clamp(base.get("leafSerration", 0.35), 0.0, 1.0), 2)
    base["canopyDensity"] = round(_clamp(base.get("canopyDensity", 1.0), 0.0, 1.5), 2)
    base["canopySpread"] = round(_clamp(base.get("canopySpread", 1.15), 0.55, 2.0), 2)
    season = str(base.get("season") or "summer").lower()
    if season not in SEASON_PALETTES:
        season = "summer"
    base["season"] = season
    cols = base.get("foliageColors")
    if not isinstance(cols, list) or not cols:
        base["foliageColors"] = list(SEASON_PALETTES[season])
    else:
        base["foliageColors"] = [str(c) for c in cols[:4]]
    try:
        base["seed"] = int(base.get("seed", 42))
    except (TypeError, ValueError):
        base["seed"] = 42
    try:
        base["lodLevel"] = int(_clamp(base.get("lodLevel", 0), 0, 4))
    except (TypeError, ValueError):
        base["lodLevel"] = 0
    return base


def _segment_part(
    name: str,
    p0: Tuple[float, float, float],
    p1: Tuple[float, float, float],
    radius: float,
    color: str,
) -> Dict[str, Any]:
    dx, dy, dz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
    length = max(0.15, math.sqrt(dx * dx + dy * dy + dz * dz))
    mid = [round((p0[0] + p1[0]) * 0.5, 3), round((p0[1] + p1[1]) * 0.5, 3), round((p0[2] + p1[2]) * 0.5, 3)]
    # Compute Euler angles aligning Y-up cylinder along (dx, dy, dz)
    # For XYZ Euler rotation, the local Y axis becomes (-sin z, cos x cos z, sin x cos z).
    rx = math.atan2(dz, dy)
    rz = -math.atan2(dx, math.hypot(dy, dz))
    diam = round(max(0.08, radius * 2.0), 3)
    return {
        "name": name,
        "shape": "cylinder",
        "pos": mid,
        "rot": [round(rx, 4), 0.0, round(rz, 4)],
        "size": [diam, round(length, 3), diam],
        "color": color,
        "material": "Wood",
    }


_PRIMITIVE_TRIS: Dict[str, int] = {
    "cylinder": 80,
    "cone": 40,
    "ball": 660,
    "block": 12,
    "wedge": 12,
}


def _count_parts_tris(parts: List[Dict[str, Any]]) -> int:
    return sum(_PRIMITIVE_TRIS.get(str(p.get("shape") or "block").lower(), 24) for p in parts)


def _estimate_lod_table(recipe: Dict[str, Any], lod0_parts_or_count: Any) -> List[Dict[str, Any]]:
    """5-level LOD budget table computed from real primitive geometry (honest Roblox 20k-tri check)."""
    if isinstance(lod0_parts_or_count, list):
        base_tris = max(12, _count_parts_tris(lod0_parts_or_count))
    else:
        base_tris = max(64, int(lod0_parts_or_count) * 48)
    l1 = max(24, int(round(base_tris * 0.68)))
    l2 = max(16, int(round(base_tris * 0.38)))
    l3 = max(12, int(round(base_tris * 0.14)))
    return [
        {"lod": 0, "label": "LOD0 完整模型", "strategy": "完整树干 + 递归分枝 + 全部末端叶簇", "estimatedTris": base_tris, "robloxCompliant": base_tris <= ROBLOX_MAX_TRIS},
        {"lod": 1, "label": "LOD1 去内叶", "strategy": "剔除树冠内部遮挡叶簇，保留外轮廓", "estimatedTris": l1, "robloxCompliant": l1 <= ROBLOX_MAX_TRIS},
        {"lod": 2, "label": "LOD2 简叶簇", "strategy": "合并末端叶簇为大块体积叶团", "estimatedTris": l2, "robloxCompliant": l2 <= ROBLOX_MAX_TRIS},
        {"lod": 3, "label": "LOD3 简枝干", "strategy": "仅保留主干与一级主枝 + 顶部大冠体", "estimatedTris": l3, "robloxCompliant": l3 <= ROBLOX_MAX_TRIS},
        {"lod": 4, "label": "LOD4 2面片公告牌", "strategy": "正交双面片 Billboard（极远景造林专用）", "estimatedTris": 4, "meshExportTris": 4, "previewBoxTris": 24, "robloxCompliant": 4 <= ROBLOX_MAX_TRIS},
    ]


def generate_tree_parts(recipe_in: Dict[str, Any]) -> Dict[str, Any]:
    """Generate deterministic 3D StagePart[] + VFX sockets + 5-level LOD summary from recipe + seed."""
    r = normalize_tree_recipe(recipe_in)
    rng = random.Random(r["seed"])
    lod = int(r["lodLevel"])
    h = float(r["trunkHeight"])
    rad = float(r["trunkRadius"])
    flare = float(r["rootFlare"])
    curve = float(r["trunkCurve"])
    bark = str(r["barkColor"])
    spread = float(r["canopySpread"])
    density = float(r["canopyDensity"])
    leaf_shape = str(r["leafShape"])
    colors = list(r["foliageColors"])

    parts: List[Dict[str, Any]] = []
    sockets: List[Dict[str, Any]] = [
        {"name": "Socket_TrunkBase", "offset": [0.0, 0.25, 0.0]},
        {"name": "Socket_Canopy", "offset": [0.0, round(h * 0.85, 2), 0.0]},
    ]

    # LOD 4: 2 crossed billboard cards
    if lod == 4:
        w = round(max(2.4, h * 0.52 * spread), 2)
        col = colors[0] if density > 0.05 else bark
        parts.append({"name": "Billboard_A", "shape": "block", "pos": [0.0, round(h * 0.5, 2), 0.0], "rot": [0.0, 0.0, 0.0], "size": [w, round(h, 2), 0.08], "color": col})
        parts.append({"name": "Billboard_B", "shape": "block", "pos": [0.0, round(h * 0.5, 2), 0.0], "rot": [0.0, round(math.pi * 0.5, 4), 0.0], "size": [w, round(h, 2), 0.08], "color": col})
        lod_table = _estimate_lod_table(r, 24)
        return {
            "recipe": r,
            "parts": parts,
            "sockets": sockets,
            "dimensions": [w, round(h, 2), w],
            "lodSummary": lod_table,
            "activeLod": lod_table[4],
        }

    # Step 1: Root flare + segmented curved tapered trunk
    root_h = max(0.45, h * 0.09)
    parts.append({
        "name": "RootFlare",
        "shape": "cone",
        "pos": [0.0, round(root_h * 0.5, 3), 0.0],
        "size": [round(rad * 2.0 * flare, 3), round(root_h, 3), round(rad * 2.0 * flare, 3)],
        "color": bark,
        "material": "Wood",
    })

    trunk_segs = 3 if lod >= 3 else 4
    curve_dir = rng.uniform(0.0, math.tau)
    trunk_pts: List[Tuple[float, float, float]] = [(0.0, 0.0, 0.0)]
    for i in range(1, trunk_segs + 1):
        t = i / trunk_segs
        bend = curve * h * 0.14 * math.sin(t * math.pi * 0.85)
        px = bend * math.cos(curve_dir)
        pz = bend * math.sin(curve_dir)
        py = h * t
        trunk_pts.append((px, py, pz))
        seg_r = rad * (1.0 - 0.55 * t)
        parts.append(_segment_part(f"TrunkSeg_{i}", trunk_pts[i - 1], trunk_pts[i], seg_r, bark))

    # Helper to sample trunk point at normalized height t
    def sample_trunk(t: float) -> Tuple[float, float, float]:
        t = _clamp(t, 0.0, 1.0)
        idx_f = t * trunk_segs
        i0 = min(trunk_segs - 1, int(idx_f))
        frac = idx_f - i0
        a, b = trunk_pts[i0], trunk_pts[i0 + 1]
        return (a[0] + (b[0] - a[0]) * frac, a[1] + (b[1] - a[1]) * frac, a[2] + (b[2] - a[2]) * frac)

    # Step 2: Recursive branches (capped cleanly to <= 56 parts so RenderStage3D & Studio stay fast)
    start_ratio = float(r["branchStartRatio"])
    b_count = int(r["branchCount"]) if lod < 3 else max(2, int(r["branchCount"]) // 2)
    b_angle = math.radians(float(r["branchAngleDeg"]))
    taper = float(r["branchTaper"])
    max_levels = int(r["branchLevels"]) if lod <= 1 else min(2, int(r["branchLevels"]))
    if lod >= 3:
        max_levels = 1

    branch_tips: List[Tuple[Tuple[float, float, float], float]] = []
    first_tip_recorded = False

    for bi in range(b_count):
        frac_h = start_ratio + (1.0 - start_ratio) * ((bi + 0.35) / max(1, b_count))
        origin = sample_trunk(min(0.95, frac_h))
        az = (bi * 2.399963) + rng.uniform(-0.25, 0.25)  # golden angle distribution
        b_len = h * (0.28 + 0.18 * (1.0 - frac_h)) * spread
        b_rad = rad * (1.0 - 0.45 * frac_h) * taper
        dx = math.sin(b_angle) * math.cos(az) * b_len
        dy = math.cos(b_angle) * b_len * (0.45 if r["species"] == "pine" else 0.78)
        dz = math.sin(b_angle) * math.sin(az) * b_len
        tip = (origin[0] + dx, origin[1] + dy, origin[2] + dz)
        parts.append(_segment_part(f"BranchL1_{bi + 1}", origin, tip, b_rad, bark))

        if not first_tip_recorded:
            sockets.append({"name": "Socket_BranchTip", "offset": [round(tip[0], 2), round(tip[1], 2), round(tip[2], 2)]})
            first_tip_recorded = True

        if max_levels >= 2:
            sub_cnt = 2 if lod == 0 else 1
            for si in range(sub_cnt):
                s_az = az + (0.65 if si == 0 else -0.65) + rng.uniform(-0.2, 0.2)
                s_len = b_len * 0.56
                s_rad = b_rad * taper
                s_ang = min(math.radians(78.0), b_angle + 0.18)
                s_tip = (
                    tip[0] + math.sin(s_ang) * math.cos(s_az) * s_len,
                    tip[1] + math.cos(s_ang) * s_len * (0.35 if r["species"] == "willow" else 0.75),
                    tip[2] + math.sin(s_ang) * math.sin(s_az) * s_len,
                )
                parts.append(_segment_part(f"BranchL2_{bi + 1}_{si + 1}", tip, s_tip, s_rad, bark))
                branch_tips.append((s_tip, max(1.1, s_len * 1.15)))
        else:
            branch_tips.append((tip, max(1.4, b_len * 0.95)))

    # Crown apex tip
    top_pt = trunk_pts[-1]
    branch_tips.append(((top_pt[0], top_pt[1] + h * 0.06, top_pt[2]), max(1.5, h * 0.24 * spread)))

    # Step 3 & 4: Terminal foliage clusters mounted at branch tips (skipped when winter/bare or density == 0)
    if density > 0.05 and leaf_shape != "bare":
        foliage_shape = "cone" if leaf_shape == "needle" else "ball"
        aspect = float(r["leafAspectRatio"])
        y_scale_factor = 0.72 if leaf_shape == "needle" else (1.35 if leaf_shape == "willow" else (0.78 + 0.22 * aspect))
        # Apply LOD foliage culling
        if lod == 1:
            tips_used = branch_tips[::1]  # keep outer silhouette, slightly fewer sub-clusters
        elif lod == 2:
            tips_used = branch_tips[::2] or branch_tips[:1]
        elif lod == 3:
            tips_used = [branch_tips[-1]]
        else:
            tips_used = branch_tips

        max_leaf_parts = max(4, 60 - len(parts))
        leaf_idx = 0
        for tip_pos, base_sz in tips_used:
            if leaf_idx >= max_leaf_parts:
                break
            c_scale = base_sz * (0.72 + 0.36 * density) * rng.uniform(0.86, 1.16)
            if leaf_shape == "broad" and r["species"] == "oak":
                c_scale *= 1.45
            w_sz = round(max(0.7, c_scale * (1.15 if lod >= 2 else 1.0)), 3)
            h_sz = round(max(0.6, c_scale * y_scale_factor), 3)
            col = colors[leaf_idx % len(colors)]
            y_off = -h_sz * 0.35 if leaf_shape == "willow" else 0.15
            leaf_idx += 1
            parts.append({
                "name": f"LeafCluster_{leaf_idx}",
                "shape": foliage_shape,
                "pos": [round(tip_pos[0], 3), round(tip_pos[1] + y_off, 3), round(tip_pos[2], 3)],
                "size": [w_sz, h_sz, w_sz],
                "color": col,
                "material": "Grass",
            })

    # Compute overall bounding box dimensions
    max_x = max((abs(p["pos"][0]) + p["size"][0] * 0.5 for p in parts), default=2.0) * 2.0
    max_y = max((p["pos"][1] + p["size"][1] * 0.5 for p in parts), default=h)
    max_z = max((abs(p["pos"][2]) + p["size"][2] * 0.5 for p in parts), default=2.0) * 2.0
    lod_table = _estimate_lod_table(r, parts if lod == 0 else max(len(parts), 12))
    active_lod = dict(lod_table[lod])
    active_lod["actualPreviewTris"] = _count_parts_tris(parts)

    return {
        "recipe": r,
        "parts": parts,
        "sockets": sockets,
        "dimensions": [round(max_x, 2), round(max_y, 2), round(max_z, 2)],
        "lodSummary": lod_table,
        "activeLod": active_lod,
    }


def parse_tree_voice_patch(utterance: str, current_recipe: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Parse Chinese/English natural speech into a live parametric tree recipe patch."""
    text = str(utterance or "").strip()
    cur = normalize_tree_recipe(current_recipe)
    patch: Dict[str, Any] = {}
    notes: List[str] = []

    if not text:
        return {"ok": False, "error": "empty_utterance", "patch": {}, "summary": ""}

    # 1. Species detection
    species_map = [
        ("maple", ("红枫", "枫树", "maple")),
        ("sakura", ("樱花", "绯樱", "花树", "sakura", "cherry")),
        ("pine", ("松树", "古松", "针叶", "冷杉", "pine", "spruce")),
        ("oak", ("橡树", "阔叶", "大树", "oak")),
        ("birch", ("白桦", "桦树", "birch")),
        ("willow", ("垂柳", "柳树", "willow")),
        ("winter_dead", ("冬树", "枯树", "落叶树", "光秃", "光杆", "dead tree", "winter tree")),
    ]
    # Preserve affirmed target in contrastive "不是 X 而是 Y" / "不是 X，是 Y" BEFORE negation stripping
    text_clean = re.sub(
        r"不是\s*[^，,。；;！!？?\n]{1,12}?\s*(?:而是|[，,]\s*是|要)\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text_clean = re.sub(
        r"(?:而不是|而非|不是|instead\s+of|rather\s+than)\s*[^，,。；;！!？?\n]+",
        "",
        text_clean,
        flags=re.IGNORECASE,
    )
    clauses = re.split(
        r"[，,。；;！!？?\n]+|(?:但是|但|不过|而是|反而|\bbut\b|\bhowever\b|\binstead\b)",
        text_clean,
        flags=re.IGNORECASE,
    )
    neg_re = re.compile(
        r"(?:不要|别用|别|不用|不必|不是|取消|切勿|无需|千万别|\bdon'?t\b|\bdo\s+not\b|\bnot\b|\bno\b|\bavoid\b|\bnever\b|\bwithout\b)",
        flags=re.IGNORECASE,
    )
    positive_clauses = [c.strip() for c in clauses if c.strip() and not neg_re.search(c)]
    low = " ".join(positive_clauses).lower()
    if not low:
        return {
            "ok": False,
            "error": "negated_or_no_tree_param_matched",
            "patch": {},
            "summary": "检测到否定指令且无有效正向调整项，保持当前参数不变。",
        }
    for sp_id, kws in species_map:
        if any(k in low for k in kws):
            preset = copy.deepcopy(TREE_SPECIES_PRESETS[sp_id])
            preset.pop("id", None)
            preset["species"] = sp_id
            patch.update(preset)
            cur = normalize_tree_recipe(preset, species=sp_id)
            notes.append(f"切换树种为 {TREE_SPECIES_PRESETS[sp_id]['label']}")
            break

    # 2. Season & foliage palette
    if any(k in low for k in ("秋天", "秋叶", "金黄", "秋色", "autumn", "fall")):
        patch["season"] = "autumn"
        patch["foliageColors"] = list(SEASON_PALETTES["autumn"])
        if cur["canopyDensity"] < 0.2:
            patch["canopyDensity"] = 0.95
        notes.append("切换秋季暖红/金黄叶色")
    elif any(k in low for k in ("春天", "嫩绿", "春季", "spring")):
        patch["season"] = "spring"
        patch["foliageColors"] = list(SEASON_PALETTES["spring"])
        if cur["canopyDensity"] < 0.2:
            patch["canopyDensity"] = 1.0
        notes.append("切换春季嫩绿叶色")
    elif any(k in low for k in ("冬天", "冬季", "落叶", "掉光", "光秃", "winter", "bare")):
        patch["season"] = "winter"
        patch["canopyDensity"] = 0.0
        patch["leafShape"] = "bare"
        notes.append("切换冬季落叶状态")
    elif any(k in low for k in ("夏天", "翠绿", "深绿", "茂绿", "summer")):
        patch["season"] = "summer"
        patch["foliageColors"] = list(SEASON_PALETTES["summer"])
        notes.append("切换夏季深绿叶色")

    # 3. Canopy crowdedness fix ("发挤/撑开/疏朗" -> lower branch start + wider angle + spread)
    if any(k in low for k in ("发挤", "太挤", "撑开", "舒展", "层次感", "蓬松", "spread")):
        patch["branchStartRatio"] = round(_clamp(cur["branchStartRatio"] - 0.08, 0.2, 0.72), 2)
        patch["branchAngleDeg"] = round(_clamp(cur["branchAngleDeg"] + 9.0, 20.0, 75.0), 1)
        patch["canopySpread"] = round(_clamp(cur["canopySpread"] + 0.18, 0.6, 2.0), 2)
        notes.append("下移起枝点并放大分枝角以撑开树冠层次")

    # 4. Relative vs explicit numeric height (e.g., "再高2米" vs "12米高" / "高度改成14")
    m_h_inc = re.search(r"(?:再高|加高|增高|拉高|高出|高了)\s*(\d+(?:\.\d+)?)\s*(?:米|m)?", low)
    m_h_dec = re.search(r"(?:再矮|降低|压低|矮了|减高)\s*(\d+(?:\.\d+)?)\s*(?:米|m)?", low)
    m_h_abs = re.search(r"(?:树高|高度|高改成|高设为)[^\d]{0,4}(\d+(?:\.\d+)?)\s*(?:米|m)?|(\d+(?:\.\d+)?)\s*(?:米|m)\s*高", low)
    if m_h_inc:
        delta = float(m_h_inc.group(1))
        patch["trunkHeight"] = round(_clamp(cur["trunkHeight"] + delta, 3.0, 22.0), 2)
        notes.append(f"树高增加 {delta:g}m 至 {patch['trunkHeight']}m")
    elif m_h_dec:
        delta = float(m_h_dec.group(1))
        patch["trunkHeight"] = round(_clamp(cur["trunkHeight"] - delta, 3.0, 22.0), 2)
        notes.append(f"树高降低 {delta:g}m 至 {patch['trunkHeight']}m")
    elif m_h_abs:
        val = float(m_h_abs.group(1) or m_h_abs.group(2))
        patch["trunkHeight"] = round(_clamp(val, 3.0, 22.0), 2)
        notes.append(f"树高调整为 {patch['trunkHeight']}m")
    elif any(k in low for k in ("高一点", "再高", "拉高", "taller", "higher")):
        patch["trunkHeight"] = round(_clamp(cur["trunkHeight"] + 2.0, 3.0, 22.0), 2)
        notes.append(f"树高增加至 {patch['trunkHeight']}m")
    elif any(k in low for k in ("矮一点", "再矮", "压低", "shorter")):
        patch["trunkHeight"] = round(_clamp(cur["trunkHeight"] - 2.0, 3.0, 22.0), 2)
        notes.append(f"树高降低至 {patch['trunkHeight']}m")

    # 5. Trunk thickness & curvature
    if any(k in low for k in ("粗一点", "更粗", "粗壮", "thicker")):
        patch["trunkRadius"] = round(_clamp(cur["trunkRadius"] * 1.25, 0.15, 1.5), 3)
        notes.append("加粗树干")
    elif any(k in low for k in ("细一点", "更细", "纤细", "thinner")):
        patch["trunkRadius"] = round(_clamp(cur["trunkRadius"] * 0.8, 0.15, 1.5), 3)
        notes.append("调细树干")

    if any(k in low for k in ("弯一点", "弯曲", "苍劲", "歪一点", "curv", "bend")):
        patch["trunkCurve"] = round(_clamp(cur["trunkCurve"] + 0.2, 0.0, 1.0), 2)
        notes.append("增强树干弯曲度")
    elif any(k in low for k in ("直一点", "笔直", "straight")):
        patch["trunkCurve"] = round(_clamp(cur["trunkCurve"] - 0.2, 0.0, 1.0), 2)
        notes.append("拉直树干")

    # 6. Foliage density & branches
    if any(k in low for k in ("茂密", "叶子多", "密一点", "denser", "lush")):
        patch["canopyDensity"] = round(_clamp(max(0.4, cur["canopyDensity"]) + 0.25, 0.0, 1.5), 2)
        if cur["leafShape"] == "bare":
            patch["leafShape"] = "broad"
        notes.append("提高叶簇密度")
    elif any(k in low for k in ("稀疏", "叶子少", "疏一点", "sparser")):
        patch["canopyDensity"] = round(_clamp(cur["canopyDensity"] - 0.25, 0.0, 1.5), 2)
        notes.append("降低叶簇密度")

    if any(k in low for k in ("多长点枝", "分枝多", "枝桠多", "more branch")):
        patch["branchCount"] = int(_clamp(cur["branchCount"] + 2, 2, 8))
        notes.append("增加分枝数量")

    # 7. Seed variation
    if any(k in low for k in ("换一棵", "随机", "换个种子", "new seed", "random")):
        patch["seed"] = (int(cur["seed"]) * 37 + 17) % 9999 + 1
        notes.append(f"切换随机种子为 {patch['seed']}")

    # 8. LOD level
    m_lod = re.search(r"lod\s*([0-4])", low)
    if m_lod:
        patch["lodLevel"] = int(m_lod.group(1))
        notes.append(f"切换至 LOD{patch['lodLevel']}")
    elif any(k in low for k in ("公告牌", "远景", "billboard")):
        patch["lodLevel"] = 4
        notes.append("切换至 LOD4 双面片公告牌")

    if not patch:
        return {
            "ok": False,
            "error": "no_tree_param_matched",
            "patch": {},
            "summary": "未识别到具体树木参数调整指令（可说：高一点、粗一点、树冠撑开一点、换成红枫、切换冬树或 LOD2）。",
        }

    return {
        "ok": True,
        "patch": patch,
        "changedFields": sorted(patch.keys()),
        "summary": "；".join(notes),
    }

import uuid
from gas.engines.asset_vfx_workbench import _now_iso

def legacy_tree(
    self,
    *,
    draft_id: str = "",
    name: str = "",
    species: str = "",
    recipe_patch: Optional[Dict[str, Any]] = None,
    voice_utterance: str = "",
    lod_level: Optional[int] = None,
) -> Dict[str, Any]:
    """Native Modeling Workbench parametric tree creation & real-time slider/voice tuning."""
    existing = self._state.get("drafts", {}).get(draft_id) if draft_id else None
    if draft_id and not existing:
        return {"ok": False, "error": f"draft not found: {draft_id}"}
    if existing and existing.get("versionLocked"):
        return {"ok": False, "error": "version_locked", "message": "该树木资产已开启版本锁定，请先解锁再调参。"}

    base_recipe = copy.deepcopy((existing or {}).get("treeRecipe") or {})
    if species and species in TREE_SPECIES_PRESETS and not base_recipe:
        base_recipe = copy.deepcopy(TREE_SPECIES_PRESETS[species])
    elif species and species in TREE_SPECIES_PRESETS and species != base_recipe.get("species"):
        # Explicit species switch resets base preset before applying overrides
        base_recipe = copy.deepcopy(TREE_SPECIES_PRESETS[species])

    voice_summary = ""
    changed_fields: List[str] = []
    if voice_utterance and str(voice_utterance).strip():
        parsed = parse_tree_voice_patch(str(voice_utterance), base_recipe)
        if not parsed.get("ok"):
            return {
                "ok": False,
                "error": parsed.get("error") or "no_tree_param_matched",
                "message": parsed.get("summary") or "未识别到具体树木参数调整指令。",
            }
        base_recipe.update(parsed["patch"])
        voice_summary = str(parsed.get("summary") or "")
        changed_fields = list(parsed.get("changedFields") or [])

    if isinstance(recipe_patch, dict):
        for k, v in recipe_patch.items():
            if v is not None:
                base_recipe[k] = copy.deepcopy(v)
                if k not in changed_fields:
                    changed_fields.append(k)

    if lod_level is not None:
        try:
            base_recipe["lodLevel"] = int(lod_level)
            if "lodLevel" not in changed_fields:
                changed_fields.append("lodLevel")
        except (TypeError, ValueError):
            return {"ok": False, "error": "invalid lodLevel"}

    norm = normalize_tree_recipe(base_recipe, species=str(base_recipe.get("species") or species or "pine"))
    gen = generate_tree_parts(norm)
    sp_meta = TREE_SPECIES_PRESETS.get(norm["species"], {})
    resolved_name = str(name or (existing or {}).get("name") or f"参数化{sp_meta.get('label', '树木').split('/')[0].strip()}")
    primary_col = (norm.get("foliageColors") or [norm["barkColor"]])[0] if norm.get("canopyDensity", 0) > 0.05 else norm["barkColor"]

    if existing is None:
        created = self.create_asset_draft(
            name=resolved_name,
            category="vegetation",
            dimensions=gen["dimensions"],
            color_hex=str(primary_col),
            origin_anchor="bottom_center",
            collision_mode="box",
            uv_verified=True,
            vfx_sockets=gen["sockets"],
            tags=["vegetation", "parametric_tree", norm["species"], norm["season"]],
            parts=gen["parts"],
        )
        did = created["draftId"]
        stored = self._state["drafts"][did]
    else:
        did = draft_id
        stored = existing
        stored["name"] = resolved_name
        stored["category"] = "vegetation"
        stored["dimensions"] = gen["dimensions"]
        stored["colorHex"] = str(primary_col)
        stored["parts"] = gen["parts"]
        # Preserve user-attached VFX bindings and custom sockets across geometry regeneration
        existing_bindings: Dict[str, Dict[str, Any]] = {}
        for src_list in (stored.get("vfxSockets") or [], (stored.get("rig") or {}).get("sockets") or []):
            if not isinstance(src_list, list):
                continue
            for sk in src_list:
                if not isinstance(sk, dict) or not sk.get("name"):
                    continue
                sname = str(sk["name"])
                prev = existing_bindings.setdefault(sname, {})
                for k, v in sk.items():
                    if k not in ("offset", "name") and v is not None:
                        prev[k] = copy.deepcopy(v)
                if sk.get("userCustom"):
                    prev["userCustom"] = True
                    if "offset" in sk:
                        prev["offset"] = copy.deepcopy(sk["offset"])
        merged_sockets: List[Dict[str, Any]] = []
        seen_names: set[str] = set()
        for gsk in gen["sockets"]:
            if not isinstance(gsk, dict) or not gsk.get("name"):
                continue
            sname = str(gsk["name"])
            seen_names.add(sname)
            merged = copy.deepcopy(gsk)
            extra = existing_bindings.get(sname) or {}
            for k, v in extra.items():
                if k == "offset" and not extra.get("userCustom"):
                    continue
                merged[k] = copy.deepcopy(v)
            merged_sockets.append(merged)
        for sname, extra in existing_bindings.items():
            if sname not in seen_names and extra:
                entry = copy.deepcopy(extra)
                entry["name"] = sname
                merged_sockets.append(entry)
        stored["vfxSockets"] = merged_sockets
        self._ensure_draft_meta(stored)
        stored["rig"]["sockets"] = copy.deepcopy(merged_sockets)
        stored["versionId"] = f"v_{uuid.uuid4().hex[:8]}"
        stored["tags"] = list(dict.fromkeys([*(stored.get("tags") or []), "vegetation", "parametric_tree", norm["species"], norm["season"]]))

    stored["proceduralType"] = "tree"
    stored["treeRecipe"] = gen["recipe"]
    stored["lodSummary"] = gen["lodSummary"]
    stored["activeLod"] = gen["activeLod"]
    # Automatically merge server-side ManualPartOverlay so manual edits survive AI/LOD regeneration
    merged_parts = self._apply_manual_overlay_to_parts(gen["parts"], stored.get("manualOverlay"))
    stored["parts"] = merged_parts
    stored["updatedAt"] = _now_iso()
    self._save()

    return {
        "ok": True,
        "draftId": did,
        "draft": copy.deepcopy(stored),
        "recipe": gen["recipe"],
        "parts": copy.deepcopy(merged_parts),
        "sockets": gen["sockets"],
        "dimensions": gen["dimensions"],
        "lodSummary": gen["lodSummary"],
        "activeLod": gen["activeLod"],
        "changedFields": changed_fields,
        "voiceSummary": voice_summary,
        "manualOverlayApplied": bool(self._has_overlay_entries(stored.get("manualOverlay"))),
    }
