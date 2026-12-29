"""Controlled 2D game art, pixel sprite, atlas, autotile, parallax, and tilemap runtime tools.

Exposes the uniform runtime tool contract (`TOOLS`, `SCHEMAS`, `DETAILED_SCHEMAS`,
`READS`, `LABELS`, `EFFECTS`, `invoke`). Zero new heavyweight dependencies (uses
existing Pillow + NumPy + OpenCV). Available across all four platforms for local
authoring with project isolation, staging QA gates, CAS versioning, and manifest-checked undo.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
import shutil
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any

from ...engines.sprite2d import (
    DEFAULT_PIXEL_QA_MAX_COLORS,
    MAX_ATLAS_SIZE,
    MAX_FRAMES,
    MAX_INPUT_FRAME_SIZE,
    MAX_LAYERS,
    MAX_LAYOUT_DIM,
    MAX_PIXELSPEC_SIZE,
    SCHEMA_VERSION,
    Sprite2DAssetStore,
    apply_pixelspec_patches,
    audit_horizontal_seam,
    audit_png_integrity,
    audit_sprite_frames,
    build_aseprite_json,
    build_autotile_tileset,
    build_godot_spriteframes_tres,
    build_parallax_bundle,
    build_tilemap_layout,
    build_web_animation_json,
    normalize_pixelspec,
    pack_uniform_atlas,
    process_sprite_frames,
    render_pixelspec_frames,
    resolve_engine_budget,
    safe_open_image,
    sanitize_slug,
    slice_grid_sheet,
)
from ...engines.sprite2d.mcp_ingest import process_external_image_to_sprite
from .. import editor_tasks as tasks

_FORBIDDEN_CODE_KEYS = frozenset({"code", "script", "python", "command", "shell", "eval", "exec"})

_RENDER_SPEC_ALLOWED_KEYS = frozenset(
    {
        "title",
        "name",
        "width",
        "height",
        "scale",
        "palette",
        "layers",
        "frames",
        "outline",
        "exportDir",
        "runQa",
        "profile",
        "maxColors",
        "assetId",
        "baseVersion",
        "candidateId",
        "layerPatches",
        "removeLayers",
        "addLayers",
    }
)
_PROCESS_SHEET_ALLOWED_KEYS = frozenset(
    {
        "title",
        "name",
        "inputPaths",
        "sourceAssetId",
        "frameGrid",
        "keyBackground",
        "maxColors",
        "outline",
        "alignAnchor",
        "binaryAlpha",
        "padding",
        "maxCols",
        "fps",
        "loop",
        "exportFormats",
        "outputDir",
        "exportDir",
        "runQa",
        "profile",
        "assetId",
        "baseVersion",
    }
)
_BUILD_MAP_ALLOWED_KEYS = frozenset(
    {
        "kind",
        "title",
        "name",
        "tileSize",
        "scheme",
        "materials",
        "seed",
        "width",
        "height",
        "layers",
        "grid",
        "tilesetRef",
        "exportFormats",
        "outputDir",
        "exportDir",
        "assetId",
        "baseVersion",
    }
)
_QA_ALLOWED_KEYS = frozenset({"path", "assetId", "profile", "maxColors", "tileSize"})
_PROCESS_EXTERNAL_ALLOWED_KEYS = frozenset({
    "sourcePath", "title", "exportDir", "cols", "rows", "removeBackground", "bgTolerance",
    "maxColors", "anchor", "targetWidth", "targetHeight", "fps", "exportAseprite",
    "exportGodot", "assetId", "expectedVersionId",
})

TOOLS: list[tuple[str, str]] = [
    (
        "sprite.capabilities",
        "{} read-only probe of local 2D sprite/atlas/autotile engine availability, limits, and platform budget",
    ),
    (
        "sprite.qa",
        "{path?:str,assetId?:str,profile?:'pixel'|'hd2d'|'tileset',maxColors?:int,tileSize?:int} "
        "deterministic 2D PNG decode, palette, alpha halo, anchor stability, and seam QA",
    ),
    (
        "sprite.render_spec",
        "{title?:str,width?:int,height?:int,palette?:map,layers?:Layer[],frames?:Frame[],outline?:obj,scale?:int,"
        "exportDir?:str,runQa?:bool,assetId?:str,baseVersion?:str,candidateId?:str,layerPatches?:Patch[],"
        "removeLayers?:(str|int)[],addLayers?:Layer[]} deterministic PixelSpec 2D renderer with QA & CAS versioning",
    ),
    (
        "sprite.process_sheet",
        "{title:str,inputPaths?:str[],sourceAssetId?:str,frameGrid?:{cols,rows},keyBackground?:obj,maxColors?:int,"
        "outline?:obj,alignAnchor?:'bottom_center'|'center'|'none',fps?:int,loop?:bool,"
        "exportFormats?:('web_atlas'|'aseprite'|'godot')[],outputDir?:str,assetId?:str,baseVersion?:str} "
        "keying, palette quantization, anchor registration, and multi-engine sprite-sheet packing",
    ),
    (
        "sprite.build_map_assets",
        "{kind:'autotile'|'parallax'|'layout',title:str,tileSize?:int,scheme?:'wang16'|'blob47',materials?:obj,"
        "width?:int,height?:int,layers?:obj[],grid?:int[][],exportFormats?:('web_json'|'tiled')[],outputDir?:str,"
        "assetId?:str,baseVersion?:str} seam-proven autotiles, seamless parallax layers, and Tiled/Web layouts",
    ),
    (
        "sprite.process_external",
        "{sourcePath:str,title?:str,exportDir?:str,cols?:int,rows?:int,removeBackground?:bool,bgTolerance?:int,maxColors?:int,"
        "anchor?:'bottom_center'|'center'|'none',targetWidth?:int,targetHeight?:int,fps?:int,exportAseprite?:bool,"
        "exportGodot?:bool,assetId?:str,expectedVersionId?:str} process a project-local MCP image into a QA-audited sprite",
    ),
]

SCHEMAS: dict[str, str] = dict(TOOLS)

READS: frozenset[str] = frozenset({"sprite.capabilities", "sprite.qa"})

LABELS: dict[str, str] = {
    "sprite.capabilities": "探测本地 2D 精灵与瓦片引擎能力",
    "sprite.qa": "执行 2D 图像、精灵表与接缝质量审计",
    "sprite.render_spec": "受控渲染声明式 2D/像素精灵与帧动画",
    "sprite.process_sheet": "执行 2D 精灵去背、对齐与多引擎图集打包",
    "sprite.build_map_assets": "生成无缝 2D 自动瓦片、视差背景与关卡布局",
    "sprite.process_external": "将外部 MCP 图像处理为可撤销的 2D 精灵资产",
}

EFFECTS: dict[str, str] = {
    "sprite.capabilities": "read",
    "sprite.qa": "read",
    "sprite.render_spec": "create",
    "sprite.process_sheet": "create",
    "sprite.build_map_assets": "create",
    "sprite.process_external": "create",
}

DETAILED_SCHEMAS: dict[str, dict[str, Any]] = {
    "sprite.capabilities": {
        "description": "Read-only capability probe of Pillow/NumPy/OpenCV 2D asset pipeline, limits, and active platform texture budget.",
        "args": {},
    },
    "sprite.qa": {
        "description": "Deterministic project-scoped 2D asset QA check (PNG integrity, blank detection, palette budget, alpha halo, anchor jitter, seam continuity).",
        "args": {
            "path": {"type": "string", "required": False, "description": "Project-relative .png path inside projectRoot."},
            "assetId": {"type": "string", "required": False, "description": "Managed 2D assetId inside active project."},
            "profile": {"type": "string", "required": False, "enum": ["pixel", "hd2d", "tileset"], "default": "pixel"},
            "maxColors": {"type": "integer", "required": False, "default": DEFAULT_PIXEL_QA_MAX_COLORS},
            "tileSize": {"type": "integer", "required": False},
        },
        "errorCodes": ["PATH_OUT_OF_SCOPE", "WRONG_PROJECT", "ASSET_NOT_FOUND", "FILE_NOT_FOUND"],
    },
    "sprite.render_spec": {
        "description": (
            "Deterministic PixelSpec layered 2D/pixel renderer with staging QA gate and versioned asset persistence. "
            "Pass full layers for a new asset, OR assetId + baseVersion + palette/layerPatches/removeLayers/addLayers for in-place iteration, "
            "OR candidateId + patches to retry a QA-failed candidate. Arbitrary code/script execution is forbidden."
        ),
        "args": {
            "title": {"type": "string", "required": False},
            "width": {"type": "integer", "required": False, "min": 4, "max": MAX_PIXELSPEC_SIZE, "default": 32},
            "height": {"type": "integer", "required": False, "min": 4, "max": MAX_PIXELSPEC_SIZE, "default": 32},
            "scale": {"type": "integer", "required": False, "min": 1, "max": 8, "default": 1},
            "palette": {"type": "object", "required": False},
            "layers": {
                "type": "array", "required": False, "maxItems": MAX_LAYERS,
                "description": (
                    "Each layer: {name, visible?:bool, mirrorX?:bool, mirrorY?:bool, ops:[...]}. "
                    "Each op has op + color (palette key or #RRGGBB): "
                    "rect/ellipse(x,y,w,h), pixel(x,y), line(x0,y0,x1,y1,width), "
                    "polygon(points:[[x,y],...]), pixel_stamp(x,y,rows:[str],colorMap:{char:color}). "
                    "Transparent canvas, integer coordinates, drawn back to front."
                ),
            },
            "frames": {
                "type": "array", "required": False, "maxItems": MAX_FRAMES,
                "description": (
                    "Optional animation frames: [{name, offsets?:{layerName:[dx,dy]}, "
                    "hideLayers?:[layerName], showLayers?:[layerName]}]. "
                    "All layerName keys MUST exist in layers[].name. When >=2 frames, also packs sheet.png + animation.json."
                ),
            },
            "outline": {"type": "object", "required": False, "description": "{enabled:bool, color:'#RRGGBB'|paletteKey} 1px outer pixel outline."},
            "exportDir": {"type": "string", "required": False},
            "runQa": {"type": "boolean", "required": False, "default": True},
            "assetId": {"type": "string", "required": False, "description": "Existing managed 2D assetId for in-place iteration (requires baseVersion)."},
            "baseVersion": {"type": "string", "required": False, "description": "Current versionId of assetId for CAS-checked in-place iteration."},
            "candidateId": {"type": "string", "required": False},
            "layerPatches": {
                "type": "array", "required": False,
                "description": "In-place layer updates: [{name|index, ops?, visible?, mirrorX?, mirrorY?}]. Combine with palette merge for fast recolors.",
            },
            "removeLayers": {"type": "array", "required": False},
            "addLayers": {"type": "array", "required": False},
        },
        "example": {
            "title": "KnightBadge",
            "width": 16,
            "height": 16,
            "palette": {"steel": "#8b9bb4", "plume": "#e43b44", "ink": "#181425"},
            "layers": [
                {"name": "body", "ops": [{"op": "rect", "x": 4, "y": 5, "w": 8, "h": 9, "color": "steel"}]},
                {"name": "plume", "ops": [{"op": "rect", "x": 6, "y": 2, "w": 4, "h": 3, "color": "plume"}]},
            ],
            "frames": [
                {"name": "idle_0", "offsets": {}},
                {"name": "idle_1", "offsets": {"plume": [0, 1]}},
            ],
            "outline": {"enabled": True, "color": "ink"},
        },
        "forbiddenArgs": sorted(_FORBIDDEN_CODE_KEYS),
        "errorCodes": [
            "FORBIDDEN_ARGUMENT",
            "PATH_OUT_OF_SCOPE",
            "QA_FAILED",
            "QA_REVALIDATION_REQUIRED",
            "VERSION_CONFLICT",
            "WRONG_PROJECT",
            "MANUAL_ARTIFACT_MODIFIED",
            "USER_STEER_PENDING",
        ],
    },
    "sprite.process_sheet": {
        "description": "Key background, quantize shared palette, register anchor, and pack multi-engine sprite sheet without mutating input PNGs.",
        "args": {
            "title": {"type": "string", "required": True},
            "inputPaths": {"type": "array", "required": False, "items": "string"},
            "sourceAssetId": {"type": "string", "required": False},
            "frameGrid": {"type": "object", "required": False},
            "keyBackground": {"type": "object", "required": False},
            "maxColors": {"type": "integer", "required": False, "min": 2, "max": 256},
            "outline": {"type": "object", "required": False},
            "alignAnchor": {"type": "string", "required": False, "enum": ["bottom_center", "center", "none"], "default": "bottom_center"},
            "fps": {"type": "integer", "required": False, "default": 8},
            "loop": {"type": "boolean", "required": False, "default": True},
            "exportFormats": {"type": "array", "required": False, "items": "string"},
            "outputDir": {"type": "string", "required": False},
            "assetId": {"type": "string", "required": False},
            "baseVersion": {"type": "string", "required": False},
        },
    },
    "sprite.build_map_assets": {
        "description": "Generate seam-verified Wang-16/Blob-47 autotiles, horizontally seamless parallax backgrounds, or Tiled/Web tilemap layouts.",
        "args": {
            "kind": {"type": "string", "required": True, "enum": ["autotile", "parallax", "layout"]},
            "title": {"type": "string", "required": True},
            "tileSize": {"type": "integer", "required": False, "default": 16},
            "scheme": {"type": "string", "required": False, "enum": ["wang16", "blob47"], "default": "wang16"},
            "materials": {"type": "object", "required": False},
            "width": {"type": "integer", "required": False, "default": 256},
            "height": {"type": "integer", "required": False, "default": 128},
            "layers": {"type": "array", "required": False},
            "grid": {"type": "array", "required": False},
            "exportFormats": {"type": "array", "required": False},
            "outputDir": {"type": "string", "required": False},
            "assetId": {"type": "string", "required": False},
            "baseVersion": {"type": "string", "required": False},
        },
    },
}

_CAND_LOCK = threading.RLock()
_CAND_STORE: OrderedDict[tuple[str, str, str], dict[str, Any]] = OrderedDict()
_CAND_MAX_TOTAL = 64
_CAND_TTL_SEC = 3600.0


def _err(
    code: str,
    message: str,
    *,
    stage: str = "",
    data: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = dict(data or {})
    payload.setdefault("ok", False)
    payload.setdefault("code", code)
    payload.setdefault("errorCode", code)
    payload.setdefault("error", message)
    if stage:
        payload.setdefault("stage", stage)
    out: dict[str, Any] = {
        "ok": False,
        "verified": False,
        "mutated": False,
        "status": "rejected",
        "code": code,
        "errorCode": code,
        "error": message,
        "summary": message,
        "data": payload,
    }
    if extra:
        out.update(extra)
    return out


def _ok(
    summary: str,
    data: dict[str, Any],
    *,
    mutated: bool = False,
    verified: bool = True,
    status: str = "verified",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": True,
        "verified": verified,
        "mutated": mutated,
        "status": status,
        "summary": summary,
        "data": data,
    }
    if extra:
        out.update(extra)
    return out


def _check_keys(args: dict[str, Any], allowed: frozenset[str], stage: str) -> dict[str, Any] | None:
    keys = set(args.keys())
    forbidden = sorted(keys & _FORBIDDEN_CODE_KEYS)
    if forbidden:
        return _err(
            "FORBIDDEN_ARGUMENT",
            f"禁止传入任意代码或命令参数：{forbidden}（{stage} 仅接受结构化声明参数）。",
            stage=stage,
            data={"rejectedKeys": forbidden},
        )
    unknown = sorted(keys - allowed)
    if unknown:
        return _err(
            "INVALID_ARGUMENT",
            f"不支持的参数：{unknown}",
            stage=stage,
            data={"rejectedKeys": unknown},
        )
    return None


def _resolve_scope(ctx: dict[str, Any], *, require_root: bool = True) -> tuple[str, Path | None, dict[str, Any] | None]:
    pid = str(ctx.get("projectId") or "").strip()
    if not pid:
        return "", None, _err("SCOPE_CHANGED", "当前未激活工程（缺少 projectId），已拒绝操作。")
    root_raw = ctx.get("projectRoot") or ctx.get("root")
    if not root_raw:
        if require_root:
            return pid, None, _err("SCOPE_CHANGED", "当前工程缺少根目录，已拒绝文件系统操作。")
        return pid, None, None
    return pid, Path(str(root_raw)).resolve(), None


def _resolve_safe_path(project_root: Path, raw_path: str) -> Path:
    if not isinstance(raw_path, str):
        raise PermissionError("路径参数必须为字符串。")
    if "\x00" in raw_path:
        raise PermissionError("路径包含非法空字节。")
    cleaned = raw_path.strip()
    if not cleaned:
        raise PermissionError("路径不能为空。")
    root_res = project_root.resolve()
    cand = Path(cleaned)
    resolved = cand.resolve() if cand.is_absolute() else (root_res / cand).resolve()
    if resolved == root_res or root_res not in resolved.parents:
        raise PermissionError(f"路径越界（不在当前工程根目录内）：{cleaned}")
    try:
        resolved.relative_to(root_res)
    except ValueError as exc:
        raise PermissionError(f"路径越界（不在当前工程根目录内）：{cleaned}") from exc
    return resolved


def _store(ctx: dict[str, Any]) -> Sprite2DAssetStore:
    data_dir = ctx.get("dataDir")
    if not data_dir:
        raise ValueError("缺少宿主 dataDir，无法访问 2D 资产台账。")
    return Sprite2DAssetStore(Path(str(data_dir)))


def _check_commit_boundary(ctx: dict[str, Any], stage: str) -> dict[str, Any] | None:
    abort = tasks.check_task_guard(
        ctx,
        stage=stage,
        initial_steering_seq=ctx.get("_initialSteeringSeq"),
        initial_selection=ctx.get("_initialSelection", tasks._UNSET),
    )
    if abort is not None:
        code = str(abort.get("code") or "SCOPE_CHANGED").upper()
        status = str(abort.get("status") or "stale_target")
        msg = str(abort.get("summary") or "提交边界校验未通过，已放弃本次写入。")
        return _err(code, msg, stage=stage, data={"code": code, "status": status}, extra={"status": status})
    return None


def _cand_key(ctx: dict[str, Any]) -> tuple[str, str]:
    pid = str(ctx.get("projectId") or "").strip()
    sid = str(ctx.get("sessionId") or ctx.get("turnId") or ctx.get("runId") or "default").strip()
    return pid, sid


def _save_candidate(
    ctx: dict[str, Any],
    *,
    recipe: dict[str, Any],
    qa: dict[str, Any] | None,
    existing_id: str = "",
    qa_failed: bool = True,
) -> str:
    pid, sid = _cand_key(ctx)
    if not pid:
        return ""
    cid = str(existing_id or "").strip() or f"spcand_{uuid.uuid4().hex[:10]}"
    now = time.monotonic()
    with _CAND_LOCK:
        expired = [k for k, v in _CAND_STORE.items() if now - float(v.get("ts") or 0.0) > _CAND_TTL_SEC]
        for k in expired:
            _CAND_STORE.pop(k, None)
        while len(_CAND_STORE) >= _CAND_MAX_TOTAL:
            _CAND_STORE.popitem(last=False)
        _CAND_STORE[(pid, sid, cid)] = {
            "candidateId": cid,
            "recipe": copy.deepcopy(recipe),
            "qa": copy.deepcopy(qa),
            "qaFailed": bool(qa_failed),
            "qaRequired": bool(qa_failed),
            "ts": now,
        }
    return cid


def _load_candidate(ctx: dict[str, Any], cid: str) -> dict[str, Any] | None:
    pid, sid = _cand_key(ctx)
    if not pid or not cid:
        return None
    with _CAND_LOCK:
        rec = _CAND_STORE.get((pid, sid, cid.strip()))
        return copy.deepcopy(rec) if isinstance(rec, dict) else None


def _delete_candidate(ctx: dict[str, Any], cid: str) -> None:
    pid, sid = _cand_key(ctx)
    if not pid or not cid:
        return
    with _CAND_LOCK:
        _CAND_STORE.pop((pid, sid, cid.strip()), None)


def _encode_undo_token(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return "spriteundo:" + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_undo_token(token: Any) -> dict[str, Any]:
    if not isinstance(token, str) or not token.startswith("spriteundo:"):
        raise ValueError("无效的 2D 资产撤销凭据。")
    body = token[len("spriteundo:") :]
    pad = "=" * ((4 - len(body) % 4) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode((body + pad).encode("ascii")).decode("utf-8"))
    except Exception as exc:
        raise ValueError("2D 资产撤销凭据已损坏。") from exc
    if not isinstance(data, dict) or data.get("kind") not in ("sprite_create", "sprite_iterate"):
        raise ValueError("不支持的 2D 资产撤销类型。")
    return data


def _snapshot_manifest(base_dir: Path, project_root: Path) -> list[dict[str, Any]]:
    root_res = project_root.resolve()
    entries: list[dict[str, Any]] = []
    for item in sorted(base_dir.rglob("*"), key=lambda p: p.as_posix()):
        if item.is_symlink():
            raise PermissionError(f"产物目录中出现非法符号链接：{item.name}")
        if not item.is_file():
            continue
        raw = item.read_bytes()
        entries.append(
            {
                "relPath": item.relative_to(root_res).as_posix(),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "size": len(raw),
            }
        )
    return entries


def _verify_published_manifest(
    *,
    project_root: Path,
    export_dir_rel: str,
    manifest: list[dict[str, Any]],
    asset_id: str,
    stage: str,
) -> tuple[list[Path] | None, Path | None, dict[str, Any] | None]:
    """Verify exact SHA-256 integrity and zero extra user files inside export_dir before overwrite or undo deletion."""
    if not isinstance(manifest, list) or not manifest:
        return None, None, _err("MISSING_ARTIFACT_MANIFEST", f"资产 {asset_id} 缺少产物清单，已拒绝删除。", stage=stage)
    try:
        target_dir = _resolve_safe_path(project_root, export_dir_rel)
    except PermissionError as exc:
        return None, None, _err("PATH_OUT_OF_SCOPE", str(exc), stage=stage)

    root_res = project_root.resolve()
    expected: dict[str, dict[str, Any]] = {}
    for entry in manifest:
        rel = str(entry.get("relPath") or "").strip().replace("\\", "/")
        sha = str(entry.get("sha256") or "").strip().lower()
        sz = entry.get("size")
        if not rel or not sha or not isinstance(sz, int) or sz < 0:
            return None, None, _err("MISSING_ARTIFACT_MANIFEST", f"资产 {asset_id} 产物清单不完整。", stage=stage)
        expected[rel] = {"sha256": sha, "size": sz}

    if not target_dir.exists():
        return [], target_dir, None

    actual: dict[str, Path] = {}
    extra: list[str] = []
    for item in sorted(target_dir.rglob("*"), key=lambda p: p.as_posix()):
        if item.is_symlink():
            extra.append(item.relative_to(root_res).as_posix())
            continue
        if item.is_file():
            rel = item.relative_to(root_res).as_posix()
            actual[rel] = item
            if rel not in expected:
                extra.append(rel)

    if extra:
        return None, None, _err(
            "EXTRA_USER_FILES_PRESENT",
            f"目录中存在非本次生成的用户文件（{', '.join(extra[:6])}），已拒绝覆盖或删除。",
            stage=stage,
            data={"assetId": asset_id, "extraFiles": extra},
        )

    modified: list[str] = []
    verified_paths: list[Path] = []
    for rel, exp in expected.items():
        fpath = actual.get(rel)
        if fpath is None:
            modified.append(f"{rel} (missing)")
            continue
        raw = fpath.read_bytes()
        if len(raw) != exp["size"] or hashlib.sha256(raw).hexdigest() != exp["sha256"]:
            modified.append(rel)
            continue
        verified_paths.append(fpath)

    if modified:
        return None, None, _err(
            "MANUAL_ARTIFACT_MODIFIED",
            f"检测到产物已被人工修改或缺失（{', '.join(modified[:6])}），已拒绝自动修改/撤回并保留现场。",
            stage=stage,
            data={"assetId": asset_id, "modifiedFiles": modified},
        )
    return verified_paths, target_dir, None


def _default_export_dir(ctx: dict[str, Any], category: str, slug: str, job_id: str) -> str:
    ek = str(ctx.get("engineKind") or "web").strip().lower()
    if ek == "roblox":
        return f".gamecraft/assets/{category}/{slug}_{job_id[:6]}"
    return f"assets/{category}/{slug}_{job_id[:6]}"


def _publish_staged_files(
    *,
    project_root: Path,
    tmp_dir: Path,
    export_dir: Path,
    snapshot_dir: Path,
    prior_manifest: list[dict[str, Any]] | None,
) -> tuple[list[dict[str, Any]], int]:
    """Copy staged verified files to immutable snapshot_dir AND export_dir; clean obsolete prior files if safe."""
    root_res = project_root.resolve()
    staged_files = [p for p in sorted(tmp_dir.rglob("*"), key=lambda x: x.as_posix()) if p.is_file()]

    # Verify target paths in export_dir don't clobber unrelated existing files on fresh create
    if prior_manifest is None and export_dir.exists():
        for sf in staged_files:
            rel_sub = sf.relative_to(tmp_dir)
            dest = export_dir / rel_sub
            if dest.exists():
                raise FileExistsError(f"目标文件已存在，拒绝覆写：{dest.relative_to(root_res).as_posix()}")

    snapshot_dir.mkdir(parents=True, exist_ok=True)
    export_dir.mkdir(parents=True, exist_ok=True)

    new_rel_set: set[str] = set()
    published_manifest: list[dict[str, Any]] = []
    total_bytes = 0
    for sf in staged_files:
        rel_sub = sf.relative_to(tmp_dir)
        snap_dest = snapshot_dir / rel_sub
        snap_dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sf, snap_dest)

        exp_dest = export_dir / rel_sub
        exp_dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sf, exp_dest)
        raw = exp_dest.read_bytes()
        rel_pos = exp_dest.relative_to(root_res).as_posix()
        new_rel_set.add(rel_pos)
        total_bytes += len(raw)
        published_manifest.append(
            {
                "relPath": rel_pos,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "size": len(raw),
            }
        )

    # Remove files that belonged strictly to prior version and are no longer in new version
    if prior_manifest:
        for old_entry in prior_manifest:
            old_rel = str(old_entry.get("relPath") or "")
            if old_rel and old_rel not in new_rel_set:
                try:
                    old_abs = _resolve_safe_path(project_root, old_rel)
                    if old_abs.is_file():
                        old_abs.unlink(missing_ok=True)
                except (PermissionError, OSError):
                    pass

    return published_manifest, total_bytes


def _handle_capabilities(ctx: dict[str, Any]) -> dict[str, Any]:
    ek = str(ctx.get("engineKind") or "web").strip().lower()
    budget = resolve_engine_budget(ek, total_bytes=0, max_dimension=0)
    data = {
        "ok": True,
        "installed": True,
        "accessible": True,
        "schemaVersion": SCHEMA_VERSION,
        "backends": {"pillow": True, "numpy": True, "opencv": True},
        "supportedOutputs": ["png", "web_atlas", "aseprite", "godot", "tiled", "web_json"],
        "supportedMapKinds": ["autotile", "parallax", "layout"],
        "limits": {
            "maxPixelSpecSize": MAX_PIXELSPEC_SIZE,
            "maxInputFrameSize": MAX_INPUT_FRAME_SIZE,
            "maxAtlasSize": MAX_ATLAS_SIZE,
            "maxFrames": MAX_FRAMES,
            "maxLayers": MAX_LAYERS,
            "maxLayoutDim": MAX_LAYOUT_DIM,
        },
        "arbitraryScriptExecution": False,
        "engineBudget": budget,
    }
    return _ok(
        "本地 2D 精灵与瓦片引擎就绪（Pillow + NumPy + OpenCV，零外部生图依赖）。",
        data,
        mutated=False,
        verified=True,
        status="ok",
        extra=data,
    )


def _handle_qa(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    key_err = _check_keys(args, _QA_ALLOWED_KEYS, "sprite.qa")
    if key_err is not None:
        return key_err
    pid, project_root, scope_err = _resolve_scope(ctx, require_root=True)
    if scope_err is not None or project_root is None:
        return scope_err or _err("SCOPE_CHANGED", "缺少工程作用域。")

    raw_path = str(args.get("path") or "").strip()
    raw_aid = str(args.get("assetId") or "").strip()
    if not raw_path and not raw_aid:
        return _err("INVALID_ARGUMENT", "必须提供 path 或 assetId。", stage="sprite.qa")

    profile = str(args.get("profile") or "pixel").strip().lower()
    if profile not in ("pixel", "hd2d", "tileset"):
        return _err("INVALID_ARGUMENT", f"不支持的 profile：{profile!r}", stage="sprite.qa")
    max_colors = int(args.get("maxColors", DEFAULT_PIXEL_QA_MAX_COLORS))

    target_paths: list[Path] = []
    asset_meta: dict[str, Any] | None = None
    if raw_aid:
        try:
            store = _store(ctx)
        except Exception as exc:
            return _err("STORE_UNAVAILABLE", str(exc), stage="sprite.qa")
        asset, denied = store.check_access(raw_aid, pid)
        if denied is not None or asset is None:
            return _err(str((denied or {}).get("code") or "ASSET_NOT_FOUND"), str((denied or {}).get("message") or "访问被拒"), stage="sprite.qa")
        asset_meta = asset
        out_paths = asset.get("outputPaths") or {}
        rels: list[str] = []
        if isinstance(out_paths.get("pngPaths"), list):
            rels.extend(out_paths["pngPaths"])
        elif isinstance(out_paths.get("atlasPath"), str):
            rels.append(out_paths["atlasPath"])
        elif isinstance(out_paths.get("tilesetPng"), str):
            rels.append(out_paths["tilesetPng"])
        elif isinstance(out_paths.get("layers"), list):
            rels.extend(out_paths["layers"])
        for r in rels:
            try:
                target_paths.append(_resolve_safe_path(project_root, str(r)))
            except PermissionError as exc:
                return _err("PATH_OUT_OF_SCOPE", str(exc), stage="sprite.qa")
    else:
        try:
            tp = _resolve_safe_path(project_root, raw_path)
        except PermissionError as exc:
            return _err("PATH_OUT_OF_SCOPE", str(exc), stage="sprite.qa")
        if not tp.is_file():
            return _err("FILE_NOT_FOUND", f"未找到图像文件：{raw_path}", stage="sprite.qa")
        target_paths.append(tp)
        # Reverse-match managed 2D asset in active project so in-place iteration needs no extra directory hunts
        rel_norm = tp.relative_to(project_root.resolve()).as_posix()
        try:
            store = _store(ctx)
            for cand_asset in store.list_assets(project_id=pid):
                if cand_asset.get("archived"):
                    continue
                cand_paths: set[str] = set()
                if isinstance(cand_asset.get("previewPath"), str):
                    cand_paths.add(cand_asset["previewPath"].replace("\\", "/"))
                for art in cand_asset.get("generatedArtifacts") or []:
                    if isinstance(art, dict) and isinstance(art.get("relPath"), str):
                        cand_paths.add(art["relPath"].replace("\\", "/"))
                op = cand_asset.get("outputPaths") if isinstance(cand_asset.get("outputPaths"), dict) else {}
                for val in op.values():
                    if isinstance(val, str):
                        cand_paths.add(val.replace("\\", "/"))
                    elif isinstance(val, list):
                        for item in val:
                            if isinstance(item, str):
                                cand_paths.add(item.replace("\\", "/"))
                if rel_norm in cand_paths:
                    asset_meta = cand_asset
                    break
        except Exception:
            pass

    images = []
    for tp in target_paths:
        ok_png, png_err, _ = audit_png_integrity(tp)
        if not ok_png:
            return _err("INVALID_IMAGE", png_err, stage="sprite.qa", data={"path": tp.relative_to(project_root).as_posix()})
        images.append(safe_open_image(tp, max_dim=MAX_ATLAS_SIZE))

    qa_rep = audit_sprite_frames(images, profile=profile, max_colors=max_colors)
    if profile == "tileset" and len(images) == 1:
        qa_rep["horizontalSeam"] = audit_horizontal_seam(images[0])
    data: dict[str, Any] = {
        "ok": qa_rep["passed"],
        "passed": qa_rep["passed"],
        "qa": qa_rep,
        "paths": [p.relative_to(project_root).as_posix() for p in target_paths],
    }
    if asset_meta is not None:
        data["assetId"] = asset_meta["assetId"]
        data["versionId"] = asset_meta["versionId"]
        if asset_meta.get("title"):
            data["title"] = str(asset_meta["title"])
        if asset_meta.get("exportDir"):
            data["exportDir"] = str(asset_meta["exportDir"])
        spec_obj = asset_meta.get("spec") if isinstance(asset_meta.get("spec"), dict) else None
        has_layers = bool(spec_obj and isinstance(spec_obj.get("layers"), list) and spec_obj["layers"])
        data["canIterateInPlace"] = has_layers
        if spec_obj is not None:
            if isinstance(spec_obj.get("layers"), list):
                data["layerNames"] = [str(ly.get("name") or "") for ly in spec_obj["layers"] if isinstance(ly, dict)]
            if isinstance(spec_obj.get("frames"), list):
                data["frameNames"] = [str(fr.get("name") or "") for fr in spec_obj["frames"] if isinstance(fr, dict)]
            if isinstance(spec_obj.get("palette"), dict):
                data["palette"] = copy.deepcopy(spec_obj["palette"])
    summary = f"2D 资产 QA {'通过' if qa_rep['passed'] else '未通过'}（{len(target_paths)} 文件，{len(qa_rep['errors'])} 错误，{len(qa_rep['warnings'])} 告警）。"
    return _ok(summary, data, mutated=False, verified=bool(qa_rep["passed"]), status="verified" if qa_rep["passed"] else "qa_failed", extra=data)


def _handle_render_spec_sync(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if "_initialSteeringSeq" not in ctx:
        ctx["_initialSteeringSeq"] = tasks.read_steering_seq(ctx)
    if "_initialSelection" not in ctx and "selection" in ctx:
        ctx["_initialSelection"] = copy.deepcopy(ctx["selection"])

    key_err = _check_keys(args, _RENDER_SPEC_ALLOWED_KEYS, "sprite.render_spec")
    if key_err is not None:
        return key_err

    pid, project_root, scope_err = _resolve_scope(ctx, require_root=True)
    if scope_err is not None or project_root is None:
        return scope_err or _err("SCOPE_CHANGED", "缺少工程作用域。")

    boundary_err = _check_commit_boundary(ctx, "sprite.render_spec")
    if boundary_err is not None:
        return boundary_err

    try:
        store = _store(ctx)
    except Exception as exc:
        return _err("STORE_UNAVAILABLE", str(exc), stage="sprite.render_spec")

    req_cand_id = str(args.get("candidateId") or "").strip()
    req_asset_id = str(args.get("assetId") or "").strip()
    req_base_ver = str(args.get("baseVersion") or "").strip()
    effective_args: dict[str, Any] = copy.deepcopy(args)
    loaded_cand: dict[str, Any] | None = None
    existing_asset: dict[str, Any] | None = None
    patch_issues: list[str] = []

    if req_cand_id:
        loaded_cand = _load_candidate(ctx, req_cand_id)
        if loaded_cand is None:
            return _err("CANDIDATE_NOT_FOUND", f"未找到失败候选：{req_cand_id}", stage="sprite.render_spec")
        effective_args, patch_issues = apply_pixelspec_patches(loaded_cand["recipe"], args)
        if effective_args.get("assetId") and not req_asset_id:
            req_asset_id = str(effective_args["assetId"])
        if effective_args.get("baseVersion") and not req_base_ver:
            req_base_ver = str(effective_args["baseVersion"])
    elif req_asset_id:
        if not req_base_ver:
            return _err("INVALID_ARGUMENT", "同资产原位迭代必须提供 baseVersion。", stage="sprite.render_spec")
        existing_asset, denied = store.check_access(req_asset_id, pid)
        if denied is not None or existing_asset is None:
            return _err(str((denied or {}).get("code") or "ASSET_NOT_FOUND"), str((denied or {}).get("message") or "访问被拒"), stage="sprite.render_spec")
        cur_vid = str(existing_asset.get("versionId") or "")
        if req_base_ver != cur_vid:
            return _err(
                "VERSION_CONFLICT",
                f"资产版本已变化（传入 baseVersion={req_base_ver}，当前 versionId={cur_vid}）。",
                stage="sprite.render_spec",
                data={"assetId": req_asset_id, "baseVersion": req_base_ver, "currentVersionId": cur_vid},
            )
        base_spec = existing_asset.get("spec")
        if not isinstance(base_spec, dict):
            return _err("SPEC_NOT_FOUND", f"资产 {req_asset_id} 缺少可迭代的 PixelSpec。", stage="sprite.render_spec")
        effective_args, patch_issues = apply_pixelspec_patches(base_spec, args)
        effective_args["assetId"] = req_asset_id
        effective_args["baseVersion"] = req_base_ver
        if not effective_args.get("exportDir"):
            effective_args["exportDir"] = existing_asset.get("exportDir")

    if req_asset_id and existing_asset is None:
        existing_asset, denied = store.check_access(req_asset_id, pid)
        if denied is not None or existing_asset is None:
            return _err(str((denied or {}).get("code") or "ASSET_NOT_FOUND"), str((denied or {}).get("message") or "访问被拒"), stage="sprite.render_spec")
        if req_base_ver and req_base_ver != str(existing_asset.get("versionId") or ""):
            return _err("VERSION_CONFLICT", "资产版本已变化，请重新读取。", stage="sprite.render_spec")

    run_qa = bool(args.get("runQa", effective_args.get("runQa", True)))
    if loaded_cand is not None and loaded_cand.get("qaRequired") and not run_qa:
        return _err(
            "QA_REVALIDATION_REQUIRED",
            "该失败候选必须通过 QA 复检，禁止以 runQa=False 跳过 QA 转正。",
            stage="sprite.render_spec",
            data={"candidateId": req_cand_id},
        )

    if patch_issues:
        return _err("INVALID_ARGUMENT", "; ".join(patch_issues), stage="sprite.render_spec")

    try:
        spec = normalize_pixelspec(effective_args)
    except ValueError as exc:
        return _err("INVALID_ARGUMENT", str(exc), stage="sprite.render_spec")

    job_id = uuid.uuid4().hex[:10]
    slug = sanitize_slug(spec["title"], "sprite")
    raw_export_dir = str(effective_args.get("exportDir") or "").strip() or (
        str(existing_asset.get("exportDir") or "") if existing_asset else _default_export_dir(ctx, "sprites", slug, job_id)
    )
    try:
        export_dir = _resolve_safe_path(project_root, raw_export_dir)
    except PermissionError as exc:
        return _err("PATH_OUT_OF_SCOPE", str(exc), stage="sprite.render_spec")
    export_dir_rel = export_dir.relative_to(project_root.resolve()).as_posix()

    # If iterating in-place, ensure user hasn't manually modified published files on disk!
    if existing_asset is not None:
        _, _, mod_err = _verify_published_manifest(
            project_root=project_root,
            export_dir_rel=str(existing_asset.get("exportDir") or export_dir_rel),
            manifest=existing_asset.get("generatedArtifacts") or [],
            asset_id=req_asset_id,
            stage="sprite.render_spec",
        )
        if mod_err is not None:
            return mod_err

    tmp_root = project_root / ".gamecraft" / ".tmp"
    tmp_dir = tmp_root / f"sprite_{job_id}"
    try:
        tmp_dir.mkdir(parents=True, exist_ok=True)
        named_frames = render_pixelspec_frames(spec)
        expected_wh = (spec["width"] * spec["scale"], spec["height"] * spec["scale"])
        profile = str(effective_args.get("profile") or "pixel").strip().lower()
        max_colors = int(effective_args.get("maxColors", DEFAULT_PIXEL_QA_MAX_COLORS))

        qa_rep = audit_sprite_frames(
            [im for _, im in named_frames],
            profile=profile,
            max_colors=max_colors,
            expected_size=expected_wh,
        )
        if run_qa and not qa_rep["passed"]:
            cand_id = _save_candidate(ctx, recipe=effective_args, qa=qa_rep, existing_id=req_cand_id, qa_failed=True)
            return _err(
                "QA_FAILED",
                f"2D 像素 QA 未通过：{'; '.join(qa_rep['errors'][:3])}",
                stage="sprite.render_spec",
                data={"candidateId": cand_id, "qa": qa_rep, "localSaved": False},
            )

        # Write staged PNGs + recipe.json + optional sheet if multi-frame
        png_rels: list[str] = []
        for fname, im in named_frames:
            fp = tmp_dir / f"{fname}.png"
            im.save(fp, format="PNG")
            ok_png, png_err, _ = audit_png_integrity(fp, expected_size=expected_wh)
            if not ok_png:
                return _err("PREVIEW_INVALID", png_err, stage="sprite.render_spec")
            png_rels.append(f"{export_dir_rel}/{fname}.png")

        atlas_rel = ""
        anim_rel = ""
        if len(named_frames) > 1:
            atlas_im, rects = pack_uniform_atlas(named_frames)
            atlas_fp = tmp_dir / "sheet.png"
            atlas_im.save(atlas_fp, format="PNG")
            ok_at, at_err, _ = audit_png_integrity(atlas_fp, expected_size=atlas_im.size)
            if not ok_at:
                return _err("PREVIEW_INVALID", at_err, stage="sprite.render_spec")
            anim_doc = build_web_animation_json(
                title=spec["title"],
                sheet_filename="sheet.png",
                atlas_size=atlas_im.size,
                frame_rects=rects,
            )
            (tmp_dir / "animation.json").write_text(json.dumps(anim_doc, ensure_ascii=False, indent=2), encoding="utf-8")
            atlas_rel = f"{export_dir_rel}/sheet.png"
            anim_rel = f"{export_dir_rel}/animation.json"

        (tmp_dir / "pixelspec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

        # Mandatory pre-publish commit boundary re-check!
        boundary_err = _check_commit_boundary(ctx, "sprite.render_spec")
        if boundary_err is not None:
            return boundary_err

        asset_id = req_asset_id or f"sp2d_{uuid.uuid4().hex[:10]}"
        next_rev = (int(existing_asset.get("revision") or 1) + 1) if existing_asset else 1
        version_id = f"spv_{next_rev}_{uuid.uuid4().hex[:6]}"
        snap_dir = project_root / ".gamecraft" / "assets" / "sprite2d" / asset_id / version_id
        snap_dir_rel = snap_dir.relative_to(project_root.resolve()).as_posix()

        try:
            manifest, total_bytes = _publish_staged_files(
                project_root=project_root,
                tmp_dir=tmp_dir,
                export_dir=export_dir,
                snapshot_dir=snap_dir,
                prior_manifest=(existing_asset.get("generatedArtifacts") if existing_asset else None),
            )
        except FileExistsError as exc:
            return _err("FILE_ALREADY_EXISTS", str(exc), stage="sprite.render_spec")

        output_paths: dict[str, Any] = {
            "pngPaths": png_rels,
            "specPath": f"{export_dir_rel}/pixelspec.json",
        }
        if atlas_rel:
            output_paths["atlasPath"] = atlas_rel
            output_paths["animationJson"] = anim_rel
        preview_rel = png_rels[0]

        if existing_asset is not None:
            upd = store.update_asset_version(
                asset_id,
                expected_version_id=req_base_ver,
                project_id=pid,
                title=spec["title"],
                spec=spec,
                export_dir=export_dir_rel,
                output_paths=output_paths,
                preview_path=preview_rel,
                generated_artifacts=manifest,
                snapshot_dir=snap_dir_rel,
                qa_summary=qa_rep,
                version_id=version_id,
            )
            if not upd.get("ok"):
                return _err(str(upd.get("code") or "VERSION_CONFLICT"), str(upd.get("message") or "版本更新失败"), stage="sprite.render_spec")
            undo_token = _encode_undo_token(
                {
                    "kind": "sprite_iterate",
                    "assetId": asset_id,
                    "projectId": pid,
                    "targetVersionId": req_base_ver,
                    "expectedVersionId": version_id,
                    "exportDir": export_dir_rel,
                    "snapshotDir": snap_dir_rel,
                    "generatedArtifacts": manifest,
                }
            )
            iterated = True
            prev_vid = req_base_ver
        else:
            store.create_asset(
                project_id=pid,
                kind="pixelspec",
                title=spec["title"],
                spec=spec,
                export_dir=export_dir_rel,
                output_paths=output_paths,
                preview_path=preview_rel,
                generated_artifacts=manifest,
                snapshot_dir=snap_dir_rel,
                qa_summary=qa_rep,
                asset_id=asset_id,
                version_id=version_id,
            )
            undo_token = _encode_undo_token(
                {
                    "kind": "sprite_create",
                    "assetId": asset_id,
                    "projectId": pid,
                    "expectedVersionId": version_id,
                    "exportDir": export_dir_rel,
                    "snapshotDir": snap_dir_rel,
                    "generatedArtifacts": manifest,
                }
            )
            iterated = False
            prev_vid = ""

        if req_cand_id:
            _delete_candidate(ctx, req_cand_id)

        budget = resolve_engine_budget(str(ctx.get("engineKind") or "web"), total_bytes=total_bytes, max_dimension=max(expected_wh))
        data: dict[str, Any] = {
            "ok": True,
            "title": spec["title"],
            "assetId": asset_id,
            "versionId": version_id,
            **({"previousVersionId": prev_vid} if iterated else {}),
            **({"candidateId": req_cand_id, "recoveredFromCandidateId": req_cand_id} if req_cand_id else {}),
            "iteratedInPlace": iterated,
            "canIterateInPlace": True,
            "layerNames": [ly["name"] for ly in spec["layers"]],
            "frameNames": [fr["name"] for fr in spec["frames"]],
            "paletteKeys": sorted((spec.get("palette") or {}).keys()),
            "exportDir": export_dir_rel,
            "pngPaths": png_rels,
            "previewPath": preview_rel,
            "outputPaths": output_paths,
            "qa": qa_rep,
            "engineBudget": budget,
            "localSaved": True,
        }
        summary = (
            f"已在原 2D 资产 {asset_id} 迭代生成新版本 {version_id}（{len(png_rels)} 帧，QA 通过）。"
            if iterated
            else f"已确定性渲染 2D 精灵「{spec['title']}」（{asset_id}，{len(png_rels)} 帧，{expected_wh[0]}x{expected_wh[1]}，QA 通过）。"
        )
        return _ok(summary, data, mutated=True, verified=True, status="verified", extra={**data, "undoToken": undo_token})
    finally:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        try:
            if tmp_root.is_dir() and not any(tmp_root.iterdir()):
                tmp_root.rmdir()
        except OSError:
            pass


def _handle_process_sheet_sync(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if "_initialSteeringSeq" not in ctx:
        ctx["_initialSteeringSeq"] = tasks.read_steering_seq(ctx)

    key_err = _check_keys(args, _PROCESS_SHEET_ALLOWED_KEYS, "sprite.process_sheet")
    if key_err is not None:
        return key_err

    pid, project_root, scope_err = _resolve_scope(ctx, require_root=True)
    if scope_err is not None or project_root is None:
        return scope_err or _err("SCOPE_CHANGED", "缺少工程作用域。")

    boundary_err = _check_commit_boundary(ctx, "sprite.process_sheet")
    if boundary_err is not None:
        return boundary_err

    title = str(args.get("title") or args.get("name") or "").strip()[:80]
    if not title:
        return _err("INVALID_ARGUMENT", "缺少资产标题 title。", stage="sprite.process_sheet")

    try:
        store = _store(ctx)
    except Exception as exc:
        return _err("STORE_UNAVAILABLE", str(exc), stage="sprite.process_sheet")

    raw_inputs = args.get("inputPaths")
    source_aid = str(args.get("sourceAssetId") or "").strip()
    input_files: list[Path] = []
    if source_aid:
        src_asset, denied = store.check_access(source_aid, pid)
        if denied is not None or src_asset is None:
            return _err(str((denied or {}).get("code") or "ASSET_NOT_FOUND"), str((denied or {}).get("message") or "访问被拒"), stage="sprite.process_sheet")
        for r in (src_asset.get("outputPaths") or {}).get("pngPaths") or []:
            try:
                input_files.append(_resolve_safe_path(project_root, str(r)))
            except PermissionError as exc:
                return _err("PATH_OUT_OF_SCOPE", str(exc), stage="sprite.process_sheet")
    elif isinstance(raw_inputs, list) and raw_inputs:
        for rp in raw_inputs:
            try:
                p = _resolve_safe_path(project_root, str(rp))
            except PermissionError as exc:
                return _err("PATH_OUT_OF_SCOPE", str(exc), stage="sprite.process_sheet")
            if not p.is_file():
                return _err("FILE_NOT_FOUND", f"输入帧不存在：{rp}", stage="sprite.process_sheet")
            input_files.append(p)
    else:
        return _err("INVALID_ARGUMENT", "必须提供 inputPaths 或 sourceAssetId。", stage="sprite.process_sheet")

    named_raw = []
    try:
        if len(input_files) == 1 and isinstance(args.get("frameGrid"), dict):
            sheet_im = safe_open_image(input_files[0], max_dim=MAX_ATLAS_SIZE)
            named_raw = slice_grid_sheet(sheet_im, args["frameGrid"].get("cols", 1), args["frameGrid"].get("rows", 1))
        else:
            if len(input_files) > MAX_FRAMES:
                return _err("INVALID_ARGUMENT", f"输入帧数超过上限 {MAX_FRAMES}。", stage="sprite.process_sheet")
            for idx, fp in enumerate(input_files):
                im = safe_open_image(fp, max_dim=MAX_INPUT_FRAME_SIZE)
                named_raw.append((sanitize_slug(fp.stem, f"frame_{idx}"), im))
    except ValueError as exc:
        return _err("INVALID_ARGUMENT", str(exc), stage="sprite.process_sheet")

    job_id = uuid.uuid4().hex[:10]
    slug = sanitize_slug(title, "sheet")
    raw_out_dir = str(args.get("outputDir") or args.get("exportDir") or "").strip() or _default_export_dir(ctx, "sprites", slug, job_id)
    try:
        export_dir = _resolve_safe_path(project_root, raw_out_dir)
    except PermissionError as exc:
        return _err("PATH_OUT_OF_SCOPE", str(exc), stage="sprite.process_sheet")
    export_dir_rel = export_dir.relative_to(project_root.resolve()).as_posix()

    tmp_root = project_root / ".gamecraft" / ".tmp"
    tmp_dir = tmp_root / f"sprite_{job_id}"
    try:
        tmp_dir.mkdir(parents=True, exist_ok=True)
        try:
            processed, cell_size = process_sprite_frames(
                named_raw,
                key_background=args.get("keyBackground"),
                max_colors=args.get("maxColors"),
                outline=args.get("outline"),
                align_anchor=str(args.get("alignAnchor") or "bottom_center"),
                binary_alpha=bool(args.get("binaryAlpha", True)),
            )
            atlas_im, rects = pack_uniform_atlas(
                processed,
                padding=int(args.get("padding", 0)),
                max_cols=args.get("maxCols"),
            )
        except ValueError as exc:
            return _err("INVALID_ARGUMENT", str(exc), stage="sprite.process_sheet")

        profile = str(args.get("profile") or "pixel").strip().lower()
        max_colors = int(args.get("maxColors") or DEFAULT_PIXEL_QA_MAX_COLORS)
        qa_rep = audit_sprite_frames([im for _, im in processed], profile=profile, max_colors=max_colors, expected_size=cell_size)
        if bool(args.get("runQa", True)) and not qa_rep["passed"]:
            return _err("QA_FAILED", f"精灵表 QA 未通过：{'; '.join(qa_rep['errors'][:3])}", stage="sprite.process_sheet", data={"qa": qa_rep})

        sheet_fp = tmp_dir / "sheet.png"
        atlas_im.save(sheet_fp, format="PNG")
        ok_png, png_err, _ = audit_png_integrity(sheet_fp, expected_size=atlas_im.size)
        if not ok_png:
            return _err("PREVIEW_INVALID", png_err, stage="sprite.process_sheet")

        fps = int(args.get("fps", 8))
        loop = bool(args.get("loop", True))
        anchor = str(args.get("alignAnchor") or "bottom_center")
        formats = args.get("exportFormats") or ["web_atlas"]
        if not isinstance(formats, list):
            return _err("INVALID_ARGUMENT", "exportFormats 必须为数组。", stage="sprite.process_sheet")

        meta_paths: dict[str, str] = {}
        if "web_atlas" in formats:
            anim_doc = build_web_animation_json(
                title=title,
                sheet_filename="sheet.png",
                atlas_size=atlas_im.size,
                frame_rects=rects,
                fps=fps,
                loop=loop,
                anchor=anchor,
            )
            (tmp_dir / "animation.json").write_text(json.dumps(anim_doc, ensure_ascii=False, indent=2), encoding="utf-8")
            meta_paths["web_atlas"] = f"{export_dir_rel}/animation.json"
        if "aseprite" in formats:
            ase_doc = build_aseprite_json(sheet_filename="sheet.png", atlas_size=atlas_im.size, frame_rects=rects, fps=fps)
            (tmp_dir / "aseprite.json").write_text(json.dumps(ase_doc, ensure_ascii=False, indent=2), encoding="utf-8")
            meta_paths["aseprite"] = f"{export_dir_rel}/aseprite.json"
        if "godot" in formats:
            tres_txt = build_godot_spriteframes_tres(sheet_filename="sheet.png", frame_rects=rects, fps=fps, loop=loop)
            (tmp_dir / "sprite_frames.tres").write_text(tres_txt, encoding="utf-8")
            meta_paths["godot"] = f"{export_dir_rel}/sprite_frames.tres"

        boundary_err = _check_commit_boundary(ctx, "sprite.process_sheet")
        if boundary_err is not None:
            return boundary_err

        asset_id = f"sp2d_{uuid.uuid4().hex[:10]}"
        version_id = f"spv_1_{uuid.uuid4().hex[:6]}"
        snap_dir = project_root / ".gamecraft" / "assets" / "sprite2d" / asset_id / version_id
        snap_dir_rel = snap_dir.relative_to(project_root.resolve()).as_posix()

        try:
            manifest, total_bytes = _publish_staged_files(
                project_root=project_root,
                tmp_dir=tmp_dir,
                export_dir=export_dir,
                snapshot_dir=snap_dir,
                prior_manifest=None,
            )
        except FileExistsError as exc:
            return _err("FILE_ALREADY_EXISTS", str(exc), stage="sprite.process_sheet")

        atlas_rel = f"{export_dir_rel}/sheet.png"
        output_paths = {"atlasPath": atlas_rel, "metadataPaths": meta_paths}
        store.create_asset(
            project_id=pid,
            kind="sheet",
            title=title,
            spec={"title": title, "fps": fps, "loop": loop, "anchor": anchor, "frameCount": len(processed)},
            export_dir=export_dir_rel,
            output_paths=output_paths,
            preview_path=atlas_rel,
            generated_artifacts=manifest,
            snapshot_dir=snap_dir_rel,
            qa_summary=qa_rep,
            asset_id=asset_id,
            version_id=version_id,
        )
        undo_token = _encode_undo_token(
            {
                "kind": "sprite_create",
                "assetId": asset_id,
                "projectId": pid,
                "expectedVersionId": version_id,
                "exportDir": export_dir_rel,
                "snapshotDir": snap_dir_rel,
                "generatedArtifacts": manifest,
            }
        )
        budget = resolve_engine_budget(str(ctx.get("engineKind") or "web"), total_bytes=total_bytes, max_dimension=max(atlas_im.size))
        data = {
            "ok": True,
            "title": title,
            "assetId": asset_id,
            "versionId": version_id,
            "exportDir": export_dir_rel,
            "atlasPath": atlas_rel,
            "atlasSize": list(atlas_im.size),
            "cellSize": list(cell_size),
            "frameCount": len(processed),
            "metadataPaths": meta_paths,
            "qa": qa_rep,
            "engineBudget": budget,
            "localSaved": True,
        }
        return _ok(
            f"已完成精灵表后处理与打包「{title}」（{len(processed)} 帧，图集 {atlas_im.size[0]}x{atlas_im.size[1]}，原输入文件未修改）。",
            data,
            mutated=True,
            verified=True,
            status="verified",
            extra={**data, "undoToken": undo_token},
        )
    finally:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        try:
            if tmp_root.is_dir() and not any(tmp_root.iterdir()):
                tmp_root.rmdir()
        except OSError:
            pass


def _handle_build_map_assets_sync(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if "_initialSteeringSeq" not in ctx:
        ctx["_initialSteeringSeq"] = tasks.read_steering_seq(ctx)

    key_err = _check_keys(args, _BUILD_MAP_ALLOWED_KEYS, "sprite.build_map_assets")
    if key_err is not None:
        return key_err

    pid, project_root, scope_err = _resolve_scope(ctx, require_root=True)
    if scope_err is not None or project_root is None:
        return scope_err or _err("SCOPE_CHANGED", "缺少工程作用域。")

    boundary_err = _check_commit_boundary(ctx, "sprite.build_map_assets")
    if boundary_err is not None:
        return boundary_err

    kind = str(args.get("kind") or "").strip().lower()
    if kind not in ("autotile", "parallax", "layout"):
        return _err("INVALID_ARGUMENT", f"不支持的地图资产类型 kind：{kind!r}", stage="sprite.build_map_assets")
    title = str(args.get("title") or args.get("name") or "").strip()[:80]
    if not title:
        return _err("INVALID_ARGUMENT", "缺少资产标题 title。", stage="sprite.build_map_assets")

    try:
        store = _store(ctx)
    except Exception as exc:
        return _err("STORE_UNAVAILABLE", str(exc), stage="sprite.build_map_assets")

    job_id = uuid.uuid4().hex[:10]
    slug = sanitize_slug(title, kind)
    raw_out_dir = str(args.get("outputDir") or args.get("exportDir") or "").strip() or _default_export_dir(ctx, "maps", slug, job_id)
    try:
        export_dir = _resolve_safe_path(project_root, raw_out_dir)
    except PermissionError as exc:
        return _err("PATH_OUT_OF_SCOPE", str(exc), stage="sprite.build_map_assets")
    export_dir_rel = export_dir.relative_to(project_root.resolve()).as_posix()

    tmp_root = project_root / ".gamecraft" / ".tmp"
    tmp_dir = tmp_root / f"sprite_{job_id}"
    try:
        tmp_dir.mkdir(parents=True, exist_ok=True)
        output_paths: dict[str, Any] = {}
        preview_rel = ""
        seam_passed = True
        qa_summary: dict[str, Any] = {"passed": True, "errors": [], "warnings": []}
        max_dim = 0

        try:
            if kind == "autotile":
                res_t = build_autotile_tileset(
                    tile_size=int(args.get("tileSize", 16)),
                    scheme=str(args.get("scheme") or "wang16"),
                    materials=args.get("materials"),
                    seed=int(args.get("seed", 7)),
                )
                sheet_im = res_t["sheet"]
                max_dim = max(sheet_im.size)
                fp = tmp_dir / "tileset.png"
                sheet_im.save(fp, format="PNG")
                ok_png, png_err, _ = audit_png_integrity(fp, expected_size=sheet_im.size)
                if not ok_png:
                    return _err("PREVIEW_INVALID", png_err, stage="sprite.build_map_assets")
                seam_passed = bool(res_t["seamProof"]["passed"])
                qa_summary = {"passed": seam_passed, "seamProof": res_t["seamProof"], "errors": [] if seam_passed else res_t["seamProof"]["mismatches"], "warnings": []}
                if not seam_passed:
                    return _err("QA_FAILED", "自动瓦片接缝验证未通过。", stage="sprite.build_map_assets", data={"qa": qa_summary})
                meta = {k: v for k, v in res_t.items() if k != "sheet"}
                (tmp_dir / "tileset.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                output_paths = {"tilesetPng": f"{export_dir_rel}/tileset.png", "tilesetJson": f"{export_dir_rel}/tileset.json"}
                preview_rel = output_paths["tilesetPng"]

            elif kind == "parallax":
                res_p = build_parallax_bundle(
                    width=int(args.get("width", 256)),
                    height=int(args.get("height", 128)),
                    layers=args.get("layers"),
                )
                seam_passed = bool(res_p["seamProofPassed"])
                layer_rels: list[str] = []
                manifest_layers: list[dict[str, Any]] = []
                for idx, ly in enumerate(res_p["layers"]):
                    im = ly["image"]
                    max_dim = max(max_dim, max(im.size))
                    fname = f"{idx:02d}_{ly['name']}.png"
                    fp = tmp_dir / fname
                    im.save(fp, format="PNG")
                    ok_png, png_err, _ = audit_png_integrity(fp, expected_size=im.size)
                    if not ok_png:
                        return _err("PREVIEW_INVALID", png_err, stage="sprite.build_map_assets")
                    rel = f"{export_dir_rel}/{fname}"
                    layer_rels.append(rel)
                    manifest_layers.append({"name": ly["name"], "depth": ly["depth"], "pattern": ly["pattern"], "file": fname, "seam": ly["seam"]})
                qa_summary = {"passed": seam_passed, "layers": manifest_layers, "errors": [] if seam_passed else ["HORIZONTAL_SEAM_FAILED"], "warnings": []}
                if not seam_passed:
                    return _err("QA_FAILED", "视差背景水平接缝连续性未通过。", stage="sprite.build_map_assets", data={"qa": qa_summary})
                (tmp_dir / "parallax.json").write_text(
                    json.dumps({"width": res_p["width"], "height": res_p["height"], "layers": manifest_layers}, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                output_paths = {"layers": layer_rels, "parallaxJson": f"{export_dir_rel}/parallax.json"}
                preview_rel = layer_rels[0]

            else:  # layout
                res_l = build_tilemap_layout(
                    title=title,
                    grid=args.get("grid"),
                    tile_size=int(args.get("tileSize", 16)),
                    tileset_ref=str(args.get("tilesetRef") or ""),
                )
                formats = args.get("exportFormats") or ["web_json", "tiled"]
                if "web_json" in formats:
                    (tmp_dir / "layout.web.json").write_text(json.dumps(res_l["webDoc"], ensure_ascii=False, indent=2), encoding="utf-8")
                    output_paths["web_json"] = f"{export_dir_rel}/layout.web.json"
                if "tiled" in formats:
                    (tmp_dir / "layout.tiled.json").write_text(json.dumps(res_l["tiledDoc"], ensure_ascii=False, indent=2), encoding="utf-8")
                    output_paths["tiled"] = f"{export_dir_rel}/layout.tiled.json"
                preview_rel = output_paths.get("web_json") or output_paths.get("tiled") or ""
                qa_summary = {"passed": True, "solidTileCount": res_l["solidTileCount"], "colliderCount": res_l["colliderCount"], "errors": [], "warnings": []}
        except ValueError as exc:
            return _err("INVALID_ARGUMENT", str(exc), stage="sprite.build_map_assets")

        boundary_err = _check_commit_boundary(ctx, "sprite.build_map_assets")
        if boundary_err is not None:
            return boundary_err

        asset_id = f"sp2d_{uuid.uuid4().hex[:10]}"
        version_id = f"spv_1_{uuid.uuid4().hex[:6]}"
        snap_dir = project_root / ".gamecraft" / "assets" / "sprite2d" / asset_id / version_id
        snap_dir_rel = snap_dir.relative_to(project_root.resolve()).as_posix()

        try:
            manifest, total_bytes = _publish_staged_files(
                project_root=project_root,
                tmp_dir=tmp_dir,
                export_dir=export_dir,
                snapshot_dir=snap_dir,
                prior_manifest=None,
            )
        except FileExistsError as exc:
            return _err("FILE_ALREADY_EXISTS", str(exc), stage="sprite.build_map_assets")

        store.create_asset(
            project_id=pid,
            kind=kind,
            title=title,
            spec={"kind": kind, "title": title},
            export_dir=export_dir_rel,
            output_paths=output_paths,
            preview_path=preview_rel,
            generated_artifacts=manifest,
            snapshot_dir=snap_dir_rel,
            qa_summary=qa_summary,
            asset_id=asset_id,
            version_id=version_id,
        )
        undo_token = _encode_undo_token(
            {
                "kind": "sprite_create",
                "assetId": asset_id,
                "projectId": pid,
                "expectedVersionId": version_id,
                "exportDir": export_dir_rel,
                "snapshotDir": snap_dir_rel,
                "generatedArtifacts": manifest,
            }
        )
        budget = resolve_engine_budget(str(ctx.get("engineKind") or "web"), total_bytes=total_bytes, max_dimension=max_dim)
        data = {
            "ok": True,
            "kind": kind,
            "title": title,
            "assetId": asset_id,
            "versionId": version_id,
            "exportDir": export_dir_rel,
            "outputPaths": output_paths,
            "seamProofPassed": seam_passed,
            "qa": qa_summary,
            "engineBudget": budget,
            "localSaved": True,
        }
        return _ok(
            f"已生成 2D 地图资产「{title}」（{kind}，{asset_id}，接缝与校验通过）。",
            data,
            mutated=True,
            verified=True,
            status="verified",
            extra={**data, "undoToken": undo_token},
        )
    finally:
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        try:
            if tmp_root.is_dir() and not any(tmp_root.iterdir()):
                tmp_root.rmdir()
        except OSError:
            pass


def _handle_undo_sync(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Host-private undo handler (never exposed to LLM)."""
    boundary_err = _check_commit_boundary(ctx, "sprite.undo")
    if boundary_err is not None:
        return boundary_err

    pid, project_root, scope_err = _resolve_scope(ctx, require_root=True)
    if scope_err is not None or project_root is None:
        return scope_err or _err("SCOPE_CHANGED", "缺少工程作用域。")

    try:
        tok = _decode_undo_token(args.get("undoToken"))
    except ValueError as exc:
        return _err("INVALID_UNDO_TOKEN", str(exc), stage="sprite.undo")

    if str(tok.get("projectId") or "") != pid:
        return _err("WRONG_PROJECT", "撤销凭据不属于当前工程，已拒绝跨工程撤销。", stage="sprite.undo")

    try:
        store = _store(ctx)
    except Exception as exc:
        return _err("STORE_UNAVAILABLE", str(exc), stage="sprite.undo")

    asset_id = str(tok.get("assetId") or "").strip()
    expected_vid = str(tok.get("expectedVersionId") or "").strip()
    export_dir_rel = str(tok.get("exportDir") or "").strip()
    snap_dir_rel = str(tok.get("snapshotDir") or "").strip()
    manifest = tok.get("generatedArtifacts") or []

    asset, denied = store.check_access(asset_id, pid)
    if denied is not None or asset is None:
        return _err(str((denied or {}).get("code") or "ASSET_NOT_FOUND"), str((denied or {}).get("message") or "未找到资产"), stage="sprite.undo")

    if str(asset.get("versionId") or "") != expected_vid:
        return _err(
            "VERSION_CONFLICT",
            f"2D 资产 {asset_id} 已被后续修改（当前 {asset.get('versionId')}，期望 {expected_vid}），已保留现场。",
            stage="sprite.undo",
        )

    verified_files, target_dir, check_err = _verify_published_manifest(
        project_root=project_root,
        export_dir_rel=export_dir_rel,
        manifest=manifest,
        asset_id=asset_id,
        stage="sprite.undo",
    )
    if check_err is not None:
        return check_err

    kind = tok["kind"]
    root_res = project_root.resolve()
    if kind == "sprite_create":
        arc = store.archive_asset(asset_id, expected_version_id=expected_vid, project_id=pid)
        if not arc.get("ok"):
            return _err(str(arc.get("code") or "UNDO_CONFLICT"), str(arc.get("message") or "撤销失败"), stage="sprite.undo")
        deleted: list[str] = []
        for fpath in verified_files or []:
            if fpath.is_file():
                fpath.unlink()
                deleted.append(fpath.relative_to(root_res).as_posix())
        if target_dir is not None and target_dir.is_dir():
            for sub in sorted((p for p in target_dir.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
                try:
                    if not any(sub.iterdir()):
                        sub.rmdir()
                except OSError:
                    pass
            try:
                if not any(target_dir.iterdir()):
                    target_dir.rmdir()
            except OSError:
                pass
        if snap_dir_rel:
            try:
                snap_abs = _resolve_safe_path(project_root, snap_dir_rel)
                if snap_abs.is_dir():
                    shutil.rmtree(snap_abs, ignore_errors=True)
            except PermissionError:
                pass
        return _ok(
            f"已撤回 2D 资产 {asset_id} 并安全清理 {len(deleted)} 个未修改产物。",
            {"assetId": asset_id, "exportDir": export_dir_rel, "deletedFiles": deleted, "undoneKind": "sprite_create"},
            mutated=True,
            verified=True,
            status="verified",
        )

    # kind == "sprite_iterate"
    target_vid = str(tok.get("targetVersionId") or "").strip()
    rb = store.rollback_asset_version(
        asset_id,
        target_version_id=target_vid,
        expected_current_version_id=expected_vid,
        project_id=pid,
    )
    if not rb.get("ok"):
        return _err(str(rb.get("code") or "UNDO_CONFLICT"), str(rb.get("message") or "回滚失败"), stage="sprite.undo")

    restored_state = rb.get("restoredState") or {}
    restored_snap_rel = str(restored_state.get("snapshotDir") or "").strip()
    if not restored_snap_rel:
        return _err("SNAPSHOT_MISSING", f"历史版本 {target_vid} 缺少快照目录。", stage="sprite.undo")
    try:
        restored_snap = _resolve_safe_path(project_root, restored_snap_rel)
    except PermissionError as exc:
        return _err("PATH_OUT_OF_SCOPE", str(exc), stage="sprite.undo")
    if not restored_snap.is_dir():
        return _err("SNAPSHOT_MISSING", f"历史版本 {target_vid} 快照文件缺失。", stage="sprite.undo")

    # Remove verified files from the undone version, then copy back exact files from target version snapshot
    for fpath in verified_files or []:
        if fpath.is_file():
            fpath.unlink()
    restored_files: list[str] = []
    if target_dir is not None:
        target_dir.mkdir(parents=True, exist_ok=True)
        for sf in sorted(restored_snap.rglob("*"), key=lambda p: p.as_posix()):
            if sf.is_file():
                rel_sub = sf.relative_to(restored_snap)
                dest = target_dir / rel_sub
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sf, dest)
                restored_files.append(dest.relative_to(root_res).as_posix())

    if snap_dir_rel and snap_dir_rel != restored_snap_rel:
        try:
            old_snap = _resolve_safe_path(project_root, snap_dir_rel)
            if old_snap.is_dir():
                shutil.rmtree(old_snap, ignore_errors=True)
        except PermissionError:
            pass

    return _ok(
        f"已撤回 2D 资产 {asset_id} 迭代修改，恢复至 {target_vid}（新版本 {rb['versionId']}）。",
        {
            "assetId": asset_id,
            "exportDir": export_dir_rel,
            "restoredFromVersionId": target_vid,
            "versionId": rb["versionId"],
            "restoredFiles": restored_files,
            "undoneKind": "sprite_iterate",
        },
        mutated=True,
        verified=True,
        status="verified",
    )


async def invoke(agent: Any, name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    raw_args = dict(args or {})
    if name == "sprite.capabilities":
        return await asyncio.to_thread(_handle_capabilities, ctx)
    if name == "sprite.qa":
        return await asyncio.to_thread(_handle_qa, raw_args, ctx)
    if name == "sprite.render_spec":
        return await asyncio.to_thread(_handle_render_spec_sync, raw_args, ctx)
    if name == "sprite.process_sheet":
        return await asyncio.to_thread(_handle_process_sheet_sync, raw_args, ctx)
    if name == "sprite.build_map_assets":
        return await asyncio.to_thread(_handle_build_map_assets_sync, raw_args, ctx)
    if name == "sprite.process_external":
        def _process_external() -> dict[str, Any]:
            if set(raw_args) - _PROCESS_EXTERNAL_ALLOWED_KEYS or not str(raw_args.get("sourcePath") or "").strip():
                return _err("INVALID_ARGUMENT", "sprite.process_external 需要合法的 sourcePath 参数。", stage=name)
            boundary_err = _check_commit_boundary(ctx, name)
            if boundary_err is not None:
                return boundary_err
            pid, project_root, scope_err = _resolve_scope(ctx, require_root=True)
            if scope_err is not None or project_root is None:
                return scope_err or _err("SCOPE_CHANGED", "缺少工程作用域。", stage=name)
            data_root = ctx.get("dataDir")
            if not data_root:
                return _err("SCOPE_CHANGED", "缺少资产数据目录。", stage=name)
            try:
                result = process_external_image_to_sprite(
                    project_root=project_root, project_id=pid, data_dir=Path(str(data_root)),
                    source_rel_path=str(raw_args["sourcePath"]), title=str(raw_args.get("title") or ""),
                    export_dir=str(raw_args.get("exportDir") or ""), cols=raw_args.get("cols", 1), rows=raw_args.get("rows", 1),
                    remove_background=bool(raw_args.get("removeBackground", True)), bg_tolerance=raw_args.get("bgTolerance", 28),
                    max_colors=raw_args.get("maxColors", 0), anchor=str(raw_args.get("anchor") or "bottom_center"),
                    target_width=raw_args.get("targetWidth", 0), target_height=raw_args.get("targetHeight", 0),
                    fps=raw_args.get("fps", 8), export_aseprite=bool(raw_args.get("exportAseprite", True)),
                    export_godot=bool(raw_args.get("exportGodot", False)), asset_id=raw_args.get("assetId"),
                    expected_version_id=raw_args.get("expectedVersionId"),
                )
                store = Sprite2DAssetStore(Path(str(data_root)))
                asset = store.get_asset(str(result.get("assetId") or "")) or {}
                token = _encode_undo_token({
                    "kind": "sprite_create" if int(asset.get("revision") or 1) == 1 else "sprite_iterate",
                    "projectId": pid, "assetId": result.get("assetId"),
                    "expectedVersionId": result.get("versionId"), "targetVersionId": asset.get("previousVersionId"),
                    "exportDir": result.get("exportDir"), "snapshotDir": asset.get("snapshotDir"),
                    "generatedArtifacts": asset.get("generatedArtifacts") or [],
                })
                result["undoToken"] = token
                return _ok("已将外部 MCP 图像处理为 2D 精灵资产。", result, mutated=True, verified=True, extra=result)
            except FileNotFoundError as exc:
                return _err("SOURCE_NOT_FOUND", str(exc), stage=name)
            except (PermissionError, ValueError) as exc:
                return _err("INVALID_ARGUMENT", str(exc), stage=name)
            except Exception as exc:
                return _err("SPRITE_PROCESS_FAILED", str(exc), stage=name)
        return await asyncio.to_thread(_process_external)
    if name == "sprite.undo":
        return await asyncio.to_thread(_handle_undo_sync, raw_args, ctx)
    return _err("UNKNOWN_TOOL", f"未知的 2D 资产工具：{name}", stage=name)
