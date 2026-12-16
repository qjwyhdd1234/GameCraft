"""Part-by-Part Locked Master Sculpting engine for Dreamcraft Studio.

Implements the battle-tested workflow for high-detail characters, armor, and hero assets:
1. Never rush an entire complex character in one Blender script.
2. Lock Part 1 (Master Anchor, e.g. Head/Helmet) to 1:1 concept-art parity + weathering first.
3. Persist exact seam anchors, bounds, and locked master paths in `assets/src/<asset>/part_manifest.json`.
4. Dynamically split complex stages (e.g. Part 2 -> Part 2A Pauldrons/Gorget + Part 2B Cuirass) whenever quality drops.
5. Render crisp side-by-side comparison sheets (Left: Reference Art [optionally cropped to part] | Right: Part Multi-View)
   for millimeter-level critique before locking each part and moving to the next.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from PIL import Image, ImageDraw, ImageOps


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def sanitize_asset_slug(name: str) -> str:
    raw = re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fff]+", "_", (name or "").strip()).strip("._-")
    return raw[:64] or "hero_asset"


def manifest_path_for(project_root: Path, asset_name: str) -> Path:
    slug = sanitize_asset_slug(asset_name)
    root_res = project_root.resolve()
    target = (root_res / "assets" / "src" / slug / "part_manifest.json").resolve()
    if root_res not in target.parents:
        raise PermissionError(f"Unsafe asset slug: {asset_name!r}")
    return target


def default_parts_for_kind(asset_kind: str = "character") -> list[dict[str, Any]]:
    kind = (asset_kind or "character").strip().lower()
    if kind in ("character", "armor", "creature", "npc", "boss", "humanoid"):
        return [
            {
                "id": "part_1_head",
                "title": "Part 1 · 头部/头盔（主锚件母版）",
                "anchorTo": "",
                "focus": "1:1 死磕头盔/头部轮廓、镂空、面甲弧度、浮雕与战损做旧，达标后锁定为全模型比例与接缝母版。",
            },
            {
                "id": "part_2a_pauldrons_gorget",
                "title": "Part 2A · 肩甲与护颈/护喉",
                "anchorTo": "part_1_head",
                "focus": "直接挂接已锁定的 Part 1 颈环与肩轴坐标，死磕肩甲前包厚重度、拱瓣折角、镶边与护喉 V 尖贴合。",
            },
            {
                "id": "part_2b_cuirass_torso",
                "title": "Part 2B · 胸甲/背甲与腰腹扣带",
                "anchorTo": "part_2a_pauldrons_gorget",
                "focus": "对齐护喉下沿与肩甲接缝，雕琢收腰折面、浮雕纹样、侧腹皮带扣具与实体内衬。",
            },
            {
                "id": "part_3a_arms_hands",
                "title": "Part 3A · 上臂/护肘与臂铠手甲",
                "anchorTo": "part_2a_pauldrons_gorget",
                "focus": "0° 同轴建模 + 关节凸球冠（≥15% 嵌套余量）+ 真实手指/握持形态，严禁圆球手掌。",
            },
            {
                "id": "part_3b_legs_tassets",
                "title": "Part 3B · 腿甲/战靴与独立裙甲",
                "anchorTo": "part_2b_cuirass_torso",
                "focus": "0° 同轴腿部与贴地靴底，侧裙甲独立拆件并留抬腿空间防穿模。",
            },
            {
                "id": "part_4_cloth_weapons",
                "title": "Part 4 · 披风布料（Cloth Sim）与武器/盾牌",
                "anchorTo": "part_2b_cuirass_torso",
                "focus": "披风/战袍走 Blender Cloth Sim 物理垂坠；武器与盾牌严格对齐真实握柄偏移、零浮空重件。",
            },
            {
                "id": "part_final_assembly",
                "title": "终装 · 全件总装、分套 UV 烘焙与深度回读",
                "anchorTo": "part_1_head",
                "focus": "只读汇总全部已锁定母版，按材质大类拆 3–5 套 1024px PBR（先 512px 诊断烘焙再出生产图），执行 qa_check_model(deep_audit=True) 终验。",
            },
        ]
    if kind in ("landmark", "building", "architecture"):
        return [
            {
                "id": "part_1_core_silhouette",
                "title": "Part 1 · 主体塔身/核心构筑（主锚件母版）",
                "anchorTo": "",
                "focus": "先锁定主建筑体量、屋顶剪影、门洞比例（对照 5.5 studs 角色尺度）与石木基底材质。",
            },
            {
                "id": "part_2_roof_facade",
                "title": "Part 2 · 屋檐/窗花/拱门与立面浮雕",
                "anchorTo": "part_1_core_silhouette",
                "focus": "对齐主体外立面坐标，细化倒角、真实镂空窗框、承托托架与屋脊装饰。",
            },
            {
                "id": "part_3_props_weathering",
                "title": "Part 3 · 招牌/灯具/阶梯附着物与做旧",
                "anchorTo": "part_1_core_silhouette",
                "focus": "补齐贴地台阶、悬挑托架、灯笼与边缘磨损/缝隙积灰质感，零悬空浮件。",
            },
            {
                "id": "part_final_assembly",
                "title": "终装 · 全件总装、分套 PBR 烘焙与回读终验",
                "anchorTo": "part_1_core_silhouette",
                "focus": "汇总已锁定母版，执行 qa_check_model(deep_audit=True) 与实机日照/夜景尺度终验。",
            },
        ]
    return [
        {
            "id": "part_1_primary",
            "title": "Part 1 · 核心主结构（主锚件母版）",
            "anchorTo": "",
            "focus": "先将最关键主体轮廓、倒角/曲面与质感 1:1 精修到对齐参考图并锁定。",
        },
        {
            "id": "part_2_secondary",
            "title": "Part 2 · 次级组件/握柄/装饰件",
            "anchorTo": "part_1_primary",
            "focus": "严格贴合主锚件接缝与握持中心，精修浮雕、镶边、扣具与战损细节。",
        },
        {
            "id": "part_final_assembly",
            "title": "终装 · 合并分套烘焙与深度回读终验",
            "anchorTo": "part_1_primary",
            "focus": "汇总锁定部件，先 512px 诊断烘焙再出生产 PBR，跑 qa_check_model(deep_audit=True) 终验。",
        },
    ]


def _normalize_part_entry(raw: dict[str, Any], idx: int) -> dict[str, Any]:
    pid = str(raw.get("id") or f"part_{idx}").strip()
    pid = re.sub(r"[^0-9A-Za-z_\-]+", "_", pid) or f"part_{idx}"
    return {
        "id": pid,
        "title": str(raw.get("title") or pid).strip()[:80],
        "anchorTo": str(raw.get("anchorTo") or raw.get("anchor_to") or "").strip(),
        "focus": str(raw.get("focus") or "").strip()[:320],
        "status": str(raw.get("status") or "pending") if raw.get("status") in ("pending", "sculpting", "review", "locked") else "pending",
        "version": int(raw.get("version") or 0),
        "blendPath": str(raw.get("blendPath") or ""),
        "glbPath": str(raw.get("glbPath") or ""),
        "renderPath": str(raw.get("renderPath") or ""),
        "comparisonPath": str(raw.get("comparisonPath") or ""),
        "seamAnchors": dict(raw.get("seamAnchors") or {}) if isinstance(raw.get("seamAnchors"), dict) else {},
        "dimensions": list(raw.get("dimensions") or []) if isinstance(raw.get("dimensions"), list) else [],
        "tris": int(raw.get("tris") or 0),
        "qaPassed": raw.get("qaPassed"),
        "notes": str(raw.get("notes") or "")[:400],
        "updatedAt": str(raw.get("updatedAt") or ""),
    }


def _save_manifest(path: Path, data: dict[str, Any]) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    data["updatedAt"] = _now_iso()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return data


def init_part_sculpt_plan(
    project_root: Path,
    asset_name: str,
    *,
    asset_kind: str = "character",
    reference_image: str = "",
    target_height: float | None = None,
    palette_notes: str = "",
    custom_parts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Initialize or refresh a part-by-part master-locked sculpting manifest without clobbering locked parts."""
    slug = sanitize_asset_slug(asset_name)
    mpath = manifest_path_for(project_root, slug)
    existing: dict[str, Any] = {}
    if mpath.is_file():
        try:
            loaded = json.loads(mpath.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, ValueError):
            existing = {}

    old_by_id = {
        str(p.get("id")): p
        for p in (existing.get("parts") or [])
        if isinstance(p, dict) and p.get("id")
    }
    raw_parts = custom_parts if (isinstance(custom_parts, list) and custom_parts) else (
        existing.get("parts") if existing.get("parts") else default_parts_for_kind(asset_kind)
    )
    merged_parts: list[dict[str, Any]] = []
    for idx, rp in enumerate(raw_parts, start=1):
        norm = _normalize_part_entry(rp, idx)
        prev = old_by_id.get(norm["id"])
        if prev and prev.get("status") == "locked":
            # Never overwrite an already-locked master part!
            merged_parts.append(_normalize_part_entry(prev, idx))
        elif prev:
            combined = {**prev, **{k: v for k, v in norm.items() if v not in ("", 0, [], {}, None)}}
            merged_parts.append(_normalize_part_entry(combined, idx))
        else:
            merged_parts.append(norm)

    active_id = next((p["id"] for p in merged_parts if p["status"] != "locked"), "")
    if active_id:
        for p in merged_parts:
            if p["id"] == active_id and p["status"] == "pending":
                p["status"] = "sculpting"
                break

    manifest = {
        "assetSlug": slug,
        "assetName": (asset_name or slug).strip()[:80],
        "assetKind": (asset_kind or existing.get("assetKind") or "character").strip().lower(),
        "referenceImage": reference_image or str(existing.get("referenceImage") or ""),
        "targetHeight": target_height if target_height is not None else existing.get("targetHeight"),
        "paletteNotes": palette_notes or str(existing.get("paletteNotes") or ""),
        "masterPartId": merged_parts[0]["id"] if merged_parts else "",
        "activePartId": active_id,
        "createdAt": str(existing.get("createdAt") or _now_iso()),
        "parts": merged_parts,
    }
    _save_manifest(mpath, manifest)
    return {
        "ok": True,
        "manifestPath": mpath.relative_to(project_root.resolve()).as_posix(),
        "manifest": manifest,
    }


def load_part_manifest(project_root: Path, asset_name: str = "") -> dict[str, Any]:
    """Load one asset's part manifest or list all active part-sculpt manifests in project."""
    root_res = project_root.resolve()
    if asset_name.strip():
        mpath = manifest_path_for(root_res, asset_name)
        if not mpath.is_file():
            return {"ok": False, "error": f"Part manifest not found: {mpath.relative_to(root_res).as_posix()}"}
        data = json.loads(mpath.read_text(encoding="utf-8-sig"))
        return {
            "ok": True,
            "manifestPath": mpath.relative_to(root_res).as_posix(),
            "manifest": data,
        }

    src_dir = root_res / "assets" / "src"
    manifests: list[dict[str, Any]] = []
    if src_dir.is_dir():
        for mp in sorted(src_dir.glob("*/part_manifest.json")):
            try:
                data = json.loads(mp.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    parts = data.get("parts") or []
                    locked_cnt = sum(1 for p in parts if isinstance(p, dict) and p.get("status") == "locked")
                    manifests.append(
                        {
                            "assetSlug": data.get("assetSlug") or mp.parent.name,
                            "assetName": data.get("assetName") or mp.parent.name,
                            "manifestPath": mp.relative_to(root_res).as_posix(),
                            "lockedCount": locked_cnt,
                            "totalParts": len(parts),
                            "activePartId": data.get("activePartId") or "",
                            "manifest": data,
                        }
                    )
            except (OSError, ValueError):
                continue
    return {"ok": True, "manifests": manifests, "count": len(manifests)}


def record_or_lock_part(
    project_root: Path,
    asset_name: str,
    part_id: str,
    *,
    blend_path: str = "",
    glb_path: str = "",
    render_path: str = "",
    comparison_path: str = "",
    seam_anchors: dict[str, Any] | None = None,
    dimensions: list[float] | None = None,
    tris: int | None = None,
    qa_passed: bool | None = None,
    notes: str = "",
    lock: bool = False,
) -> dict[str, Any]:
    """Record a part iteration (auto-bumping version) or lock a part as immutable master anchor."""
    root_res = project_root.resolve()
    mpath = manifest_path_for(root_res, asset_name)
    if not mpath.is_file():
        return {"ok": False, "error": f"Manifest not initialized for `{asset_name}`. Call init_plan first."}
    data = json.loads(mpath.read_text(encoding="utf-8-sig"))
    parts = data.get("parts") or []
    target = next((p for p in parts if isinstance(p, dict) and p.get("id") == part_id), None)
    if target is None:
        return {"ok": False, "error": f"Part `{part_id}` not found in manifest `{asset_name}`."}

    if target.get("status") == "locked" and not lock:
        return {
            "ok": False,
            "error": f"部件 `{part_id}` 已作为母版锁定，严禁覆写！如需基于它做下一部件请对齐其 seamAnchors；如用户明确要求重修该锁定件请先显式解锁/另起版本。",
        }

    if not lock:
        target["version"] = int(target.get("version") or 0) + 1
        target["status"] = "review"
    else:
        if int(target.get("version") or 0) == 0:
            target["version"] = 1
        target["status"] = "locked"

    if blend_path:
        target["blendPath"] = blend_path.replace("\\", "/")
    if glb_path:
        target["glbPath"] = glb_path.replace("\\", "/")
    if render_path:
        target["renderPath"] = render_path.replace("\\", "/")
    if comparison_path:
        target["comparisonPath"] = comparison_path.replace("\\", "/")
    if isinstance(seam_anchors, dict) and seam_anchors:
        merged_seams = dict(target.get("seamAnchors") or {})
        merged_seams.update(seam_anchors)
        target["seamAnchors"] = merged_seams
    if isinstance(dimensions, list) and len(dimensions) == 3:
        target["dimensions"] = [round(float(x), 4) for x in dimensions]
    if tris is not None:
        target["tris"] = int(tris)
    if qa_passed is not None:
        target["qaPassed"] = bool(qa_passed)
    if notes:
        target["notes"] = notes.strip()[:400]
    target["updatedAt"] = _now_iso()

    # Advance activePartId to next unlocked part when locking
    next_part = None
    if lock:
        for p in parts:
            if isinstance(p, dict) and p.get("status") != "locked":
                if p.get("status") == "pending":
                    p["status"] = "sculpting"
                next_part = p
                break
        data["activePartId"] = str(next_part["id"]) if next_part else ""
    else:
        data["activePartId"] = part_id

    _save_manifest(mpath, data)
    return {
        "ok": True,
        "locked": lock,
        "part": target,
        "nextPart": next_part,
        "manifestPath": mpath.relative_to(root_res).as_posix(),
        "manifest": data,
    }


def split_part_in_plan(
    project_root: Path,
    asset_name: str,
    part_id: str,
    sub_parts: list[dict[str, Any]],
) -> dict[str, Any]:
    """Dynamically subdivide a complex part into smaller independent parts (e.g. Part 2 -> Part 2A + Part 2B)."""
    if not sub_parts or len(sub_parts) < 2:
        return {"ok": False, "error": "split_part requires at least 2 sub_parts."}
    root_res = project_root.resolve()
    mpath = manifest_path_for(root_res, asset_name)
    if not mpath.is_file():
        return {"ok": False, "error": f"Manifest not initialized for `{asset_name}`."}
    data = json.loads(mpath.read_text(encoding="utf-8-sig"))
    parts = list(data.get("parts") or [])
    idx = next((i for i, p in enumerate(parts) if isinstance(p, dict) and p.get("id") == part_id), -1)
    if idx < 0:
        return {"ok": False, "error": f"Part `{part_id}` not found."}
    orig = parts[idx]
    if orig.get("status") == "locked":
        return {"ok": False, "error": f"Cannot split already locked part `{part_id}`."}

    parent_anchor = str(orig.get("anchorTo") or "")
    new_entries: list[dict[str, Any]] = []
    prev_id = parent_anchor
    for sub_i, sp in enumerate(sub_parts[:6], start=1):
        norm = _normalize_part_entry(
            {
                "id": sp.get("id") or f"{part_id}_{chr(96 + sub_i)}",
                "title": sp.get("title") or f"{orig.get('title', part_id)} ({chr(64 + sub_i)})",
                "anchorTo": sp.get("anchorTo") or sp.get("anchor_to") or prev_id,
                "focus": sp.get("focus") or orig.get("focus") or "",
                "status": "sculpting" if sub_i == 1 else "pending",
            },
            sub_i,
        )
        new_entries.append(norm)
        prev_id = norm["id"]

    # Re-point any downstream part that was anchored to the removed parent id to the last sub-part
    for p in parts[idx + 1 :]:
        if isinstance(p, dict) and p.get("anchorTo") == part_id:
            p["anchorTo"] = new_entries[-1]["id"]

    parts[idx : idx + 1] = new_entries
    data["parts"] = parts
    data["activePartId"] = new_entries[0]["id"]
    _save_manifest(mpath, data)
    return {
        "ok": True,
        "replacedPartId": part_id,
        "newParts": new_entries,
        "manifestPath": mpath.relative_to(root_res).as_posix(),
        "manifest": data,
    }


def render_part_comparison_sheet(
    reference_image: Path,
    part_render_image: Path,
    out_path: Path,
    *,
    part_title: str = "",
    version: str = "v1",
    ref_crop_box: list[float] | None = None,
) -> Path:
    """Stitch a crisp side-by-side 'Left: Reference Art (optional part crop) | Right: Sculpted Part' PNG."""
    if not reference_image.is_file():
        raise FileNotFoundError(f"Reference image not found: {reference_image}")
    if not part_render_image.is_file():
        raise FileNotFoundError(f"Part render image not found: {part_render_image}")

    with Image.open(reference_image) as r_im:
        ref = r_im.convert("RGB")
        if isinstance(ref_crop_box, list) and len(ref_crop_box) == 4:
            u1, v1, u2, v2 = [max(0.0, min(1.0, float(x))) for x in ref_crop_box]
            if u2 - u1 >= 0.05 and v2 - v1 >= 0.05:
                rw, rh = ref.size
                ref = ref.crop((int(u1 * rw), int(v1 * rh), int(u2 * rw), int(v2 * rh)))

    with Image.open(part_render_image) as p_im:
        part = p_im.convert("RGB")

    panel_w, panel_h = 760, 760
    header_h = 46
    gutter = 16
    pad = 16
    canvas_w = pad * 2 + panel_w * 2 + gutter
    canvas_h = header_h + pad * 2 + panel_h

    sheet = Image.new("RGB", (canvas_w, canvas_h), (14, 17, 24))
    draw = ImageDraw.Draw(sheet)

    # Top header bar
    draw.rectangle([0, 0, canvas_w, header_h], fill=(22, 27, 40))
    draw.line([0, header_h, canvas_w, header_h], fill=(56, 74, 108), width=1)
    title_txt = f"PART-BY-PART SCULPT COMPARE  |  {part_title or 'Active Part'} ({version})"
    draw.text((pad, 15), title_txt[:96], fill=(232, 238, 248))

    def _fit_panel(im: Image.Image) -> Image.Image:
        fitted = ImageOps.contain(im, (panel_w, panel_h), method=Image.Resampling.LANCZOS)
        bg = Image.new("RGB", (panel_w, panel_h), (19, 23, 33))
        ox = (panel_w - fitted.width) // 2
        oy = (panel_h - fitted.height) // 2
        bg.paste(fitted, (ox, oy))
        return bg

    left_box = (pad, header_h + pad)
    right_box = (pad + panel_w + gutter, header_h + pad)
    sheet.paste(_fit_panel(ref), left_box)
    sheet.paste(_fit_panel(part), right_box)

    # Panel frames + badges
    for bx, label, accent in (
        (left_box, "TARGET REFERENCE (ZOOM)" if ref_crop_box else "TARGET REFERENCE", (56, 189, 248)),
        (right_box, f"SCULPTED PART ({version})", (52, 211, 153)),
    ):
        x0, y0 = bx
        draw.rectangle([x0, y0, x0 + panel_w, y0 + panel_h], outline=(52, 66, 92), width=2)
        draw.rectangle([x0 + 8, y0 + 8, x0 + 250, y0 + 34], fill=(12, 16, 26), outline=accent, width=1)
        draw.text((x0 + 16, y0 + 15), label, fill=accent)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG")
    return out_path


def summarize_part_manifests_for_prompt(project_root: Path) -> list[str]:
    """Compact summary of locked parts & seam anchors for workspace context injection."""
    res = load_part_manifest(project_root)
    lines: list[str] = []
    for item in (res.get("manifests") or [])[:3]:
        m = item.get("manifest") or {}
        parts = m.get("parts") or []
        locked = [p for p in parts if isinstance(p, dict) and p.get("status") == "locked"]
        active = next((p for p in parts if isinstance(p, dict) and p.get("id") == m.get("activePartId")), None)
        locked_desc = ", ".join(
            f"{p.get('id')}(v{p.get('version', 1)},{p.get('blendPath') or p.get('glbPath') or 'locked'})"
            for p in locked[:6]
        )
        seam_bits = []
        for p in locked[-3:]:
            seams = p.get("seamAnchors") or {}
            if seams:
                seam_bits.append(f"{p['id']}接缝={json.dumps(seams, ensure_ascii=False)[:140]}")
        active_txt = f"当前精雕：{active.get('id')}({active.get('title')})" if active else "全部部件已锁定"
        lines.append(
            f"- 分件精雕清单 `{item['assetName']}`（已锁定 {len(locked)}/{len(parts)}；{active_txt}）"
            + (f" · 已锁定母版（严禁篡改）：{locked_desc}" if locked_desc else "")
            + (f" · 接缝坐标：{'；'.join(seam_bits)}" if seam_bits else "")
        )
    return lines
