"""Controlled read-only Open Cloud capability probe, Roblox catalog search & project reference listing.

Exposes the uniform runtime tool contract (`TOOLS`, `SCHEMAS`, `DETAILED_SCHEMAS`,
`READS`, `LABELS`, `EFFECTS`, `ROBLOX_ONLY`, `invoke`).

Security & honesty guarantees:
- All tools are strictly read-only (`mutated=False`). Never uploads, publishes,
  or purchases assets.
- Never prints or leaks API keys, OAuth tokens, cookies, or personal directories.
- `reference.list` is strictly confined inside the active `projectRoot`, rejects
  traversal/symlinks escaping the project root, and returns lightweight metadata
  only (no Base64 blobs).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import struct
from typing import Any

from ...engines.open_cloud import (
    _EXT_ASSET_MAP,
    OpenCloudAssetCache,
    search_roblox_assets,
)

TOOLS: list[tuple[str, str]] = [
    (
        "cloud.capabilities",
        "{} probe Open Cloud credential status, supported asset types & cache counts (sanitized read-only)",
    ),
    (
        "cloud.search_assets",
        "{query?:str,assetType?:str,scope?:str,maxResults?:int} search Roblox Creator Store/inventory (read-only)",
    ),
    (
        "reference.list",
        "{subdir?:str,limit?:int,extensions?:[str]} list reference/concept images & texture metadata in projectRoot",
    ),
]

SCHEMAS: dict[str, str] = dict(TOOLS)

DETAILED_SCHEMAS: dict[str, dict[str, Any]] = {
    "cloud.capabilities": {
        "description": (
            "Read-only probe of Roblox Open Cloud / Studio MCP readiness, "
            "supported asset types, and local cache counts. Never reveals secrets."
        ),
        "properties": {},
        "required": [],
    },
    "cloud.search_assets": {
        "description": (
            "Read-only search over Roblox user/group/universe inventory or Creator Store "
            "via Studio MCP search_asset. Roblox projects only; never uploads or purchases."
        ),
        "properties": {
            "query": {"type": "string", "description": "Search query text."},
            "assetType": {"type": "string", "description": "Optional asset type filter (Model, Image, Decal, Audio, Mesh)."},
            "scope": {"type": "string", "description": "Search scope: auto, user, group, universe, or store."},
            "maxResults": {"type": "integer", "minimum": 1, "maximum": 30, "description": "Max returned candidates (1-30)."},
        },
        "required": [],
    },
    "reference.list": {
        "description": (
            "Scan the active projectRoot strictly for reference images, concept art, and "
            "texture metadata (relative path, bytes, dimensions, mtime, source tag). "
            "Rejects traversal and out-of-root symlinks; never returns Base64."
        ),
        "properties": {
            "subdir": {"type": "string", "description": "Optional relative subdirectory inside projectRoot."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "description": "Max entries to return (default 50)."},
            "extensions": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional image extension filter (e.g. ['.png', '.webp']).",
            },
        },
        "required": [],
    },
}

READS: frozenset[str] = frozenset(
    {
        "cloud.capabilities",
        "cloud.search_assets",
        "reference.list",
    }
)

LABELS: dict[str, str] = {
    "cloud.capabilities": "探测 Open Cloud 与素材库只读能力",
    "cloud.search_assets": "只读检索 Roblox 创作者目录素材",
    "reference.list": "列出当前工程参考图与贴图元数据",
}

EFFECTS: dict[str, str] = {
    "cloud.capabilities": "read",
    "cloud.search_assets": "read",
    "reference.list": "read",
}

ROBLOX_ONLY: frozenset[str] = frozenset({"cloud.search_assets"})

_SECRET_ENV_NAMES: tuple[str, ...] = (
    "ROBLOX_OPEN_CLOUD_API_KEY",
    "ROBLOX_API_KEY",
    "OPEN_CLOUD_API_KEY",
)

_SECRET_SCRUB_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-+/=]{8,}"),
    re.compile(r"(?i)(x-api-key\s*[:=]\s*)\S+"),
    re.compile(r"(?i)(api[_-]?key\s*[:=]\s*)\S+"),
    re.compile(r"(?i)(token\s*[:=]\s*)\S+"),
    re.compile(r"\brbxa_[A-Za-z0-9_\-]{8,}\b"),
)

_DEFAULT_IMAGE_EXTS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
)

_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".project-conflicts",
        ".project-stages",
        "tmp",
    }
)

_ALLOWED_SEARCH_SCOPES: frozenset[str] = frozenset(
    {"auto", "user", "group", "universe", "store", "creator_store"}
)


def _scrub_secrets(text: str) -> str:
    out = str(text or "")
    for pat in _SECRET_SCRUB_RES:
        if pat.groups >= 1:
            out = pat.sub(r"\1[REDACTED]", out)
        else:
            out = pat.sub("[REDACTED]", out)
    return out


def _err(
    code: str,
    message: str,
    *,
    stage: str = "",
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    clean_msg = _scrub_secrets(message)
    payload = dict(data or {})
    payload.setdefault("code", code)
    payload.setdefault("errorCode", code)
    return {
        "ok": False,
        "verified": False,
        "mutated": False,
        "status": "blocked",
        "code": code,
        "errorCode": code,
        "error": clean_msg,
        "stage": stage,
        "data": payload,
        "summary": clean_msg,
    }


def _ok(
    summary: str,
    data: dict[str, Any],
) -> dict[str, Any]:
    return {
        "ok": True,
        "verified": True,
        "mutated": False,
        "status": "verified",
        "data": data,
        "summary": summary,
    }


def _get_studio_bridge(agent: Any, ctx: dict[str, Any]) -> Any:
    bridge = ctx.get("studioBridge")
    if bridge is not None:
        return bridge
    return getattr(agent, "studio_bridge", None) if agent is not None else None


def _get_cache_dir(agent: Any, ctx: dict[str, Any]) -> Path | None:
    raw = ctx.get("cacheDir") or ctx.get("openCloudCacheDir")
    if raw:
        return Path(str(raw))
    if agent is not None:
        data_dir = getattr(agent, "data_dir", None)
        if data_dir:
            return Path(str(data_dir))
    return None


def _probe_cloud_capabilities(agent: Any, ctx: dict[str, Any]) -> dict[str, Any]:
    engine_kind = str(ctx.get("engineKind") or "generic").strip().lower() or "generic"
    has_api_key_env = any(bool(os.environ.get(k, "").strip()) for k in _SECRET_ENV_NAMES)
    configured_flag = bool(ctx.get("openCloudConfigured"))
    allow_studio = ctx.get("allowStudio") is not False

    bridge = _get_studio_bridge(agent, ctx)
    has_bridge = bridge is not None
    studio_id = str(ctx.get("studioId") or "").strip()
    search_available = bool(
        engine_kind == "roblox"
        and allow_studio
        and has_bridge
        and callable(getattr(bridge, "search_asset", None))
    )
    open_cloud_mcp_available = bool(
        engine_kind == "roblox"
        and allow_studio
        and has_bridge
        and callable(getattr(bridge, "open_cloud_invoke", None))
    )
    studio_connected = bool(engine_kind == "roblox" and allow_studio and has_bridge and studio_id)

    cache_info: dict[str, Any] = {
        "exists": False,
        "uploadedCount": 0,
        "pendingCount": 0,
        "operationCount": 0,
    }
    try:
        cache = OpenCloudAssetCache(cache_dir=_get_cache_dir(agent, ctx))
        if cache.path.is_file():
            raw_cache = cache._load()
            cache_info = {
                "exists": True,
                "uploadedCount": len(raw_cache.get("uploaded") or {}),
                "pendingCount": len(raw_cache.get("pending") or {}),
                "operationCount": len(raw_cache.get("operations") or {}),
            }
    except Exception:
        cache_info["error"] = "cache_unreadable"

    supported_types = sorted({v[0] for v in _EXT_ASSET_MAP.values()})
    supported_extensions = sorted(_EXT_ASSET_MAP.keys())

    if engine_kind != "roblox":
        reason_code = "ENGINE_NOT_ROBLOX"
    elif not allow_studio:
        reason_code = "STUDIO_DISABLED"
    elif not has_bridge or not search_available:
        reason_code = "OPEN_CLOUD_UNCONFIGURED" if not (has_api_key_env or configured_flag) else "STUDIO_MCP_UNAVAILABLE"
    elif not studio_connected:
        reason_code = "STUDIO_NOT_BOUND"
    else:
        reason_code = "READY_READONLY"

    data = {
        "engineKind": engine_kind,
        "reasonCode": reason_code,
        "credentialsConfigured": bool(has_api_key_env or configured_flag or open_cloud_mcp_available),
        "hasApiKeyEnv": has_api_key_env,
        "hasStudioBridge": has_bridge,
        "studioConnected": studio_connected,
        "mcpSearchAvailable": search_available,
        "mcpOpenCloudAvailable": open_cloud_mcp_available,
        "supportedAssetTypes": supported_types,
        "supportedExtensions": supported_extensions,
        "cache": cache_info,
        "limits": {
            "readOnly": True,
            "uploadsRequireExplicitAuth": True,
            "purchasesAllowed": False,
            "publishingAllowed": False,
            "secretsExposed": False,
        },
    }
    return _ok(
        f"Open Cloud 只读探测完成：{reason_code}（搜索可用={search_available}，已缓存={cache_info['uploadedCount']}）",
        data,
    )


async def _handle_search_assets(
    agent: Any,
    args: dict[str, Any],
    ctx: dict[str, Any],
) -> dict[str, Any]:
    engine_kind = str(ctx.get("engineKind") or "").strip().lower()
    if engine_kind != "roblox":
        return _err(
            "ENGINE_MISMATCH",
            f"cloud.search_assets 仅支持 Roblox 工程，当前工程类型为 {engine_kind or 'unknown'}。",
            stage="cloud.search_assets",
            data={"engineKind": engine_kind},
        )

    if ctx.get("allowStudio") is False:
        return _err(
            "STUDIO_DISABLED",
            "当前上下文已禁用 Studio 访问，无法执行 Open Cloud 目录检索。",
            stage="cloud.search_assets",
        )

    bridge = _get_studio_bridge(agent, ctx)
    if bridge is None or not callable(getattr(bridge, "search_asset", None)):
        return _err(
            "OPEN_CLOUD_UNCONFIGURED",
            "未检测到可用的 Studio MCP / Open Cloud 目录检索通道，无法检索创作者素材。",
            stage="cloud.search_assets",
            data={"candidates": [], "uploadsPerformed": False},
        )

    query = str(args.get("query") or "").strip()
    asset_type = str(args.get("assetType") or args.get("asset_type") or "").strip()
    scope = str(args.get("scope") or "auto").strip().lower() or "auto"
    if scope not in _ALLOWED_SEARCH_SCOPES:
        return _err(
            "INVALID_ARGUMENT",
            f"不支持的检索范围 scope={scope!r}，允许值为 {sorted(_ALLOWED_SEARCH_SCOPES)}。",
            stage="cloud.search_assets",
        )
    raw_max = args.get("maxResults") if "maxResults" in args else args.get("max_results")
    if raw_max is None:
        max_results = 8
    else:
        try:
            max_results = max(1, min(30, int(raw_max)))
        except (TypeError, ValueError):
            return _err(
                "INVALID_ARGUMENT",
                "maxResults 必须为 1–30 之间的整数。",
                stage="cloud.search_assets",
            )

    studio_id = str(ctx.get("studioId") or "").strip() or None
    res = await search_roblox_assets(
        bridge,
        query=query,
        asset_type=asset_type,
        scope=scope,
        max_results=max_results,
        studio_id=studio_id,
    )
    if not res.get("ok"):
        err_text = _scrub_secrets(str(res.get("error") or "Open Cloud 目录检索失败"))
        low = err_text.lower()
        if any(tok in low for tok in ("unconfigured", "no credential", "not configured", "missing scope", "unauthorized", "401")):
            code = "OPEN_CLOUD_UNCONFIGURED"
        elif any(tok in low for tok in ("offline", "disconnected", "no studio", "unavailable")):
            code = "STUDIO_UNAVAILABLE"
        else:
            code = "CLOUD_SEARCH_FAILED"
        return _err(
            code,
            err_text,
            stage="cloud.search_assets",
            data={"query": query, "scope": scope, "uploadsPerformed": False},
        )

    payload = res.get("data")
    if isinstance(payload, dict):
        items = payload.get("results") or payload.get("assets") or payload.get("items") or []
    elif isinstance(payload, list):
        items = payload
    else:
        items = []

    sanitized_items: list[dict[str, Any]] = []
    if isinstance(items, list):
        for raw_item in items[:max_results]:
            if not isinstance(raw_item, dict):
                continue
            item_out: dict[str, Any] = {}
            for k in ("assetId", "id", "name", "displayName", "assetType", "type", "creator", "creatorName", "source", "price", "isFree"):
                if k in raw_item:
                    val = raw_item[k]
                    item_out[k] = _scrub_secrets(val) if isinstance(val, str) else val
            sanitized_items.append(item_out)

    return _ok(
        f"已只读检索 Roblox 素材目录（返回 {len(sanitized_items)} 条候选，未执行上传或购买）。",
        {
            "query": query,
            "assetType": asset_type,
            "scope": scope,
            "count": len(sanitized_items),
            "results": sanitized_items,
            "readOnly": True,
            "uploadsPerformed": False,
            "purchasesPerformed": False,
        },
    )


def _read_image_dimensions(path: Path, ext: str) -> tuple[int | None, int | None]:
    """Best-effort pure-Python header parser for common image formats (no full decode)."""
    try:
        with path.open("rb") as fh:
            head = fh.read(65536)
    except OSError:
        return None, None
    try:
        if ext == ".png" and len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", head[16:24])
            return int(w), int(h)
        if ext == ".gif" and len(head) >= 10 and head[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", head[6:10])
            return int(w), int(h)
        if ext == ".bmp" and len(head) >= 26 and head[:2] == b"BM":
            w, h = struct.unpack("<ii", head[18:26])
            return abs(int(w)), abs(int(h))
        if ext == ".webp" and len(head) >= 30 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            chunk = head[12:16]
            if chunk == b"VP8X" and len(head) >= 30:
                w = 1 + int.from_bytes(head[24:27], "little")
                h = 1 + int.from_bytes(head[27:30], "little")
                return w, h
            if chunk == b"VP8L" and len(head) >= 25 and head[20] == 0x2F:
                bits = struct.unpack("<I", head[21:25])[0]
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if chunk == b"VP8 " and len(head) >= 30 and head[23:26] == b"\x9d\x01\x2a":
                w, h = struct.unpack("<HH", head[26:30])
                return w & 0x3FFF, h & 0x3FFF
        if ext in (".jpg", ".jpeg") and len(head) >= 4 and head[:2] == b"\xff\xd8":
            i = 2
            n = len(head)
            while i + 9 < n:
                if head[i] != 0xFF:
                    i += 1
                    continue
                marker = head[i + 1]
                if marker == 0xFF:
                    i += 1
                    continue
                if marker in (0xD8, 0xD9):
                    i += 2
                    continue
                if i + 4 > n:
                    break
                seg_len = struct.unpack(">H", head[i + 2 : i + 4])[0]
                if marker in (0xC0, 0xC1, 0xC2) and i + 9 <= n:
                    h, w = struct.unpack(">HH", head[i + 5 : i + 9])
                    return int(w), int(h)
                if seg_len < 2:
                    break
                i += 2 + seg_len
    except (struct.error, ValueError):
        return None, None
    return None, None


def _classify_source_tag(rel_posix: str) -> str:
    low = rel_posix.lower()
    if any(tok in low for tok in ("concept", "concepts", "turnaround")):
        return "concept_art"
    if any(tok in low for tok in ("ref", "refs", "reference", "references", "board")):
        return "reference"
    if any(tok in low for tok in ("texture", "textures", "pbr", "mat", "material")):
        return "texture"
    if low.startswith("assets/") or "/assets/" in low:
        return "asset"
    return "project"


def _is_within_root(candidate: Path, root_resolved: Path) -> bool:
    try:
        candidate.resolve().relative_to(root_resolved)
        return True
    except (OSError, ValueError):
        return False


def _handle_reference_list(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    raw_root = str(ctx.get("projectRoot") or "").strip()
    if not raw_root:
        return _err(
            "MISSING_PROJECT_ROOT",
            "未绑定当前工程根目录，无法扫描工程内参考素材。",
            stage="reference.list",
        )
    root = Path(raw_root)
    if not root.is_dir():
        return _err(
            "PROJECT_ROOT_NOT_FOUND",
            "当前工程根目录不存在或不可访问。",
            stage="reference.list",
        )
    root_resolved = root.resolve()

    subdir_raw = str(args.get("subdir") or "").strip()
    if subdir_raw:
        norm_sub = subdir_raw.replace("\\", "/")
        if (
            Path(subdir_raw).is_absolute()
            or re.match(r"^[A-Za-z]:", subdir_raw)
            or norm_sub.startswith("//")
            or ".." in norm_sub.split("/")
        ):
            return _err(
                "PATH_TRAVERSAL_DENIED",
                f"拒绝越界路径：{subdir_raw!r}（仅允许当前工程根目录内的相对路径）。",
                stage="reference.list",
            )
        scan_root = root / norm_sub
        if scan_root.is_symlink() and not _is_within_root(scan_root, root_resolved):
            return _err(
                "PATH_TRAVERSAL_DENIED",
                f"拒绝越界符号链接目录：{subdir_raw!r}。",
                stage="reference.list",
            )
        if not _is_within_root(scan_root, root_resolved):
            return _err(
                "PATH_TRAVERSAL_DENIED",
                f"目标子目录越出工程根目录：{subdir_raw!r}。",
                stage="reference.list",
            )
        if not scan_root.is_dir():
            return _err(
                "SUBDIR_NOT_FOUND",
                f"工程内不存在子目录：{subdir_raw!r}。",
                stage="reference.list",
            )
    else:
        scan_root = root_resolved

    raw_limit = args.get("limit")
    if raw_limit is None:
        limit = 50
    else:
        try:
            limit = max(1, min(200, int(raw_limit)))
        except (TypeError, ValueError):
            return _err(
                "INVALID_ARGUMENT",
                "limit 必须为 1–200 之间的整数。",
                stage="reference.list",
            )

    raw_exts = args.get("extensions")
    if raw_exts is None:
        allowed_exts = _DEFAULT_IMAGE_EXTS
    elif isinstance(raw_exts, list):
        cleaned = set()
        for item in raw_exts:
            ext = str(item or "").strip().lower()
            if ext and not ext.startswith("."):
                ext = "." + ext
            if ext in _DEFAULT_IMAGE_EXTS:
                cleaned.add(ext)
        allowed_exts = cleaned or _DEFAULT_IMAGE_EXTS
    else:
        return _err(
            "INVALID_ARGUMENT",
            "extensions 必须为扩展名字符串数组。",
            stage="reference.list",
        )

    found: list[dict[str, Any]] = []
    skipped_symlinks = 0
    for dirpath, dirnames, filenames in os.walk(scan_root, followlinks=False):
        dp = Path(dirpath)
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            if dname in _SKIP_DIRS:
                continue
            cand_dir = dp / dname
            if cand_dir.is_symlink():
                if not _is_within_root(cand_dir, root_resolved):
                    skipped_symlinks += 1
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            fpath = dp / fname
            ext = fpath.suffix.lower()
            if ext not in allowed_exts:
                continue
            if fpath.is_symlink():
                if not _is_within_root(fpath, root_resolved):
                    skipped_symlinks += 1
                    continue
            try:
                resolved_file = fpath.resolve()
                rel_posix = resolved_file.relative_to(root_resolved).as_posix()
                st = resolved_file.stat()
            except (OSError, ValueError):
                skipped_symlinks += 1
                continue
            if not resolved_file.is_file():
                continue
            w, h = _read_image_dimensions(resolved_file, ext)
            found.append(
                {
                    "relPath": rel_posix,
                    "ext": ext,
                    "sizeBytes": int(st.st_size),
                    "width": w,
                    "height": h,
                    "modifiedAt": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                    "sourceTag": _classify_source_tag(rel_posix),
                }
            )

    found.sort(key=lambda item: item["relPath"])
    total = len(found)
    items = found[:limit]
    return _ok(
        f"已在当前工程内扫描到 {total} 项参考/贴图素材元数据（返回 {len(items)} 项，不含 Base64）。",
        {
            "projectId": str(ctx.get("projectId") or ""),
            "subdir": subdir_raw,
            "total": total,
            "returned": len(items),
            "truncated": total > len(items),
            "skippedOutOfRootSymlinks": skipped_symlinks,
            "items": items,
        },
    )


async def invoke(
    agent: Any,
    name: str,
    args: dict[str, Any],
    ctx: dict[str, Any],
) -> dict[str, Any]:
    raw_args = dict(args or {})
    raw_ctx = dict(ctx or {})
    if name == "cloud.capabilities":
        return await asyncio.to_thread(_probe_cloud_capabilities, agent, raw_ctx)
    if name == "cloud.search_assets":
        return await _handle_search_assets(agent, raw_args, raw_ctx)
    if name == "reference.list":
        return await asyncio.to_thread(_handle_reference_list, raw_args, raw_ctx)
    return _err("UNKNOWN_TOOL", f"未知的云/参考素材工具：{name}", stage=name)
