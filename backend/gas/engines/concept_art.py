"""Native Multi-View Concept Art Generator, 4-Tier Reference Discovery Radar & 2D Depth/Elevation Helper.

Capabilities:
1. 4-tier automatic reference image discovery (no manual drag-into-chat required):
   - L1: Explicit picks / uploaded or @-mentioned images in the current turn
   - L2: Infinite canvas snapshots (BoardCanvasPane DB) filtered to concept/reference/upload
         and scored by asset keyword overlap + multi-angle group bundling
   - L3: Project directory scan (docs/design, references, concept, assets, root) excluding
         PBR texture maps and QA/render artifacts
   - Domain-safe isolation so a map reference never hijacks a single character/prop task
2. Native model image generation & single-image -> multi-angle expansion:
   - Gemini native multimodal image generation (`responseModalities: ["TEXT", "IMAGE"]`),
     supporting both text-to-image and image-to-image multi-angle consistency
   - OpenAI-compatible `/images/generations`
   - Clean native directive fallback for `cli_agy` built-in `image-generator` (Nano Banana)
   - Automatic 2x2 multi-angle concept sheet compositing + instant canvas snapshot payload
3. Lightweight 2D elevation / depth helper (optional local ONNX Depth Anything V2 Small
   with fast PIL vertical-tier & horizon fallback).
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
from pathlib import Path
import re
import shutil
import time
from typing import Any
import uuid

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from ..config import APP_DATA_DIR, SNAPSHOTS_DIR
from .cc_switch import discover_cc_switch_providers, resolve_cc_switch_provider
from .proxy import create_async_http_client, format_network_error


# ---------------------------------------------------------------------------
# 1. Domain Multi-Angle Templates
# ---------------------------------------------------------------------------
MULTIVIEW_TEMPLATES: dict[str, list[dict[str, str]]] = {
    "humanoid_outfit": [
        {
            "key": "hero_34",
            "label": "3/4 主视角",
            "prompt": "clean 3/4 hero concept art view on neutral studio light-grey background, full body visible head to boots, crisp material contrast, game-ready silhouette, no text",
        },
        {
            "key": "front",
            "label": "正面正视图",
            "prompt": "exact orthographic front elevation turnaround view matching the reference character's proportions, silhouette, armor seams, colors and materials 1:1, neutral studio background, no text",
        },
        {
            "key": "side",
            "label": "侧面正视图",
            "prompt": "exact orthographic side profile turnaround view matching the reference character's exact height, posture, armor depth, cloak drape and materials 1:1, neutral studio background, no text",
        },
        {
            "key": "back",
            "label": "背面正视图",
            "prompt": "exact orthographic rear back turnaround view matching the reference character's exact silhouette, back armor/cloak/straps, colors and materials 1:1, neutral studio background, no text",
        },
    ],
    "creature_monster": [
        {
            "key": "hero_34",
            "label": "3/4 主视角",
            "prompt": "clean 3/4 hero creature concept art on neutral studio background, full anatomy and stance grounded cleanly, readable silhouette and focal weak-point details, no text",
        },
        {
            "key": "side_profile",
            "label": "侧面轮廓图",
            "prompt": "orthographic side profile turnaround matching the reference creature's exact body length, height proportions, limb grounding and tail/wing span 1:1, neutral studio background, no text",
        },
        {
            "key": "back",
            "label": "背面结构图",
            "prompt": "orthographic rear back view matching the reference creature's exact dorsal armor/scales/muscles, tail/wing attachment and coloring 1:1, neutral studio background, no text",
        },
        {
            "key": "top_45",
            "label": "45° 俯视跨度图",
            "prompt": "elevated 45-degree top-down overview matching the reference creature's exact footprint, shoulder/hip width, multi-limb stance and wing/tail span 1:1, neutral studio background, no text",
        },
    ],
    "hard_surface": [
        {
            "key": "hero_34",
            "label": "3/4 主视角",
            "prompt": "clean 3/4 hero game asset concept art on neutral studio background, crisp architectural/hard-surface proportions, structural supports and PBR wear, no text",
        },
        {
            "key": "front_elevation",
            "label": "正立面图",
            "prompt": "orthographic front elevation view matching the reference prop/structure's exact proportions, bevels, openings, height and materials 1:1, neutral studio background, no text",
        },
        {
            "key": "side_elevation",
            "label": "侧立面厚度图",
            "prompt": "orthographic side elevation view showing exact structural thickness, vertical elevation steps, brackets and depth matching the reference 1:1, neutral studio background, no text",
        },
        {
            "key": "back_top",
            "label": "背面/顶视封闭图",
            "prompt": "rear 3/4 elevated view confirming closed back geometry, roof/top details and consistent wear matching the reference 1:1, neutral studio background, no text",
        },
    ],
    "foliage_organic": [
        {
            "key": "hero_34",
            "label": "3/4 完整轮廓",
            "prompt": "clean 3/4 game environment foliage/rock asset concept art on neutral studio background, grounded root flare, sculpted canopy volumes, matte organic PBR look, no text",
        },
        {
            "key": "side_90",
            "label": "侧转 90° 轮廓",
            "prompt": "90-degree rotated side view matching the reference tree/foliage/rock's exact canopy clusters, trunk lean, root grounding and color palette 1:1, neutral studio background, no text",
        },
        {
            "key": "back_180",
            "label": "背面 180° 轮廓",
            "prompt": "180-degree opposite rear view matching the reference foliage/rock's exact volume and branching density with zero flat card look 1:1, neutral studio background, no text",
        },
        {
            "key": "top_canopy",
            "label": "俯视冠幅图",
            "prompt": "top-down overhead view showing natural asymmetric canopy/rock footprint and layered clusters matching the reference 1:1, neutral studio background, no text",
        },
    ],
    "map_level": [
        {
            "key": "hero_front",
            "label": "主英雄视角（出生点首屏）",
            "prompt": "wide 16:9 game environment concept art from player spawn hero sightline, clear foreground framing, midground landmark and background vista, coherent lighting and elevation tiers, no text",
        },
        {
            "key": "top_overview",
            "label": "45° 高空鸟瞰布局",
            "prompt": "45-degree aerial isometric overview of the exact same game level as the reference image, clearly showing road topology, river/terrain layout, landmark positions, forest clusters and elevation zones with 100% consistent lighting and palette, no text",
        },
        {
            "key": "side_flank",
            "label": "侧翼纵深与高低差视角",
            "prompt": "side flank wide view of the exact same game environment as the reference image, clearly revealing terrain elevation drops, cliff terraces, bridge/multi-level vertical clearance and architectural thickness with identical atmosphere and palette, no text",
        },
        {
            "key": "back_reverse",
            "label": "反向回望视角",
            "prompt": "reverse look-back view from the main landmark looking back toward the entrance/spawn of the exact same game level as the reference image, complete terrain and rear architecture with zero empty void and identical lighting, no text",
        },
    ],
    "ui_hud": [
        {
            "key": "desktop_main",
            "label": "桌面端 UI 视觉稿",
            "prompt": "clean modern game HUD and UI layout mockup on 16:9 dark translucent game viewport, clear visual hierarchy, high readability typography, cohesive accent color tokens, no gibberish text",
        },
        {
            "key": "mobile_landscape",
            "label": "移动端横屏适配稿",
            "prompt": "mobile landscape responsive version of the exact same game UI mockup, large thumb-friendly touch buttons on corners, safe-area inset margins, matching color theme and icons 1:1",
        },
    ],
}


def get_multiview_template(domain: str, sub_track: str = "") -> tuple[str, list[dict[str, str]]]:
    """Return (template_key, angles_list) for the active domain & sub_track."""
    dom = (domain or "").strip().lower()
    sub = (sub_track or "").strip().lower()
    if dom == "character_outfit":
        key = "creature_monster" if sub == "creature_monster" else "humanoid_outfit"
        return key, list(MULTIVIEW_TEMPLATES[key])
    if dom == "scene_prop_foliage":
        key = "foliage_organic" if sub == "foliage_organic" else "hard_surface"
        return key, list(MULTIVIEW_TEMPLATES[key])
    if dom == "map_level":
        return "map_level", list(MULTIVIEW_TEMPLATES["map_level"])
    if dom == "ui_hud":
        return "ui_hud", list(MULTIVIEW_TEMPLATES["ui_hud"])
    return "hard_surface", list(MULTIVIEW_TEMPLATES["hard_surface"])


# ---------------------------------------------------------------------------
# 2. Explicit Concept Art Intent vs Minor Local Tweak Detection
# ---------------------------------------------------------------------------
_EXPLICIT_CONCEPT_GEN_RE = re.compile(
    r"(生成|画|重画|先画|出|重出|先出|做一个|做一张|来一张|设计一张|补出|扩出|扩图|扩展).{0,14}(效果图|概念图|原画|参考图|三视图|四视图|多角度|多视角|设定图|视觉稿|鸟瞰图|俯视图|侧视图|背面图|turnaround|concept\s*art)",
    re.IGNORECASE,
)
_EXPLICIT_EXPAND_ANGLES_RE = re.compile(
    r"(其他角度|其它角度|多角度|多视角|三视图|四视图|补出.{0,8}(视角|角度|俯视|鸟瞰|侧面|背面)|扩出.{0,8}(视角|角度)|turnaround|multi.?view)",
    re.IGNORECASE,
)
_MINOR_LOCAL_TWEAK_RE = re.compile(
    r"^(把|将|给)?(这个|那个|当前|选中)?[^\n]{0,18}(调暗|调亮|改色|改颜色|变红|变蓝|变绿|变大|变小|放大|缩小|左移|右移|上移|下移|往前|往后|旋转|删掉|删除|隐藏|显示|贴地|微调|修一下|改一下)",
    re.IGNORECASE,
)
_NEW_BUILD_VERBS_RE = re.compile(
    r"(从零|新建|制作|做一个|做一座|做一把|做一棵|做一只|做一套|建一个|建一座|搭建|精雕|建模|打造|设计|生成)",
    re.IGNORECASE,
)


def detect_concept_art_intent(user_text: str) -> dict[str, bool]:
    """Detect whether the user explicitly requests concept art generation or multi-angle expansion."""
    txt = (user_text or "").strip()
    wants_gen = bool(_EXPLICIT_CONCEPT_GEN_RE.search(txt))
    wants_expand = bool(_EXPLICIT_EXPAND_ANGLES_RE.search(txt)) and bool(
        re.search(r"(生成|画|出|补|扩|给|来|做|转|参考|根据)", txt)
    )
    minor_tweak = bool(_MINOR_LOCAL_TWEAK_RE.search(txt)) and not wants_gen and not wants_expand and not _NEW_BUILD_VERBS_RE.search(txt)
    return {
        "wantsConceptArt": wants_gen or wants_expand,
        "wantsAngleExpand": wants_expand,
        "isMinorLocalTweak": minor_tweak,
    }


# ---------------------------------------------------------------------------
# 3. 4-Tier Automatic Reference Discovery Radar (No Drag-to-Chat Required!)
# ---------------------------------------------------------------------------
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
_PBR_OR_ARTIFACT_NOISE_RE = re.compile(
    r"(^|[_\-.])(albedo|basecolor|base_color|color_map|normal|norm|nrm|roughness|rough|metalness|metallic|metal|orm|ao|ambient|emissive|height|heightmap|height_map|elevation_map|bump|opacity|alpha|mask|splat|compare|comparison|inspect|inspection|motion|playtest\d*|screenshot\d*|capture\d*|verify|annotated|crop|uv|baked|contour|depth|strip|turntable|render_v\d+|preview_v\d+)([_\-.]|$)",
    re.IGNORECASE,
)
_ANGLE_SUFFIX_RE = re.compile(
    r"[_\-\s]*(hero_?front|hero_?34|top_?overview|top_?45|top_?canopy|side_?flank|side_?profile|side_?elevation|side_?90|back_?reverse|back_?top|back_?180|front_?elevation|front|side|left|right|back|rear|top|overview|aerial|closeup|multiview_?sheet|sheet|正面|侧面|背面|俯视|鸟瞰|主视角|回望|三视图|四视图)$",
    re.IGNORECASE,
)
_STOP_WORDS = frozenset(
    {
        "开始", "制作", "建模", "模型", "场景", "地图", "关卡", "角色", "人物", "怪物", "部件",
        "效果图", "概念图", "参考图", "图片", "一下", "一个", "一张", "一座", "一把", "一棵", "一只",
        "帮我", "给我", "请把", "按照", "根据", "这个", "那个", "现在", "继续", "精雕", "搭建",
        "优化", "修改", "调整", "设计", "制作", "生成", "实机", "视角", "角度", "多角度", "工作流",
        "make", "build", "create", "model", "scene", "map", "asset", "prop", "image", "concept",
        "art", "ref", "reference", "view", "angle", "with", "from", "the", "and", "for", "this",
    }
)


def _extract_target_tokens(text: str) -> list[str]:
    """Extract distinctive English words and Chinese noun chunks (2-4 chars) for asset matching."""
    txt = (text or "").strip().lower()
    if not txt:
        return []
    tokens: list[str] = []
    # English / alphanumeric words >= 2 chars
    for m in re.findall(r"[a-z][a-z0-9]{1,24}", txt):
        if m not in _STOP_WORDS and m not in tokens:
            tokens.append(m)
    # Chinese segments -> full segment + overlapping 2-3 char bigrams/trigrams
    for seg in re.findall(r"[\u4e00-\u9fff]{2,}", txt):
        if seg not in _STOP_WORDS and len(seg) <= 6 and seg not in tokens:
            tokens.append(seg)
        for n in (2, 3):
            if len(seg) >= n:
                for i in range(0, len(seg) - n + 1):
                    sub = seg[i : i + n]
                    if sub not in _STOP_WORDS and sub not in tokens:
                        tokens.append(sub)
    return tokens[:36]


def _normalize_group_stem(path_or_name: str) -> str:
    stem = Path(path_or_name).stem.lower()
    stem = _ANGLE_SUFFIX_RE.sub("", stem).strip("_- .")
    return stem or Path(path_or_name).stem.lower()


def _detect_angle_tag(name_or_title: str) -> str:
    low = (name_or_title or "").lower()
    checks = (
        ("sheet", ("multiview", "turnaround", "4views", "4_views", "4view", "sheet", "三视图", "四视图", "四视角", "汇总板", "总览板")),
        ("top_overview", ("top_overview", "overview", "top_45", "top_canopy", "aerial", "鸟瞰", "俯视", "顶视")),
        ("side_flank", ("side_flank", "side_profile", "side_elevation", "side_90", "side", "侧面", "侧翼", "侧视", "侧立面")),
        ("back_reverse", ("back_reverse", "back_top", "back_180", "back", "rear", "背面", "回望", "后视")),
        ("front", ("front_elevation", "front", "正面", "正立面")),
        ("hero_34", ("hero_front", "hero_34", "hero", "主视角", "3/4", "英雄")),
    )
    for tag, hints in checks:
        if any(h in low for h in hints):
            return tag
    return "primary"


_STUDIO_CAPTURE_TITLE_RE = re.compile(
    r"(playtest|实机快照|实机截图|实机联拍|多视角联拍|全板块多视角|四视角联拍|玩法验证|动作预览|棚拍四视图)",
    re.IGNORECASE,
)


def _is_noise_image(path: Path) -> bool:
    name = path.name.lower()
    if _PBR_OR_ARTIFACT_NOISE_RE.search(name):
        return True
    parts_low = [p.lower() for p in path.parts]
    if any(p in ("inspections", "picks", "proof", "textures", "maps", "pbr", "node_modules", ".git", "dist", "dist_local") for p in parts_low):
        return True
    return False


def _is_noise_image_ref(path: Path, source_path: str = "", title: str = "") -> bool:
    """Noise filter aware of original project sourcePath and snapshot title (prevents playtest screenshots masquerading as concept art)."""
    if _is_noise_image(path):
        return True
    src_clean = (source_path or "").strip()
    if src_clean:
        try:
            if _is_noise_image(Path(src_clean)):
                return True
        except Exception:
            pass
    if title and _STUDIO_CAPTURE_TITLE_RE.search(title):
        return True
    return False


def _score_candidate(
    *,
    haystack: str,
    target_tokens: list[str],
    domain: str,
    is_concept_dir: bool = False,
    is_canvas_concept: bool = False,
    recency_rank: int = 0,
) -> float:
    low = haystack.lower()
    score = 0.0
    matched_tokens = 0
    for tok in target_tokens:
        if tok in low:
            matched_tokens += 1
            score += 3.2 if len(tok) >= 3 else 2.2
    if is_canvas_concept:
        score += 1.4
    if is_concept_dir:
        score += 1.2
    if any(k in low for k in ("concept", "concept_ref", "效果图", "概念图", "设定图", "4views", "multiview")):
        score += 0.8
    # Mild domain cue alignment
    if domain == "map_level" and any(k in low for k in ("map", "level", "island", "world", "terrain", "地图", "关卡", "全图", "场景", "岛")):
        score += 1.5
    elif domain == "character_outfit" and any(k in low for k in ("char", "knight", "boss", "hero", "enemy", "monster", "dragon", "角色", "人物", "骑士", "怪物", "头盔", "盔甲")):
        score += 1.5
    elif domain == "scene_prop_foliage" and any(k in low for k in ("prop", "bridge", "tower", "house", "tree", "rock", "weapon", "sword", "建筑", "石桥", "塔", "树", "石", "道具", "武器")):
        score += 1.5
    elif domain == "ui_hud" and any(k in low for k in ("ui", "hud", "menu", "shop", "界面", "菜单")):
        score += 1.5
    # Slight recency tie-breaker (max +0.6)
    score += max(0.0, 0.6 - recency_rank * 0.05)
    # Require token match if target_tokens exist and domain is single-asset modeling
    if domain in ("character_outfit", "scene_prop_foliage") and target_tokens and matched_tokens == 0:
        score *= 0.35
    return round(score, 3)


def _is_skipped_scan_dir(name: str) -> bool:
    low = (name or "").lower()
    if low in (
        ".git", "node_modules", "__pycache__", "dist", "dist_local",
        "inspections", "proof", "picks", "textures", "pbr", "baked", "renders",
        ".venv", "venv", "build", "outputs", "crashes", "fp-browser-manager", ".tmp",
    ):
        return True
    if low.startswith("tmp_") or re.match(r"^202\d-\d{2}-\d{2}", low):
        return True
    return False


def discover_reference_images(
    *,
    db: Any,
    project_id: str,
    project_root: Path,
    user_text: str,
    domain: str,
    picks: list[dict[str, Any]] | None = None,
    mentioned_files: list[str] | None = None,
    map_director_ref: Path | None = None,
    map_director_rel: str = "",
) -> dict[str, Any]:
    """4-Tier Smart Reference Discovery Radar (L1 Explicit -> L2 Canvas -> L3 Project Files -> MapDirector).

    Returns:
      {
        "primaryPath": Path | None,
        "primaryRel": str,
        "sourceTier": "L1_explicit" | "L2_canvas" | "L3_project" | "map_director" | "none",
        "reason": str,
        "multiViewPaths": list[dict[str, Any]],  # [{"path": Path, "rel": str, "angle": str, "label": str}]
        "ambiguousCandidates": list[dict[str, Any]],  # non-empty when 2+ competing groups tie closely
      }
    """
    target_tokens = _extract_target_tokens(user_text)
    root_res = project_root.resolve()
    # Non-visual code/debug/planning domains must not waste disk scans or false-match random map concept art
    # unless the user explicitly attached picks/files or explicitly mentioned visual/reference keywords!
    _NON_VISUAL_DOMAINS = {"debug_qa_opt", "gameplay_system", "design_orchestration"}
    _EXPLICIT_VISUAL_CUE_RE = re.compile(
        r"(效果图|概念图|参考图|原画|视觉稿|设定图|三视图|四视图|多视角|多角度|配色|色调|画风|画面|截图|concept|reference|palette)",
        re.IGNORECASE,
    )
    if (
        domain in _NON_VISUAL_DOMAINS
        and not (picks or [])
        and not (mentioned_files or [])
        and not _EXPLICIT_VISUAL_CUE_RE.search(user_text or "")
    ):
        return {
            "primaryPath": None,
            "primaryRel": "",
            "sourceTier": "none",
            "reason": f"非视觉类任务（{domain}）跳过无关效果图扫描",
            "multiViewPaths": [],
            "ambiguousCandidates": [],
        }

    def _rel_display(p: Path) -> str:
        try:
            return p.resolve().relative_to(root_res).as_posix()
        except Exception:
            return p.name

    # ---- L1: Explicit turn picks or @-mentioned / uploaded image files ----
    l1_items: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    for p in picks or []:
        anchor = p.get("anchor") or {}
        snap = db.get_snapshot(str(p.get("snapshot_id") or "")) if (db and p.get("snapshot_id")) else None
        snap_src = str((snap or {}).get("source") or "").lower()
        anc_kind = str(anchor.get("kind") or "").lower()
        if snap_src in ("render_2d", "concept_art", "reference", "upload") or anc_kind in ("render_2d", "concept_art", "image_2d"):
            box = anchor.get("box") or p.get("box")
            narrow_crop = False
            if isinstance(box, list) and len(box) == 4:
                try:
                    area = abs(float(box[2]) - float(box[0])) * abs(float(box[3]) - float(box[1]))
                    narrow_crop = 0.01 < area < 0.65
                except Exception:
                    narrow_crop = False
            crop_p = Path(p["crop_path"]) if p.get("crop_path") else None
            full_p = Path(snap["image_path"]) if (snap and snap.get("image_path")) else None
            chosen = crop_p if (narrow_crop and crop_p and crop_p.is_file()) else (full_p if (full_p and full_p.is_file()) else crop_p)
            if chosen and chosen.is_file():
                key = str(chosen.resolve())
                if key not in seen_paths:
                    seen_paths.add(key)
                    lbl = str(((snap or {}).get("title") or ((snap or {}).get("meta") or {}).get("sourcePath") or chosen.name))
                    l1_items.append(
                        {
                            "path": chosen,
                            "rel": str(((snap or {}).get("meta") or {}).get("sourcePath") or _rel_display(chosen)),
                            "angle": _detect_angle_tag(lbl + " " + chosen.name),
                            "label": lbl,
                            "group": _normalize_group_stem(chosen.name),
                        }
                    )

    for rel in (mentioned_files or [])[:10]:
        try:
            cand = (root_res / rel).resolve()
            if (cand == root_res or root_res in cand.parents) and cand.is_file() and cand.suffix.lower() in _IMAGE_EXTS:
                key = str(cand.resolve())
                if key not in seen_paths:
                    seen_paths.add(key)
                    l1_items.append(
                        {
                            "path": cand,
                            "rel": _rel_display(cand),
                            "angle": _detect_angle_tag(cand.name),
                            "label": cand.name,
                            "group": _normalize_group_stem(cand.name),
                        }
                    )
        except Exception:
            continue

    if l1_items:
        primary = l1_items[0]
        # Also pull sibling angle files from the same folder if user dragged 1 angle of a multi-angle set
        parent_dir = primary["path"].parent
        grp = primary["group"]
        if parent_dir.is_dir() and grp and len(grp) >= 2:
            try:
                for sib in sorted(parent_dir.iterdir()):
                    if sib.is_file() and sib.suffix.lower() in _IMAGE_EXTS and not _is_noise_image(sib):
                        if _normalize_group_stem(sib.name) == grp:
                            skey = str(sib.resolve())
                            if skey not in seen_paths:
                                seen_paths.add(skey)
                                l1_items.append(
                                    {
                                        "path": sib,
                                        "rel": _rel_display(sib),
                                        "angle": _detect_angle_tag(sib.name),
                                        "label": sib.name,
                                        "group": grp,
                                    }
                                )
            except OSError:
                pass
        return {
            "primaryPath": primary["path"],
            "primaryRel": primary["rel"],
            "sourceTier": "L1_explicit",
            "reason": f"使用本轮显式附带/选中的效果图：{primary['rel']}" + (f"（含同组 {len(l1_items)} 个角度）" if len(l1_items) > 1 else ""),
            "multiViewPaths": l1_items[:6],
            "ambiguousCandidates": [],
        }

    # ---- Collect L2 (Infinite Canvas Snapshots) & L3 (Project Directory Files) ----
    candidates: list[dict[str, Any]] = []
    seen_resolved: set[str] = set()

    # L2: Canvas snapshots
    if db is not None and hasattr(db, "list_snapshots"):
        try:
            snaps = db.list_snapshots(project_id, limit=60) or []
        except Exception:
            snaps = []
        for idx, sn in enumerate(snaps):
            src = str(sn.get("source") or "").lower()
            meta = sn.get("meta") if isinstance(sn.get("meta"), dict) else {}
            if src not in ("concept_art", "render_2d", "upload", "reference"):
                continue
            if meta.get("isolation") or meta.get("motion") or meta.get("gameplayVerify"):
                continue
            ip = Path(str(sn.get("image_path") or ""))
            if not ip.is_file() or ip.suffix.lower() not in _IMAGE_EXTS:
                continue
            ca_meta = meta.get("conceptArt") if isinstance(meta.get("conceptArt"), dict) else {}
            title = str(sn.get("title") or ip.name)
            src_path = str(meta.get("sourcePath") or _rel_display(ip))
            if _is_noise_image_ref(ip, source_path=src_path, title=title):
                continue
            rkey = str(ip.resolve())
            if rkey in seen_resolved:
                continue
            seen_resolved.add(rkey)
            subject = str(ca_meta.get("subject") or "")
            group_id = str(ca_meta.get("groupId") or _normalize_group_stem(src_path or title))
            tags = " ".join(str(t) for t in (meta.get("tags") or []))
            haystack = f"{title} {src_path} {subject} {tags} {ip.name}"
            sc = _score_candidate(
                haystack=haystack,
                target_tokens=target_tokens,
                domain=domain,
                is_canvas_concept=True,
                recency_rank=idx,
            )
            candidates.append(
                {
                    "path": ip,
                    "rel": src_path,
                    "title": title,
                    "angle": str(ca_meta.get("angle") or _detect_angle_tag(title + " " + src_path)),
                    "group": group_id,
                    "tier": "L2_canvas",
                    "score": sc,
                    "snapshotId": sn.get("id") or "",
                }
            )

    # L3: Project directory scan (concept/design/reference/assets + root)
    scan_dirs: list[tuple[Path, int, bool]] = [
        (root_res / "docs" / "design", 3, True),
        (root_res / "references", 2, True),
        (root_res / "reference", 2, True),
        (root_res / "concept", 2, True),
        (root_res / "concepts", 2, True),
        (root_res / "art", 2, True),
        (root_res / "assets", 2, False),
        (root_res, 0, False),
    ]

    def _walk_limited(base: Path, max_depth: int, is_concept_dir: bool) -> None:
        if not base.is_dir():
            return
        stack: list[tuple[Path, int]] = [(base, 0)]
        visited = 0
        while stack and visited < 160:
            cur, depth = stack.pop()
            try:
                entries = sorted(cur.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for entry in entries:
                visited += 1
                if visited >= 160:
                    return
                if entry.is_dir():
                    if depth < max_depth and not _is_skipped_scan_dir(entry.name):
                        stack.append((entry, depth + 1))
                elif entry.is_file() and entry.suffix.lower() in _IMAGE_EXTS:
                    if _is_noise_image(entry):
                        continue
                    rkey = str(entry.resolve())
                    if rkey in seen_resolved:
                        continue
                    seen_resolved.add(rkey)
                    rel_p = _rel_display(entry)
                    sc = _score_candidate(
                        haystack=rel_p,
                        target_tokens=target_tokens,
                        domain=domain,
                        is_concept_dir=is_concept_dir,
                        recency_rank=4,
                    )
                    candidates.append(
                        {
                            "path": entry,
                            "rel": rel_p,
                            "title": entry.stem,
                            "angle": _detect_angle_tag(entry.name),
                            "group": _normalize_group_stem(entry.name),
                            "tier": "L3_project",
                            "score": sc,
                            "snapshotId": "",
                        }
                    )

    if root_res.is_dir():
        for dpath, md, is_cd in scan_dirs:
            _walk_limited(dpath, md, is_cd)

    # Group candidates by multi-angle stem/groupId
    grouped: dict[str, list[dict[str, Any]]] = {}
    for c in candidates:
        grouped.setdefault(c["group"], []).append(c)

    group_scores: list[tuple[float, str, list[dict[str, Any]]]] = []
    for grp, members in grouped.items():
        members.sort(key=lambda m: (0 if m["angle"] in ("hero_34", "primary", "front") else 1, -m["score"]))
        best_sc = max(m["score"] for m in members)
        # Multi-angle set bonus
        if len(members) >= 2:
            best_sc = round(best_sc + 0.4, 3)
        group_scores.append((best_sc, grp, members))
    group_scores.sort(key=lambda item: item[0], reverse=True)

    # Minimum match threshold: stricter for single-asset modeling and non-visual domains so unrelated art never matches!
    if domain in ("character_outfit", "scene_prop_foliage"):
        min_score = 3.2
    elif domain in ("debug_qa_opt", "gameplay_system", "design_orchestration"):
        min_score = 3.6
    else:
        min_score = 2.4
    if group_scores and group_scores[0][0] >= min_score:
        top_sc, top_grp, top_members = group_scores[0]
        # Detect genuine ambiguity among competing top groups
        ambiguous: list[dict[str, Any]] = []
        if len(group_scores) >= 2 and (top_sc - group_scores[1][0]) <= 0.45 and group_scores[1][0] >= min_score:
            for sc_g, grp_g, mems_g in group_scores[:3]:
                if top_sc - sc_g <= 0.45:
                    m0 = mems_g[0]
                    ambiguous.append(
                        {
                            "path": str(m0["path"]),
                            "rel": m0["rel"],
                            "title": m0["title"],
                            "angleCount": len(mems_g),
                            "score": sc_g,
                        }
                    )
        primary = top_members[0]
        mv_list = [
            {
                "path": m["path"],
                "rel": m["rel"],
                "angle": m["angle"],
                "label": m["title"],
                "group": top_grp,
            }
            for m in top_members[:6]
        ]
        tier_label = "无限画布" if primary["tier"] == "L2_canvas" else "项目文件"
        return {
            "primaryPath": primary["path"],
            "primaryRel": primary["rel"],
            "sourceTier": primary["tier"],
            "reason": (
                f"已从{tier_label}自动命中效果图：`{primary['rel']}`"
                + (f"（自动打包同组 {len(mv_list)} 个视角）" if len(mv_list) > 1 else "")
            ),
            "multiViewPaths": mv_list,
            "ambiguousCandidates": ambiguous,
        }

    # ---- MapDirector fallback (ONLY for map_level or explicit token match!) ----
    if map_director_ref and map_director_ref.is_file():
        allow_director = domain == "map_level"
        if not allow_director and target_tokens:
            hay = f"{map_director_rel} {map_director_ref.name}".lower()
            allow_director = any(t in hay for t in target_tokens)
        if allow_director:
            rel_s = map_director_rel or _rel_display(map_director_ref)
            return {
                "primaryPath": map_director_ref,
                "primaryRel": rel_s,
                "sourceTier": "map_director",
                "reason": f"使用项目已锁定的地图主效果图：`{rel_s}`",
                "multiViewPaths": [
                    {
                        "path": map_director_ref,
                        "rel": rel_s,
                        "angle": _detect_angle_tag(rel_s),
                        "label": map_director_ref.stem,
                        "group": _normalize_group_stem(rel_s),
                    }
                ],
                "ambiguousCandidates": [],
            }

    return {
        "primaryPath": None,
        "primaryRel": "",
        "sourceTier": "none",
        "reason": "未在对话、画布或项目目录中检索到匹配的效果图",
        "multiViewPaths": [],
        "ambiguousCandidates": [],
    }


# ---------------------------------------------------------------------------
# 4. Multi-View 2x2 Concept Sheet Compositor & Elevation/Depth Visual Helper
# ---------------------------------------------------------------------------
def render_multiview_concept_sheet(
    views: list[tuple[str, Path]],
    out_path: Path,
    *,
    title: str = "MULTI-VIEW CONCEPT SHEET",
    subtitle: str = "",
) -> Path:
    """Composite 2-4 concept art angle images into a crisp 2x2 studio sheet PNG."""
    valid: list[tuple[str, Image.Image]] = []
    for label, p in views[:4]:
        if p and p.is_file():
            try:
                with Image.open(p) as im:
                    valid.append((label, im.convert("RGB").copy()))
            except Exception:
                continue
    if not valid:
        raise ValueError("No valid concept angle images to composite.")

    cols = 2 if len(valid) >= 2 else 1
    rows = 2 if len(valid) >= 3 else 1
    cell_w, cell_h = 640, 480
    header_h = 56
    pad = 12
    canvas_w = cols * cell_w + (cols + 1) * pad
    canvas_h = header_h + rows * cell_h + (rows + 1) * pad
    sheet = Image.new("RGB", (canvas_w, canvas_h), (18, 22, 30))
    draw = ImageDraw.Draw(sheet)

    draw.rectangle([0, 0, canvas_w, header_h], fill=(24, 30, 42))
    draw.text((16, 10), title[:72], fill=(240, 245, 255))
    if subtitle:
        draw.text((16, 32), subtitle[:96], fill=(160, 176, 200))

    for idx, (label, img) in enumerate(valid):
        r = idx // cols
        c = idx % cols
        x0 = pad + c * (cell_w + pad)
        y0 = header_h + pad + r * (cell_h + pad)
        # Aspect-preserving fit inside cell
        iw, ih = img.size
        scale = min(cell_w / max(1, iw), (cell_h - 26) / max(1, ih))
        nw, nh = max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))
        resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
        draw.rectangle([x0, y0, x0 + cell_w, y0 + cell_h], fill=(28, 34, 46), outline=(54, 66, 86))
        draw.rectangle([x0, y0, x0 + cell_w, y0 + 26], fill=(34, 42, 58))
        draw.text((x0 + 10, y0 + 6), f"{idx + 1}. {label}"[:48], fill=(224, 236, 255))
        ox = x0 + (cell_w - nw) // 2
        oy = y0 + 26 + ((cell_h - 26) - nh) // 2
        sheet.paste(resized, (ox, oy))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG")
    return out_path


def analyze_reference_elevation_and_depth(
    image_path: Path,
    out_depth_path: Path | None = None,
) -> dict[str, Any]:
    """Produce a lightweight 2D depth/elevation visual cue map (optional local ONNX Depth Anything V2 + PIL fallback)."""
    if not image_path or not image_path.is_file():
        return {"ok": False, "error": "reference image missing"}

    with Image.open(image_path) as im:
        rgb_img = im.convert("RGB")
        w, h = rgb_img.size
        small = rgb_img.resize((256, 144), Image.Resampling.BILINEAR)
        arr = np.asarray(small, dtype=np.float32)

    # Try optional local ONNX Depth Anything V2 Small if user installed it under APP_DATA_DIR/models
    depth_map: np.ndarray | None = None
    engine = "pil_vertical_depth_proxy"
    onnx_candidates = [
        APP_DATA_DIR / "models" / "depth_anything_v2_vits.onnx",
        APP_DATA_DIR / "models" / "depth_anything_v2_small.onnx",
    ]
    onnx_model = next((p for p in onnx_candidates if p.is_file()), None)
    if onnx_model is not None:
        try:
            import onnxruntime as ort  # type: ignore

            sess = ort.InferenceSession(str(onnx_model), providers=["CPUExecutionProvider"])
            inp_name = sess.get_inputs()[0].name
            inp_im = rgb_img.resize((518, 518), Image.Resampling.BILINEAR)
            x = np.asarray(inp_im, dtype=np.float32) / 255.0
            mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
            std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
            x = ((x - mean) / std).transpose(2, 0, 1)[None, ...]
            pred = sess.run(None, {inp_name: x})[0]
            d = np.squeeze(pred).astype(np.float32)
            d = (d - d.min()) / max(1e-6, float(d.max() - d.min()))
            depth_map = np.asarray(
                Image.fromarray((d * 255).astype(np.uint8)).resize((256, 144), Image.Resampling.BILINEAR),
                dtype=np.float32,
            ) / 255.0
            engine = "onnx_depth_anything_v2"
        except Exception:
            depth_map = None

    # Deterministic fast fallback: vertical horizon + local contrast/saturation depth proxy
    lum = 0.2126 * arr[..., 0] + 0.7152 * arr[..., 1] + 0.0722 * arr[..., 2]
    row_grad = np.abs(np.diff(lum, axis=0)).mean(axis=1)
    # Horizon usually sits between 20% and 62% from top with peak vertical edge transition
    h_lo, h_hi = int(144 * 0.20), int(144 * 0.62)
    horizon_row = h_lo + int(np.argmax(row_grad[h_lo:h_hi])) if h_hi > h_lo else 56
    horizon_ratio = round(horizon_row / 144.0, 3)

    if depth_map is None:
        yy = np.linspace(0.0, 1.0, 144, dtype=np.float32)[:, None]
        edge = np.asarray(small.convert("L").filter(ImageFilter.FIND_EDGES), dtype=np.float32) / 255.0
        mx = arr.max(axis=-1)
        mn = arr.min(axis=-1)
        sat = np.where(mx > 1.0, (mx - mn) / np.maximum(mx, 1.0), 0.0)
        raw_d = 0.62 * yy + 0.22 * sat + 0.16 * edge
        depth_map = np.clip((raw_d - raw_d.min()) / max(1e-6, float(raw_d.max() - raw_d.min())), 0.0, 1.0)

    # 3 vertical elevation bands (upper sky/peaks, middle landmarks/terraces, lower foreground/water)
    b1 = int(144 * 0.33)
    b2 = int(144 * 0.67)
    tiers = {
        "upperBandMeanDepth": round(float(depth_map[:b1].mean()), 3),
        "midBandMeanDepth": round(float(depth_map[b1:b2].mean()), 3),
        "lowerBandMeanDepth": round(float(depth_map[b2:].mean()), 3),
        "horizonRatioFromTop": horizon_ratio,
        "verticalReliefIndex": round(float(np.std(depth_map[b1:b2])), 3),
    }

    saved_path = ""
    if out_depth_path is not None:
        # Render warm-near / cool-far turbo-style false-color heatmap
        d8 = np.clip(depth_map, 0.0, 1.0)
        r_ch = np.clip(255.0 * np.minimum(1.0, np.maximum(0.0, 1.8 * d8 - 0.3)), 0, 255).astype(np.uint8)
        g_ch = np.clip(255.0 * (1.0 - np.abs(2.0 * d8 - 1.0)), 0, 255).astype(np.uint8)
        b_ch = np.clip(255.0 * np.minimum(1.0, np.maximum(0.0, 1.6 * (1.0 - d8) - 0.15)), 0, 255).astype(np.uint8)
        heat = Image.fromarray(np.stack([r_ch, g_ch, b_ch], axis=-1), mode="RGB").resize((512, 288), Image.Resampling.BILINEAR)
        draw = ImageDraw.Draw(heat)
        hy = int(round(horizon_ratio * 288))
        draw.line([(0, hy), (512, hy)], fill=(255, 255, 255), width=2)
        draw.text((8, 6), f"DEPTH/ELEVATION ({engine}) | Horizon={int(horizon_ratio * 100)}%", fill=(255, 255, 255))
        out_depth_path.parent.mkdir(parents=True, exist_ok=True)
        heat.save(out_depth_path, format="PNG")
        saved_path = str(out_depth_path)

    return {
        "ok": True,
        "engine": engine,
        "imageSize": [w, h],
        "tiers": tiers,
        "depthMapPath": saved_path,
    }


# ---------------------------------------------------------------------------
# 5. Native Model Image Generation & Multi-Angle Expansion
# ---------------------------------------------------------------------------
def _pick_image_gen_channel(
    engine_cfg: dict[str, Any],
    *,
    active_provider: str = "",
    active_model: str = "",
) -> dict[str, Any] | None:
    """Resolve the best available native image-generation channel from existing user config."""
    prov = (active_provider or engine_cfg.get("provider") or "").strip()
    mdl = (active_model or engine_cfg.get("model") or "").strip()

    def _is_gemini_image_model(name: str) -> bool:
        low = (name or "").lower()
        return ("image" in low) or ("imagen" in low) or ("flash-exp" in low)

    def _gemini_channel(keys: list[str], base_url: str, preferred_model: str) -> dict[str, Any]:
        cands: list[str] = []
        if preferred_model and _is_gemini_image_model(preferred_model):
            cands.append(preferred_model)
        for fb in ("gemini-2.5-flash-image", "gemini-2.0-flash-exp-image-generation", "gemini-3-pro-image-preview"):
            if fb not in cands:
                cands.append(fb)
        return {
            "protocol": "gemini_native",
            "apiKeys": [k for k in keys if str(k).strip()],
            "baseUrl": (base_url or "https://generativelanguage.googleapis.com").rstrip("/"),
            "models": cands,
        }

    # 1) Prefer active provider if it's Gemini / OpenAI / CC Switch / Custom
    if prov == "gemini_api" and (engine_cfg.get("geminiApiKeys") or []):
        return _gemini_channel(engine_cfg.get("geminiApiKeys") or [], engine_cfg.get("geminiBaseUrl") or "", mdl)

    if prov.startswith("ccswitch:"):
        ccp = resolve_cc_switch_provider(prov, str(engine_cfg.get("ccSwitchDbPath") or ""))
        if ccp:
            proto = str(ccp.get("protocol") or "openai").lower()
            if proto == "gemini" and ccp.get("apiKey"):
                return _gemini_channel([ccp["apiKey"]], str(ccp.get("baseUrl") or ""), mdl)
            if proto in ("openai", "openai_responses") and ccp.get("apiKey"):
                return {
                    "protocol": "openai_images",
                    "apiKey": str(ccp["apiKey"]),
                    "baseUrl": str(ccp.get("baseUrl") or "https://api.openai.com/v1").rstrip("/"),
                    "model": "gpt-image-1",
                }

    if prov.startswith("custom:"):
        cid = prov.split(":", 1)[1]
        cp = next((p for p in (engine_cfg.get("customProviders") or []) if p.get("id") == cid and p.get("enabled", True)), None)
        if cp and cp.get("apiKey"):
            proto = str(cp.get("protocol") or "openai").lower()
            if proto == "gemini":
                keys = [k.strip() for k in str(cp.get("apiKey") or "").replace("\n", ",").split(",") if k.strip()]
                return _gemini_channel(keys, str(cp.get("baseUrl") or ""), mdl)
            if proto in ("openai", "openai_responses"):
                return {
                    "protocol": "openai_images",
                    "apiKey": str(cp.get("apiKey") or ""),
                    "baseUrl": str(cp.get("baseUrl") or "https://api.openai.com/v1").rstrip("/"),
                    "model": "gpt-image-1",
                }

    if prov == "openai_compat" and engine_cfg.get("openaiApiKey"):
        return {
            "protocol": "openai_images",
            "apiKey": str(engine_cfg["openaiApiKey"]),
            "baseUrl": str(engine_cfg.get("openaiBaseUrl") or "https://api.openai.com/v1").rstrip("/"),
            "model": "gpt-image-1",
        }

    # 2) Fallback to any configured Gemini / OpenAI key in engine_cfg
    if engine_cfg.get("geminiApiKeys"):
        return _gemini_channel(engine_cfg.get("geminiApiKeys") or [], engine_cfg.get("geminiBaseUrl") or "", "")
    if engine_cfg.get("openaiApiKey"):
        return {
            "protocol": "openai_images",
            "apiKey": str(engine_cfg["openaiApiKey"]),
            "baseUrl": str(engine_cfg.get("openaiBaseUrl") or "https://api.openai.com/v1").rstrip("/"),
            "model": "gpt-image-1",
        }
    try:
        for ccp_meta in discover_cc_switch_providers(str(engine_cfg.get("ccSwitchDbPath") or ""), include_secrets=False):
            if str(ccp_meta.get("protocol") or "").lower() == "gemini":
                full_ccp = resolve_cc_switch_provider(f"ccswitch:{ccp_meta['id']}", str(engine_cfg.get("ccSwitchDbPath") or ""))
                if full_ccp and full_ccp.get("apiKey"):
                    return _gemini_channel([full_ccp["apiKey"]], str(full_ccp.get("baseUrl") or ""), "")
    except Exception:
        pass
    return None


async def _call_gemini_native_image(
    channel: dict[str, Any],
    prompt: str,
    *,
    anchor_image: Path | None = None,
) -> tuple[bytes, str]:
    """Call Gemini native multimodal generateContent with responseModalities=['TEXT','IMAGE']."""
    parts: list[dict[str, Any]] = []
    if anchor_image and anchor_image.is_file():
        raw = anchor_image.read_bytes()
        suf = anchor_image.suffix.lower()
        mime = "image/jpeg" if suf in (".jpg", ".jpeg") else "image/webp" if suf == ".webp" else "image/png"
        parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(raw).decode("ascii")}})
        parts.append({"text": "Use the attached reference image as the strict visual anchor for silhouette, architectural/character style, color palette, materials and lighting.\n\n" + prompt})
    else:
        parts.append({"text": prompt})

    body = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
    }
    base = channel["baseUrl"]
    last_err = "Gemini image generation failed"
    async with create_async_http_client(timeout=120.0) as client:
        for model_id in channel["models"]:
            for key in channel["apiKeys"]:
                url = f"{base}/v1beta/models/{model_id}:generateContent"
                try:
                    resp = await client.post(url, params={"key": key}, json=body)
                    if resp.status_code >= 400:
                        last_err = f"HTTP {resp.status_code} ({model_id}): {resp.text[:200]}"
                        continue
                    data = resp.json()
                    for cand in data.get("candidates") or []:
                        for part in (cand.get("content") or {}).get("parts") or []:
                            inline = part.get("inlineData") or part.get("inline_data")
                            if isinstance(inline, dict) and inline.get("data"):
                                img_bytes = base64.b64decode(inline["data"])
                                if len(img_bytes) > 512:
                                    return img_bytes, f"gemini:{model_id}"
                    last_err = f"{model_id} 未返回图像数据"
                except Exception as exc:
                    last_err = format_network_error(exc, url)
                    continue
    raise RuntimeError(last_err)


async def _call_openai_native_image(
    channel: dict[str, Any],
    prompt: str,
) -> tuple[bytes, str]:
    """Call OpenAI-compatible /images/generations endpoint."""
    url = f"{channel['baseUrl']}/images/generations"
    headers = {"Authorization": f"Bearer {channel['apiKey']}", "Content-Type": "application/json"}
    body = {
        "model": channel.get("model") or "gpt-image-1",
        "prompt": prompt,
        "size": "1024x1024",
        "response_format": "b64_json",
    }
    async with create_async_http_client(timeout=120.0) as client:
        resp = await client.post(url, headers=headers, json=body)
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:220]}")
        data = resp.json()
        items = data.get("data") or []
        if items and items[0].get("b64_json"):
            return base64.b64decode(items[0]["b64_json"]), f"openai:{body['model']}"
        if items and items[0].get("url"):
            dl = await client.get(items[0]["url"])
            dl.raise_for_status()
            return dl.content, f"openai:{body['model']}"
    raise RuntimeError("OpenAI image endpoint returned no image data")


async def generate_multiview_concept_art(
    *,
    project_id: str,
    project_root: Path,
    subject: str,
    style_prompt: str = "",
    domain: str = "scene_prop_foliage",
    sub_track: str = "",
    mode: str = "multiview",
    reference_image: Path | None = None,
    angles: list[str] | None = None,
    engine_cfg: dict[str, Any] | None = None,
    active_provider: str = "",
    active_model: str = "",
) -> dict[str, Any]:
    """Generate single or multi-angle consistent concept art (or expand 1 existing image into full angles).

    Automatically saves files into `docs/design/concepts/` + `SNAPSHOTS_DIR/<project_id>/`
    and returns ready-to-persist canvas snapshot payloads!
    """
    cfg = engine_cfg or {}
    tpl_key, tpl_angles = get_multiview_template(domain, sub_track)
    if angles:
        wanted_set = {str(a).strip().lower() for a in angles if str(a).strip()}
        selected_angles = [a for a in tpl_angles if a["key"].lower() in wanted_set]
        if not selected_angles:
            selected_angles = tpl_angles
    elif mode == "single":
        selected_angles = tpl_angles[:1]
    else:
        selected_angles = tpl_angles

    safe_slug = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_\-]+", "_", (subject or "concept").strip()).strip("_")[:40] or "concept"
    group_id = f"concept_{safe_slug}_{uuid.uuid4().hex[:6]}"
    concepts_dir = project_root / "docs" / "design" / "concepts"
    concepts_dir.mkdir(parents=True, exist_ok=True)
    snap_dir = SNAPSHOTS_DIR / project_id
    snap_dir.mkdir(parents=True, exist_ok=True)

    channel = _pick_image_gen_channel(cfg, active_provider=active_provider, active_model=active_model)
    if channel is None:
        is_agy = (active_provider or cfg.get("provider") or "") == "cli_agy"
        target_hint = (concepts_dir / f"{safe_slug}_{selected_angles[0]['key']}.png").relative_to(project_root).as_posix()
        return {
            "ok": False,
            "useCliNativeImageGen": is_agy,
            "templateKey": tpl_key,
            "angles": [{"key": a["key"], "label": a["label"], "suggestedPath": f"docs/design/concepts/{safe_slug}_{a['key']}.png"} for a in selected_angles],
            "targetHint": target_hint,
            "error": (
                "当前使用 Antigravity CLI：请直接调用 CLI 内置生图工具（image-generator / Nano Banana）按上述多视角清单生图并保存到 `docs/design/concepts/` 目录（扩图时把已有效果图传进 ImagePaths 锁风格）；"
                "务必在每个子代理 Prompt 首行写入 `STRICT: Call generate_image ONCE only. Do NOT generate v2/v3`（最多 2 并发防限流），出图后直接交由用户决定选用或修改指定视角。"
                if is_agy
                else "当前模型渠道未检测到生图接口（需 Gemini API / OpenAI Images 或切换至支持原生生图的模型）。请调 `ask_user` 邀请用户拖入效果图或确认规格后直接建模。"
            ),
        }

    anchor: Path | None = reference_image if (reference_image and reference_image.is_file()) else None
    generated_views: list[tuple[str, Path]] = []
    snapshot_payloads: list[dict[str, Any]] = []
    used_model = ""
    errors: list[str] = []

    if anchor is not None:
        generated_views.append(("基准原图", anchor))

    for idx, ang in enumerate(selected_angles):
        # If expanding from existing anchor, skip regenerating the first hero angle if it duplicates anchor
        if anchor is not None and mode == "expand_angles" and idx == 0 and len(selected_angles) > 1:
            continue
        full_prompt = (
            f"Game concept art for: {subject}. "
            f"{(style_prompt.strip() + ' ') if style_prompt.strip() else ''}"
            f"Camera & framing requirement: {ang['prompt']}."
        )
        try:
            if channel["protocol"] == "gemini_native":
                img_bytes, used_model = await _call_gemini_native_image(channel, full_prompt, anchor_image=anchor)
            else:
                img_bytes, used_model = await _call_openai_native_image(channel, full_prompt)

            # Validate & normalize to PNG
            with Image.open(io.BytesIO(img_bytes)) as im:
                rgb = im.convert("RGB")
                out_file = concepts_dir / f"{safe_slug}_{ang['key']}.png"
                rgb.save(out_file, format="PNG")
                w, h = rgb.size

            snap_id = f"snapref_{uuid.uuid4().hex[:10]}"
            snap_img = snap_dir / f"{snap_id}.png"
            shutil.copy2(out_file, snap_img)
            rel_file = out_file.relative_to(project_root).as_posix()

            # Lock the very first generated hero image as anchor for all remaining angles!
            if anchor is None:
                anchor = out_file

            generated_views.append((ang["label"], out_file))
            snapshot_payloads.append(
                {
                    "snapshot_id": snap_id,
                    "source": "concept_art",
                    "title": f"效果图 · {subject[:20]} ({ang['label']})",
                    "image_path": str(snap_img),
                    "project_rel": rel_file,
                    "angle": ang["key"],
                    "angle_label": ang["label"],
                    "meta": {
                        "sourcePath": rel_file,
                        "imageWidth": w,
                        "imageHeight": h,
                        "conceptArt": {
                            "groupId": group_id,
                            "subject": subject,
                            "domain": domain,
                            "templateKey": tpl_key,
                            "angle": ang["key"],
                            "angleLabel": ang["label"],
                            "model": used_model,
                        },
                        "objects": [],
                    },
                    "regions": [],
                }
            )
        except Exception as exc:
            errors.append(f"{ang['label']}: {str(exc)[:140]}")
            if idx == 0 and anchor is None:
                break

    if not snapshot_payloads:
        return {
            "ok": False,
            "error": "; ".join(errors) or "原生生图未能产出图像",
            "templateKey": tpl_key,
        }

    # Composite 2x2 multi-view sheet onto canvas when >= 2 views exist
    sheet_payload: dict[str, Any] | None = None
    sheet_rel = ""
    if len(generated_views) >= 2:
        sheet_out = concepts_dir / f"{safe_slug}_multiview_sheet.png"
        await asyncio.to_thread(
            render_multiview_concept_sheet,
            generated_views[:4],
            sheet_out,
            title=f"MULTI-VIEW CONCEPT: {subject[:36]}",
            subtitle=f"{tpl_key} | {len(generated_views[:4])} synchronized angles | {used_model}",
        )
        sheet_sid = f"snapref_{uuid.uuid4().hex[:10]}"
        sheet_snap = snap_dir / f"{sheet_sid}.png"
        shutil.copy2(sheet_out, sheet_snap)
        sheet_rel = sheet_out.relative_to(project_root).as_posix()
        with Image.open(sheet_out) as sim:
            sw, sh = sim.size
        sheet_payload = {
            "snapshot_id": sheet_sid,
            "source": "concept_art",
            "title": f"多角度效果图总览 · {subject[:20]}",
            "image_path": str(sheet_snap),
            "project_rel": sheet_rel,
            "angle": "sheet",
            "angle_label": "多角度总览",
            "meta": {
                "sourcePath": sheet_rel,
                "imageWidth": sw,
                "imageHeight": sh,
                "conceptArt": {
                    "groupId": group_id,
                    "subject": subject,
                    "domain": domain,
                    "templateKey": tpl_key,
                    "angle": "sheet",
                    "angleLabel": "多角度总览",
                    "model": used_model,
                    "childAngles": [p["angle"] for p in snapshot_payloads],
                },
                "objects": [],
            },
            "regions": [],
        }

    return {
        "ok": True,
        "groupId": group_id,
        "subject": subject,
        "templateKey": tpl_key,
        "model": used_model,
        "primaryPath": str(anchor) if anchor else snapshot_payloads[0]["image_path"],
        "primaryRel": snapshot_payloads[0]["project_rel"],
        "sheetRel": sheet_rel,
        "sheetPayload": sheet_payload,
        "viewPayloads": snapshot_payloads,
        "partialErrors": errors,
    }


_ANGLE_LABEL_ZH = {
    "sheet": "四视角总览板",
    "top_overview": "高空鸟瞰视角",
    "side_flank": "侧翼剖面视角",
    "back_reverse": "背面回望视角",
    "front": "正面视角",
    "hero_34": "主视角",
    "primary": "效果图",
}


def build_disk_concept_art_payloads(
    *,
    project_id: str,
    project_root: Path,
    files: list[Path],
    domain: str = "",
    subject: str = "",
    existing_rels: set[str] | None = None,
    max_items: int = 8,
) -> list[dict[str, Any]]:
    """Convert newly generated on-disk concept/multi-angle images into ready-to-persist canvas snapshot payloads.

    Orders individual views first and any 2x2 / 4-views sheet LAST so the overview sheet becomes
    the primary attached snapshot and sits at the front of the canvas strip.
    """
    if not files:
        return []
    root_res = project_root.resolve()
    snap_dir = SNAPSHOTS_DIR / project_id
    snap_dir.mkdir(parents=True, exist_ok=True)
    already = {str(r).replace("\\", "/").lower() for r in (existing_rels or set()) if r}

    filtered: list[tuple[Path, str, str]] = []
    seen_res: set[str] = set()
    for fp in files:
        try:
            rp = fp.resolve()
            if not rp.is_file() or rp.suffix.lower() not in _IMAGE_EXTS:
                continue
            rkey = str(rp).lower()
            if rkey in seen_res:
                continue
            try:
                rel = rp.relative_to(root_res).as_posix()
            except Exception:
                rel = rp.name
            if rel.lower() in already:
                continue
            angle = _detect_angle_tag(rp.name)
            if angle != "sheet" and _is_noise_image(rp):
                continue
            seen_res.add(rkey)
            filtered.append((rp, rel, angle))
        except OSError:
            continue

    if not filtered:
        return []

    # Keep up to max_items; ensure any sheet is always retained and ordered last (so it becomes latest/primary).
    sheets = [item for item in filtered if item[2] == "sheet"]
    singles = [item for item in filtered if item[2] != "sheet"]
    # Sort singles cleanly by name (e.g., 07_, 08_, 09_), cap before appending sheet(s)
    singles.sort(key=lambda x: x[0].name.lower())
    sheets.sort(key=lambda x: x[0].name.lower())
    cap_singles = max(0, max_items - len(sheets[:2]))
    ordered = singles[:cap_singles] + sheets[:2]

    group_id = f"concept_cli_{uuid.uuid4().hex[:6]}"
    clean_subject = (subject or "").strip()[:24]
    payloads: list[dict[str, Any]] = []
    for rp, rel, angle in ordered:
        try:
            with Image.open(rp) as im:
                w, h = im.size
        except Exception:
            continue
        ext = rp.suffix.lower() if rp.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") else ".png"
        sid = f"snapref_{uuid.uuid4().hex[:10]}"
        snap_img = snap_dir / f"{sid}{ext}"
        try:
            shutil.copy2(rp, snap_img)
        except OSError:
            continue
        angle_zh = _ANGLE_LABEL_ZH.get(angle, "效果图")
        stem_short = rp.stem[:28]
        if angle == "sheet":
            title = f"多角度效果图总览 · {clean_subject or stem_short}"
        else:
            title = f"效果图 · {stem_short} ({angle_zh})"
        payloads.append(
            {
                "snapshot_id": sid,
                "source": "concept_art",
                "title": title,
                "image_path": str(snap_img),
                "project_rel": rel,
                "angle": angle,
                "angle_label": angle_zh,
                "meta": {
                    "sourcePath": rel,
                    "imageWidth": w,
                    "imageHeight": h,
                    "conceptArt": {
                        "groupId": group_id,
                        "subject": clean_subject or stem_short,
                        "domain": domain,
                        "angle": angle,
                        "angleLabel": angle_zh,
                        "origin": "cli_disk_sync",
                    },
                    "objects": [],
                },
                "regions": [],
            }
        )
    return payloads
