"""Deterministic ingest pipeline converting external raster images into GameCraft 2D sprite assets."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from PIL import Image

from .atlas import (
    build_aseprite_json,
    build_godot_spriteframes_tres,
    build_web_animation_json,
    pack_uniform_atlas,
)
from .postprocess import process_sprite_frames, slice_grid_sheet
from .qa import audit_png_integrity, audit_sprite_frames
from .store import Sprite2DAssetStore, _file_lock
from .types import (
    MAX_ATLAS_SIZE,
    MAX_FRAMES,
    MAX_IMAGE_PIXELS,
    bounded_int,
    safe_open_image,
    sanitize_slug,
)

_WINDOWS_ABS_RE = re.compile(r"^[A-Za-z]:[/\\]")
# Apply Windows device-name restrictions on every platform.
_ASSET_ID = re.compile(r"(?!(?:con|prn|aux|nul|com\d|lpt\d)\Z)[a-z0-9_-]{1,128}", re.ASCII | re.IGNORECASE)
_ALLOWED_ANCHORS = frozenset({"bottom_center", "center", "none"})
_MAX_GRID_DIM = 32


def _resolve_contained_rel_path(project_root: Path, raw_rel_path: str, *, field: str) -> tuple[Path, str]:
    """Validate and resolve a strictly project-contained relative path without leaking host paths."""
    if not isinstance(raw_rel_path, str):
        raise ValueError(f"{field} 必须为字符串。")
    cleaned = raw_rel_path.strip()
    if not cleaned or "\x00" in cleaned:
        raise ValueError(f"{field} 不能为空或包含非法字符。")
    if _WINDOWS_ABS_RE.match(cleaned) or cleaned.startswith(("/", "\\")) or Path(cleaned).is_absolute():
        raise PermissionError(f"{field} 不允许使用绝对路径。")
    normalized = cleaned.replace("\\", "/")
    parts = [p for p in normalized.split("/") if p]
    if not parts or any(p == ".." for p in parts):
        raise PermissionError(f"{field} 不允许包含路径穿越片段。")

    root_res = Path(project_root).resolve()
    joined = root_res.joinpath(*parts)
    try:
        resolved = joined.resolve()
    except OSError as exc:
        raise ValueError(f"{field} 路径无效。") from exc
    if resolved == root_res or not resolved.is_relative_to(root_res):
        raise PermissionError(f"{field} 越界，必须位于当前工程目录内。")
    return resolved, resolved.relative_to(root_res).as_posix()


def _verify_and_open_source_image(src_path: Path) -> Image.Image:
    """Strictly verify source file is a valid bounded raster image and return RGBA."""
    old_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(src_path) as im_verify:
            im_verify.verify()
    except Exception as exc:
        raise ValueError("源图像文件损坏或不是有效图片格式。") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = old_limit
    return safe_open_image(src_path, max_dim=MAX_ATLAS_SIZE)


def _resize_frames_nearest(
    named_frames: list[tuple[str, Image.Image]],
    *,
    target_width: int,
    target_height: int,
) -> tuple[list[tuple[str, Image.Image]], tuple[int, int]]:
    if not named_frames:
        return [], (0, 0)
    src_w, src_h = named_frames[0][1].size
    tw = target_width
    th = target_height
    if tw > 0 and th <= 0:
        th = max(1, min(MAX_ATLAS_SIZE, int(round(src_h * (tw / max(1, src_w))))))
    elif th > 0 and tw <= 0:
        tw = max(1, min(MAX_ATLAS_SIZE, int(round(src_w * (th / max(1, src_h))))))

    resized = [
        (name, im.convert("RGBA").resize((tw, th), resample=Image.Resampling.NEAREST))
        for name, im in named_frames
    ]
    return resized, (tw, th)


def _check_output_path(root: Path, path: Path) -> None:
    """Generated sprite paths must stay in their exact subtree, even through existing links."""
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise PermissionError("无法确认精灵输出路径的工程归属。") from exc
    if resolved != path or not resolved.is_relative_to(root) or resolved == root:
        raise PermissionError("精灵输出路径被重定向或越界。")


def _publish_staged_files(
    *,
    project_root: Path,
    tmp_dir: Path,
    export_dir: Path,
    snapshot_dir: Path,
) -> list[dict[str, Any]]:
    """Copy staged files to both snapshot_dir and export_dir and return SHA-256 manifest."""
    root_res = project_root.resolve()
    staged_files = [p for p in sorted(tmp_dir.rglob("*"), key=lambda x: x.as_posix()) if p.is_file()]

    _check_output_path(root_res, snapshot_dir)
    _check_output_path(root_res, export_dir)
    for sf in staged_files:
        dest = export_dir / sf.relative_to(tmp_dir)
        _check_output_path(root_res, dest)
        if dest.is_dir():
            raise PermissionError("精灵导出文件位置已被目录占用。")

    snapshot_dir.mkdir(parents=True, exist_ok=False)
    export_dir.mkdir(parents=True, exist_ok=True)

    manifest: list[dict[str, Any]] = []
    for sf in staged_files:
        rel_sub = sf.relative_to(tmp_dir)
        snap_dest = snapshot_dir / rel_sub
        snap_dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sf, snap_dest)

        exp_dest = export_dir / rel_sub
        exp_dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sf, exp_dest)
        raw = exp_dest.read_bytes()
        manifest.append(
            {
                "relPath": exp_dest.relative_to(root_res).as_posix(),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "size": len(raw),
            }
        )
    return manifest


def process_external_image_to_sprite(
    *,
    project_root: Path,
    project_id: str,
    data_dir: Path,
    source_rel_path: str,
    title: str = "",
    export_dir: str = "",
    cols: int = 1,
    rows: int = 1,
    remove_background: bool = True,
    bg_tolerance: int = 28,
    max_colors: int = 0,
    anchor: str = "bottom_center",
    target_width: int = 0,
    target_height: int = 0,
    fps: int = 8,
    export_aseprite: bool = True,
    export_godot: bool = False,
    asset_id: str | None = None,
    expected_version_id: str | None = None,
) -> dict[str, Any]:
    """Process an external raster image inside project_root into a QA-audited sprite atlas and store record."""
    pid = str(project_id or "").strip()
    if not pid:
        raise ValueError("缺少工程标识 project_id。")

    req_aid = "" if asset_id is None else asset_id
    if not isinstance(req_aid, str) or (req_aid and not _ASSET_ID.fullmatch(req_aid)):
        raise ValueError("asset_id 必须为安全的单段标识，仅允许字母、数字、下划线和连字符。")
    proj_root = Path(project_root).resolve()
    final_asset_id = req_aid or f"sp2d_{uuid.uuid4().hex[:10]}"
    asset_dir = proj_root / ".gamecraft" / "assets" / "sprite2d" / final_asset_id
    _check_output_path(proj_root, asset_dir)
    src_path, src_rel = _resolve_contained_rel_path(proj_root, source_rel_path, field="sourcePath")
    if not src_path.is_file():
        raise FileNotFoundError(f"未找到源图像文件：{src_rel}")

    eff_cols = bounded_int(cols, "cols", 1, _MAX_GRID_DIM)
    eff_rows = bounded_int(rows, "rows", 1, _MAX_GRID_DIM)
    if eff_cols * eff_rows > MAX_FRAMES:
        raise ValueError(f"网格切帧总数 {eff_cols * eff_rows} 超过上限 {MAX_FRAMES}。")

    eff_tol = bounded_int(bg_tolerance, "bgTolerance", 0, 128)
    eff_max_colors = bounded_int(max_colors, "maxColors", 0, 256)
    if eff_max_colors == 1:
        raise ValueError("maxColors 须为 0（不量化）或 2..256。")

    eff_anchor = str(anchor or "bottom_center").strip().lower()
    if eff_anchor not in _ALLOWED_ANCHORS:
        raise ValueError(f"不支持的 anchor：{anchor!r}（仅支持 bottom_center / center / none）。")

    eff_tw = bounded_int(target_width, "targetWidth", 0, MAX_ATLAS_SIZE)
    eff_th = bounded_int(target_height, "targetHeight", 0, MAX_ATLAS_SIZE)
    eff_fps = bounded_int(fps, "fps", 1, 60)

    eff_title = str(title or "").strip()[:80] or sanitize_slug(src_path.stem, "sprite")
    slug = sanitize_slug(eff_title, "sprite")
    job_id = uuid.uuid4().hex[:10]

    raw_export_dir = str(export_dir or "").strip() or f"assets/sprites/{slug}_{job_id[:6]}"
    export_dir_abs, export_dir_rel = _resolve_contained_rel_path(proj_root, raw_export_dir, field="exportDir")

    store = Sprite2DAssetStore(Path(data_dir))
    req_exp_vid = str(expected_version_id or "").strip()
    is_update = False
    if req_aid:
        existing = store.get_asset(req_aid)
        if existing is not None:
            owner = str(existing.get("projectId") or "").strip()
            if owner != pid:
                raise PermissionError(f"资产 {req_aid} 不属于当前工程。")
            cur_vid = str(existing.get("versionId") or "").strip()
            if not req_exp_vid or req_exp_vid != cur_vid:
                raise ValueError(
                    f"资产版本冲突：期望 {req_exp_vid or '(未提供)'}，当前版本 {cur_vid}。"
                )
            is_update = True
        elif req_exp_vid:
            raise ValueError(f"未找到待更新的 2D 资产：{req_aid}")

    # 1. Load source image safely as RGBA
    rgba = _verify_and_open_source_image(src_path)

    # 2. Slice grid sheet or keep single frame
    if eff_cols == 1 and eff_rows == 1:
        named_frames = [("frame_0", rgba)]
    else:
        named_frames = slice_grid_sheet(rgba, eff_cols, eff_rows)

    # 3. Deterministic cleanup: border-connected bg keying + palette quantization + anchor alignment
    key_cfg = {"mode": "corner_auto", "tolerance": eff_tol} if remove_background else None
    quant_k = eff_max_colors if eff_max_colors >= 2 else None
    processed, cell_size = process_sprite_frames(
        named_frames,
        key_background=key_cfg,
        max_colors=quant_k,
        outline=None,
        align_anchor=eff_anchor,
        binary_alpha=bool(remove_background or quant_k is not None),
    )

    if eff_tw > 0 or eff_th > 0:
        processed, cell_size = _resize_frames_nearest(processed, target_width=eff_tw, target_height=eff_th)

    # 4. Pack atlas + stage metadata & per-frame PNGs
    atlas_im, rects = pack_uniform_atlas(processed, padding=0)
    tmp_root = proj_root / ".gamecraft" / ".tmp"
    tmp_dir = tmp_root / f"mcp_sprite_{job_id}"
    _check_output_path(proj_root, tmp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=False)
    try:
        frames_dir = tmp_dir / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)

        sheet_fp = tmp_dir / "sheet.png"
        atlas_im.save(sheet_fp, format="PNG")
        ok_atlas, atlas_err, atlas_wh = audit_png_integrity(sheet_fp, expected_size=atlas_im.size)
        if not ok_atlas:
            raise ValueError(f"图集 PNG 校验失败：{atlas_err}")

        frame_rels: list[str] = []
        for fname, fim in processed:
            safe_fname = sanitize_slug(fname, "frame")
            ffp = frames_dir / f"{safe_fname}.png"
            fim.save(ffp, format="PNG")
            ok_frame, frame_err, _ = audit_png_integrity(ffp, expected_size=cell_size)
            if not ok_frame:
                raise ValueError(f"帧 PNG 校验失败（{safe_fname}）：{frame_err}")
            frame_rels.append(f"{export_dir_rel}/frames/{safe_fname}.png")

        meta_paths: dict[str, str] = {}
        anim_doc = build_web_animation_json(
            title=eff_title,
            sheet_filename="sheet.png",
            atlas_size=atlas_im.size,
            frame_rects=rects,
            fps=eff_fps,
            loop=True,
            anchor=eff_anchor,
        )
        (tmp_dir / "animation.json").write_text(
            json.dumps(anim_doc, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        anim_rel = f"{export_dir_rel}/animation.json"
        meta_paths["web_atlas"] = anim_rel

        if export_aseprite:
            ase_doc = build_aseprite_json(
                sheet_filename="sheet.png",
                atlas_size=atlas_im.size,
                frame_rects=rects,
                fps=eff_fps,
            )
            (tmp_dir / "aseprite.json").write_text(
                json.dumps(ase_doc, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            meta_paths["aseprite"] = f"{export_dir_rel}/aseprite.json"

        if export_godot:
            tres_txt = build_godot_spriteframes_tres(
                sheet_filename=f"{export_dir_rel}/sheet.png",
                frame_rects=rects,
                fps=eff_fps,
                loop=True,
            )
            (tmp_dir / "spriteframes.tres").write_text(tres_txt, encoding="utf-8")
            meta_paths["godot"] = f"{export_dir_rel}/spriteframes.tres"

        # 5. Deterministic frame QA audit
        qa_profile = "pixel" if quant_k is not None else "hd2d"
        qa_rep = audit_sprite_frames(
            [im for _, im in processed],
            profile=qa_profile,
            max_colors=quant_k if quant_k is not None else 0,
            expected_size=cell_size,
            require_binary_alpha=True if remove_background else None,
        )
        qa_rep["atlasIntegrity"] = {
            "passed": ok_atlas,
            "error": atlas_err,
            "size": list(atlas_wh) if atlas_wh else list(atlas_im.size),
        }

        # Staging may outlive a concurrent edit. Hold the store's re-entrant
        # cross-process lock from final CAS through publication and ledger commit.
        with _file_lock(store.path):
            current = store.get_asset(final_asset_id)
            if current is not None and current.get("projectId") != pid:
                raise PermissionError("资产不属于当前工程。")
            if is_update:
                if not current or current.get("versionId") != req_exp_vid:
                    raise ValueError("资产版本冲突，请重新读取后再迭代。")
            elif current is not None:
                raise ValueError("资产版本冲突，资产已存在。")
            # 6. Publish to export_dir + immutable snapshot_dir
            if is_update:
                existing_rev = max(1, int(current.get("revision") or 1))
                next_vid = f"spv_{existing_rev + 1}_{uuid.uuid4().hex[:6]}"
            else:
                next_vid = f"spv_1_{uuid.uuid4().hex[:6]}"

            snap_dir = asset_dir / next_vid
            snap_dir_rel = snap_dir.relative_to(proj_root).as_posix()

            manifest = _publish_staged_files(
                project_root=proj_root,
                tmp_dir=tmp_dir,
                export_dir=export_dir_abs,
                snapshot_dir=snap_dir,
            )

            atlas_rel = f"{export_dir_rel}/sheet.png"
            output_paths = {
                "atlasPath": atlas_rel,
                "animationJsonPath": anim_rel,
                "framePaths": frame_rels,
                "pngPaths": frame_rels,
                "metadataPaths": meta_paths,
            }
            spec_meta = {
                "title": eff_title,
                "sourcePath": src_rel,
                "cols": eff_cols,
                "rows": eff_rows,
                "removeBackground": bool(remove_background),
                "bgTolerance": eff_tol,
                "maxColors": eff_max_colors,
                "anchor": eff_anchor,
                "targetSize": list(cell_size),
                "fps": eff_fps,
                "frameCount": len(processed),
            }

            if is_update:
                upd = store.update_asset_version(
                    final_asset_id,
                    expected_version_id=req_exp_vid,
                    project_id=pid,
                    title=eff_title,
                    spec=spec_meta,
                    export_dir=export_dir_rel,
                    output_paths=output_paths,
                    preview_path=atlas_rel,
                    generated_artifacts=manifest,
                    snapshot_dir=snap_dir_rel,
                    qa_summary=qa_rep,
                    version_id=next_vid,
                )
                if not upd.get("ok"):
                    raise ValueError(str(upd.get("message") or "更新 2D 资产版本失败。"))
                final_version_id = str(upd["versionId"])
                final_revision = int(upd["revision"])
            else:
                rec = store.create_asset(
                    project_id=pid,
                    kind="sheet",
                    title=eff_title,
                    spec=spec_meta,
                    export_dir=export_dir_rel,
                    output_paths=output_paths,
                    preview_path=atlas_rel,
                    generated_artifacts=manifest,
                    snapshot_dir=snap_dir_rel,
                    qa_summary=qa_rep,
                    asset_id=final_asset_id,
                    version_id=next_vid,
                )
                final_version_id = str(rec["versionId"])
                final_revision = int(rec["revision"])

        return {
            "ok": True,
            "assetId": final_asset_id,
            "versionId": final_version_id,
            "revision": final_revision,
            "title": eff_title,
            "exportDir": export_dir_rel,
            "previewPath": atlas_rel,
            "atlasPath": atlas_rel,
            "animationJsonPath": anim_rel,
            "frameCount": len(processed),
            "frameSize": list(cell_size),
            "qa": qa_rep,
            "outputPaths": output_paths,
        }
    finally:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        try:
            if tmp_root.is_dir() and not any(tmp_root.iterdir()):
                tmp_root.rmdir()
        except OSError:
            pass
