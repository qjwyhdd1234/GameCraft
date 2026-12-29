"""WeChat / Douyin Mini-Game 4MB main-package budget audit & readiness diagnostics."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any

from .contracts import inspect_portable_compatibility
from .target_probe import inspect_minigame_target

MAIN_PACKAGE_LIMIT_BYTES = 4 * 1024 * 1024  # 4 MB hard limit for main package
TOTAL_PACKAGE_LIMIT_BYTES = 20 * 1024 * 1024  # 20 MB total limit including subpackages
WARNING_RATIO = 0.80

_PLATFORM_LABELS: dict[str, str] = {
    "mini_wx": "微信小游戏",
    "mini_tt": "抖音小游戏",
}
_DEFAULT_DIST_DIRS: dict[str, str] = {
    "mini_wx": "dist/wx-minigame",
    "mini_tt": "dist/tt-minigame",
}

_ALWAYS_SKIP_DIRS: frozenset[str] = frozenset({".git", ".gamecraft", "node_modules", "__pycache__", ".venv", ".venv-mac"})
_SOURCE_ONLY_SKIP_DIRS: frozenset[str] = _ALWAYS_SKIP_DIRS | frozenset({"exports", "dist", "build"})

_SCRIPT_EXTS: frozenset[str] = frozenset({".js", ".mjs", ".cjs", ".ts"})
_IMAGE_EXTS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
_AUDIO_EXTS: frozenset[str] = frozenset({".wav", ".mp3", ".ogg", ".m4a"})
_DATA_EXTS: frozenset[str] = frozenset({".json", ".atlas", ".tres", ".txt", ".xml"})

_LARGE_PNG_BYTES = 300 * 1024
_LARGE_IMAGE_BYTES = 500 * 1024
_LARGE_WAV_BYTES = 250 * 1024
_LARGE_AUDIO_BYTES = 1024 * 1024
_LARGE_SCRIPT_BYTES = 500 * 1024
_LARGE_OTHER_BYTES = 1024 * 1024

_WIN_ABS_PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'`,;)]*")
_UNIX_ABS_PATH_RE = re.compile(
    r"(?<!\w)/(?:Users|home|private|var|tmp|opt|Volumes|mnt|root|Applications|Library)/[^\s\"'`,;)]*"
)


def _classify_file(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _SCRIPT_EXTS:
        return "scripts"
    if ext in _IMAGE_EXTS:
        return "images"
    if ext in _AUDIO_EXTS:
        return "audio"
    if ext in _DATA_EXTS:
        return "data"
    return "other"


def _file_suggestion(rel_path: str, ext: str, size_bytes: int, category: str) -> str | None:
    if ext == ".png" and size_bytes > _LARGE_PNG_BYTES:
        return f"PNG 文件超过 300KB（{round(size_bytes / 1024, 1)}KB），建议无损压缩、转为 WebP/JPG 或合并图集。"
    if category == "images" and size_bytes > _LARGE_IMAGE_BYTES:
        return f"图片体积较大（{round(size_bytes / 1024, 1)}KB），建议降低分辨率或调整压缩质量。"
    if ext == ".wav" and size_bytes > _LARGE_WAV_BYTES:
        return f"WAV 音频超过 250KB（{round(size_bytes / 1024, 1)}KB），建议转码为低码率 MP3/OGG 或裁剪时长。"
    if category == "audio" and size_bytes > _LARGE_AUDIO_BYTES:
        return f"音频文件超过 1MB（{round(size_bytes / 1024, 1)}KB），建议降低码率或迁移至分包/远程加载。"
    if category == "scripts" and size_bytes > _LARGE_SCRIPT_BYTES:
        return f"脚本文件超过 500KB（{round(size_bytes / 1024, 1)}KB），建议开启压缩混淆、Tree-Shaking 或按模块分包。"
    if size_bytes > _LARGE_OTHER_BYTES:
        return f"单文件超过 1MB（{round(size_bytes / 1024, 1)}KB），建议评估迁入分包或 CDN 远程资源。"
    _ = rel_path
    return None


def _scrub_text(text: str, project_root: Path) -> str:
    if not text:
        return ""
    out = text
    root_str = str(project_root)
    root_posix = project_root.as_posix()
    for variant in (root_str, root_posix):
        if variant:
            out = out.replace(variant, ".")
    out = _WIN_ABS_PATH_RE.sub("<path>", out)
    out = _UNIX_ABS_PATH_RE.sub("<path>", out)
    return out


def _relativize_path(raw: Any, project_root: Path) -> str:
    if not isinstance(raw, str):
        return ""
    cleaned = raw.strip()
    if not cleaned or "\x00" in cleaned:
        return ""
    if cleaned.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", cleaned):
        try:
            return Path(cleaned).resolve().relative_to(project_root).as_posix()
        except (OSError, ValueError):
            return ""
    parts = [p for p in cleaned.replace("\\", "/").split("/") if p]
    if ".." in parts:
        return ""
    return "/".join(parts)


def _has_symlink_component(root: Path, candidate: Path) -> bool:
    cur = candidate
    while True:
        try:
            if cur.is_symlink():
                return True
        except OSError:
            return True
        if cur == root or cur.parent == cur:
            break
        cur = cur.parent
    return False


def _is_valid_bundle_dir(path: Path) -> bool:
    try:
        return (
            path.is_dir()
            and (path / "game.json").is_file()
            and (path / "game.js").is_file()
            and (path / "project.config.json").is_file()
        )
    except OSError:
        return False


def _resolve_bundle_dir(
    root: Path,
    platform: str,
    explicit_export_dir: str | None,
) -> tuple[str, Path, str, Path | None, str | None]:
    """Return (audit_source, scan_root, bundle_rel_path, probe_export_dir, error_code)."""
    if explicit_export_dir is not None and str(explicit_export_dir).strip():
        raw_exp = str(explicit_export_dir).strip()
        if "\x00" in raw_exp:
            return ("source_estimate", root, ".", None, "INVALID_EXPORT_DIR")
        cand_raw = Path(raw_exp) if Path(raw_exp).is_absolute() else (root / raw_exp)
        try:
            resolved = cand_raw.resolve()
            rel = resolved.relative_to(root)
        except (OSError, ValueError):
            return ("source_estimate", root, ".", None, "INVALID_EXPORT_DIR")
        if _has_symlink_component(root, cand_raw):
            return ("source_estimate", root, ".", None, "INVALID_EXPORT_DIR")
        if resolved.is_dir():
            rel_posix = rel.as_posix() if str(rel) != "." else "."
            return ("exported_bundle", resolved, rel_posix, resolved, None)
        # Explicit export_dir is inside project but does not exist yet -> fall back to source estimate
        return ("source_estimate", root, ".", None, None)

    # 1. Standard dist/{wx,tt}-minigame directory
    default_rel = _DEFAULT_DIST_DIRS[platform]
    default_cand = root / default_rel
    if not _has_symlink_component(root, default_cand) and default_cand.is_dir():
        try:
            resolved = default_cand.resolve()
            resolved.relative_to(root)
            return ("exported_bundle", resolved, default_rel, resolved, None)
        except (OSError, ValueError):
            pass

    # 2. Latest valid export created by export_minigame_project under exports/{platform}-*
    exports_dir = root / "exports"
    if not _has_symlink_component(root, exports_dir) and exports_dir.is_dir():
        candidates: list[tuple[float, Path]] = []
        try:
            for child in exports_dir.iterdir():
                if not child.name.startswith(f"{platform}-") or child.name.startswith(".staging-"):
                    continue
                if child.is_symlink() or not _is_valid_bundle_dir(child):
                    continue
                try:
                    mtime = child.stat().st_mtime
                except OSError:
                    continue
                candidates.append((mtime, child))
        except OSError:
            candidates = []
        if candidates:
            candidates.sort(key=lambda item: (item[0], item[1].name), reverse=True)
            best = candidates[0][1].resolve()
            try:
                rel_posix = best.relative_to(root).as_posix()
                return ("exported_bundle", best, rel_posix, best, None)
            except ValueError:
                pass

    # 3. Project root itself already structured as an exported mini-game bundle
    if _is_valid_bundle_dir(root):
        return ("exported_bundle", root, ".", root, None)

    return ("source_estimate", root, ".", None, None)


def _load_subpackage_roots(scan_root: Path) -> tuple[str, ...]:
    game_json = scan_root / "game.json"
    try:
        if game_json.is_symlink() or not game_json.is_file():
            return ()
        parsed = json.loads(game_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ()
    if not isinstance(parsed, dict):
        return ()
    raw_list = parsed.get("subpackages") or parsed.get("subPackages")
    if not isinstance(raw_list, list):
        return ()
    roots: list[str] = []
    for entry in raw_list:
        if not isinstance(entry, dict):
            continue
        raw_root = str(entry.get("root") or "").strip().replace("\\", "/").strip("/")
        if not raw_root:
            continue
        parts = [p for p in raw_root.split("/") if p]
        if not parts or ".." in parts:
            continue
        roots.append("/".join(parts) + "/")
    return tuple(sorted(set(roots)))


def _sanitize_blockers(raw_blockers: Any, project_root: Path) -> list[dict[str, Any]]:
    if not isinstance(raw_blockers, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_blockers:
        if not isinstance(item, dict):
            continue
        rel_file = _relativize_path(item.get("file") or item.get("path") or "", project_root)
        cleaned: dict[str, Any] = {
            "rule": str(item.get("rule") or ""),
            "file": rel_file,
            "path": rel_file,
            "line": int(item.get("line") or 0),
            "reason": str(item.get("reason") or ""),
            "message": _scrub_text(str(item.get("message") or ""), project_root),
        }
        if item.get("suggestion"):
            cleaned["suggestion"] = _scrub_text(str(item.get("suggestion")), project_root)
        if item.get("target") is not None:
            cleaned["target"] = item.get("target")
        if item.get("targets") is not None:
            cleaned["targets"] = item.get("targets")
        out.append(cleaned)
    return out


def audit_minigame_package(
    project_root: Path,
    platform: str = "mini_wx",
    *,
    export_dir: str | None = None,
) -> dict[str, Any]:
    """Audit Mini-Game package size against 4MB main / 20MB total budgets, compatibility, and devtools readiness."""
    plat = str(platform or "").strip().lower()
    if plat not in ("mini_wx", "mini_tt"):
        return {
            "ok": False,
            "code": "UNSUPPORTED_PROFILE",
            "platform": plat,
            "error": f"Unsupported mini-game platform: {platform}. Expected 'mini_wx' or 'mini_tt'.",
        }

    root = Path(project_root).resolve()
    if not root.exists() or not root.is_dir():
        return {
            "ok": False,
            "code": "MISSING_ROOT",
            "platform": plat,
            "error": "Project root directory does not exist.",
        }

    audit_source, scan_root, bundle_rel_path, probe_export_dir, dir_err = _resolve_bundle_dir(
        root, plat, export_dir
    )
    if dir_err == "INVALID_EXPORT_DIR":
        return {
            "ok": False,
            "code": "INVALID_EXPORT_DIR",
            "platform": plat,
            "error": "Export directory must stay inside project root without symlinks.",
        }

    skip_dirs = _ALWAYS_SKIP_DIRS if (audit_source == "exported_bundle" and scan_root != root) else _SOURCE_ONLY_SKIP_DIRS
    subpackage_prefixes = _load_subpackage_roots(scan_root) if audit_source == "exported_bundle" else ()

    categories: dict[str, int] = {
        "scripts": 0,
        "images": 0,
        "audio": 0,
        "data": 0,
        "other": 0,
    }
    file_records: list[dict[str, Any]] = []
    main_bytes = 0
    total_bytes = 0

    for current_dir, dir_names, file_names in os.walk(scan_root, followlinks=False):
        cur_path = Path(current_dir)
        # Filter skipped directories and symlink directories in place
        kept_dirs: list[str] = []
        for dname in dir_names:
            if dname in skip_dirs:
                continue
            dpath = cur_path / dname
            try:
                if dpath.is_symlink():
                    continue
                d_res = dpath.resolve()
                d_res.relative_to(scan_root)
                d_res.relative_to(root)
            except (OSError, ValueError):
                continue
            kept_dirs.append(dname)
        dir_names[:] = sorted(kept_dirs)

        for fname in sorted(file_names):
            fpath = cur_path / fname
            try:
                if fpath.is_symlink():
                    continue
                f_res = fpath.resolve()
                f_res.relative_to(scan_root)
                f_res.relative_to(root)
                st = fpath.stat()
            except (OSError, ValueError):
                continue
            size_bytes = int(st.st_size)
            rel_posix = f_res.relative_to(scan_root).as_posix()
            cat = _classify_file(f_res)
            categories[cat] += size_bytes
            total_bytes += size_bytes
            is_subpackage = any(rel_posix.startswith(prefix) for prefix in subpackage_prefixes)
            if not is_subpackage:
                main_bytes += size_bytes

            entry: dict[str, Any] = {
                "path": rel_posix,
                "bytes": size_bytes,
                "kb": round(size_bytes / 1024.0, 1),
                "category": cat,
            }
            suggestion = _file_suggestion(rel_posix, f_res.suffix.lower(), size_bytes, cat)
            if suggestion:
                entry["suggestion"] = suggestion
            file_records.append(entry)

    file_records.sort(key=lambda item: (-int(item["bytes"]), str(item["path"])))
    top_files = file_records[:10]

    main_usage_pct = round((main_bytes / MAIN_PACKAGE_LIMIT_BYTES) * 100.0, 1)
    total_usage_pct = round((total_bytes / TOTAL_PACKAGE_LIMIT_BYTES) * 100.0, 1)
    if main_bytes > MAIN_PACKAGE_LIMIT_BYTES:
        budget_status = "over_budget"
    elif main_bytes >= MAIN_PACKAGE_LIMIT_BYTES * WARNING_RATIO:
        budget_status = "warning"
    else:
        budget_status = "ok"

    # Compatibility scan (safe capture on unexpected errors)
    try:
        raw_compat = inspect_portable_compatibility(root, platform=plat)
        sanitized_blockers = _sanitize_blockers(raw_compat.get("blockers"), root)
        portable_ok = bool(raw_compat.get("ok", False)) and bool(raw_compat.get("portableReady", False))
    except Exception as exc:
        sanitized_blockers = [
            {
                "rule": "compatibility_audit_error",
                "file": "",
                "path": "",
                "line": 0,
                "reason": "AUDIT_ERROR",
                "message": _scrub_text(f"Compatibility scan failed: {exc}", root),
            }
        ]
        portable_ok = False

    # Target devtools & layout probe (safe capture on unexpected errors)
    try:
        raw_target = inspect_minigame_target(
            root,
            platform=plat,
            export_dir=probe_export_dir,
        )
        ide_info = raw_target.get("ide") if isinstance(raw_target.get("ide"), dict) else {}
        layout_info = raw_target.get("layout") if isinstance(raw_target.get("layout"), dict) else {}
        devtools = {
            "installed": bool(ide_info.get("installed", False)),
            "version": ide_info.get("version") if isinstance(ide_info.get("version"), str) else None,
            "layoutOk": bool(layout_info.get("valid", False)),
            "missingFiles": [str(m) for m in (layout_info.get("missing") or []) if isinstance(m, str)],
        }
    except Exception:
        devtools = {
            "installed": False,
            "version": None,
            "layoutOk": False,
            "missingFiles": [],
        }

    # Build Chinese recommendations
    recommendations: list[str] = []
    if budget_status == "over_budget":
        over_kb = round((main_bytes - MAIN_PACKAGE_LIMIT_BYTES) / 1024.0, 1)
        recommendations.append(
            f"主包体积已超出 4MB 硬上限约 {over_kb}KB，建议在 game.json 中配置 subpackages 分包或将大资源迁至 CDN 远程加载。"
        )
    elif budget_status == "warning":
        recommendations.append(
            f"主包体积已达上限的 {main_usage_pct}%（≥80% 预警线），建议提前规划分包拆分并压缩静态资源。"
        )
    if total_bytes > TOTAL_PACKAGE_LIMIT_BYTES:
        over_total_mb = round((total_bytes - TOTAL_PACKAGE_LIMIT_BYTES) / (1024.0 * 1024.0), 2)
        recommendations.append(
            f"总包体积已超出 20MB 上限约 {over_total_mb}MB，建议将非首屏音视频/贴图改用远程资源按需加载。"
        )

    large_pngs = [f for f in file_records if f["path"].lower().endswith(".png") and f["bytes"] > _LARGE_PNG_BYTES]
    if large_pngs:
        recommendations.append(
            f"检测到 {len(large_pngs)} 张超过 300KB 的 PNG 图片（最大：{large_pngs[0]['path']}），建议压缩、转 WebP/JPG 或合并图集。"
        )
    large_wavs = [f for f in file_records if f["path"].lower().endswith(".wav") and f["bytes"] > _LARGE_WAV_BYTES]
    if large_wavs:
        recommendations.append(
            f"检测到 {len(large_wavs)} 个超过 250KB 的 WAV 音频（最大：{large_wavs[0]['path']}），建议转码为 MP3/OGG 以显著瘦身。"
        )
    if sanitized_blockers:
        recommendations.append(
            f"存在 {len(sanitized_blockers)} 项小游戏跨端兼容性阻塞问题，请先修复阻塞项后再提交导出与真机预览。"
        )
    if audit_source == "source_estimate":
        recommendations.append(
            "当前结果为源码估算体积（source_estimate），请先执行小游戏导出以获取真实导出包体检结果。"
        )
    if not devtools["layoutOk"] and devtools["missingFiles"]:
        recommendations.append(
            f"缺少小游戏工程配置文件：{', '.join(devtools['missingFiles'])}，执行导出可自动生成。"
        )
    if not devtools["installed"]:
        recommendations.append(
            f"本机未检测到{_PLATFORM_LABELS[plat]}开发者工具，仍可离线完成导出与体积体检。"
        )

    return {
        "ok": True,
        "platform": plat,
        "platformLabel": _PLATFORM_LABELS[plat],
        "auditSource": audit_source,
        "bundleRelPath": bundle_rel_path,
        "budget": {
            "mainBytes": main_bytes,
            "mainLimitBytes": MAIN_PACKAGE_LIMIT_BYTES,
            "mainUsagePct": main_usage_pct,
            "totalBytes": total_bytes,
            "totalLimitBytes": TOTAL_PACKAGE_LIMIT_BYTES,
            "totalUsagePct": total_usage_pct,
            "status": budget_status,
        },
        "categories": categories,
        "fileCount": len(file_records),
        "topFiles": top_files,
        "compatibility": {
            "portable": portable_ok,
            "blockerCount": len(sanitized_blockers),
            "blockers": sanitized_blockers,
        },
        "devtools": devtools,
        "recommendations": recommendations,
    }
