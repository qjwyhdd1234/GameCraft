"""Stage 2B lightweight UI API router: Progress Ledger, 2D/SFX assets + WAV waveform, and MCP server management."""

from __future__ import annotations

import asyncio
import json
import os
import re
import struct
import tempfile
import threading
import wave
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .config import APP_DATA_DIR
from .engines.mcp_client.config import (
    DEFAULT_TIMEOUT_SEC,
    McpServerConfig,
    _SECRET_KEY_RE,
    _SERVER_ID_RE,
    collect_secret_values,
    load_mcp_server_configs,
    parse_server_entry,
    redact_secrets_in_text,
    sanitize_server_summary,
)
from .engines.mcp_client.manager import McpClientManager
from .engines.progress_ledger.store import ProgressLedgerStore
from .engines.sfx2d.store import SfxAssetStore
from .engines.sprite2d.mcp_ingest import process_external_image_to_sprite
from .engines.sprite2d.store import Sprite2DAssetStore

MAX_WAV_BYTES = 20 * 1024 * 1024  # 20 MB hard cap
DEFAULT_WAVEFORM_BARS = 64
MIN_WAVEFORM_BARS = 16
MAX_WAVEFORM_BARS = 160
_WINDOWS_ABS_RE = re.compile(r"^[A-Za-z]:[/\\]")
_EXTRA_SECRET_QUERY_RE = re.compile(r"^(key|sig|signature|pat|access_token|refresh_token)$", re.IGNORECASE)

_FILE_LOCK_GUARD = threading.Lock()
_FILE_LOCKS: dict[str, threading.RLock] = {}


def _path_lock(path: Path) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(str(path)))
    with _FILE_LOCK_GUARD:
        lk = _FILE_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _FILE_LOCKS[key] = lk
        return lk


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _looks_like_abs_fs_path(text: str) -> bool:
    if not text or text.startswith(("http://", "https://", "data:", "blob:")):
        return False
    if _WINDOWS_ABS_RE.match(text):
        return True
    if text.startswith("/"):
        return True
    return False


def _to_project_rel_posix(raw_path: Any, project_root: Path) -> str:
    """Convert a stored path into a safe project-relative POSIX path, never leaking host absolute paths."""
    if not isinstance(raw_path, str):
        return ""
    cleaned = raw_path.strip()
    if not cleaned or "\x00" in cleaned:
        return ""
    root_res = project_root.resolve()
    posix_candidate = cleaned.replace("\\", "/")
    if _WINDOWS_ABS_RE.match(cleaned) or Path(cleaned).is_absolute():
        try:
            rel = Path(cleaned).resolve().relative_to(root_res)
            return rel.as_posix()
        except Exception:
            return ""
    # Reject explicit parent traversal before resolving
    parts = [p for p in posix_candidate.split("/") if p]
    if ".." in parts:
        return ""
    try:
        resolved = (root_res / posix_candidate).resolve()
        rel = resolved.relative_to(root_res)
        return rel.as_posix()
    except Exception:
        return ""


def _sanitize_output_paths(raw: Any, project_root: Path) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in raw.items():
        ks = str(k or "").strip()
        if not ks:
            continue
        if isinstance(v, str):
            rel = _to_project_rel_posix(v, project_root)
            if rel:
                out[ks] = rel
        elif isinstance(v, list):
            items = [rel for item in v if isinstance(item, str) and (rel := _to_project_rel_posix(item, project_root))]
            if items:
                out[ks] = items
        elif isinstance(v, dict):
            nested = _sanitize_output_paths(v, project_root)
            if nested:
                out[ks] = nested
    return out


def _scrub_abs_paths(value: Any, project_root: Path) -> Any:
    """Recursively replace host absolute filesystem paths inside QA metadata."""
    if isinstance(value, str):
        if _looks_like_abs_fs_path(value):
            return _to_project_rel_posix(value, project_root)
        return value
    if isinstance(value, list):
        return [_scrub_abs_paths(item, project_root) for item in value]
    if isinstance(value, dict):
        return {str(k): _scrub_abs_paths(v, project_root) for k, v in value.items()}
    return value


def _resolve_safe_project_file(project_root: Path, raw_rel_path: str) -> tuple[Path, str]:
    """Validate and resolve a strictly project-contained relative file path."""
    cleaned = str(raw_rel_path or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise HTTPException(status_code=400, detail="Missing or invalid file path.")
    if _WINDOWS_ABS_RE.match(cleaned) or cleaned.startswith(("/", "\\")) or Path(cleaned).is_absolute():
        raise HTTPException(status_code=400, detail="Absolute paths are not allowed.")
    normalized = cleaned.replace("\\", "/")
    parts = [p for p in normalized.split("/") if p]
    if not parts or any(p == ".." for p in parts):
        raise HTTPException(status_code=400, detail="Path traversal is not allowed.")

    root_res = project_root.resolve()
    joined = root_res.joinpath(*parts)
    try:
        resolved = joined.resolve()
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid path: {exc}") from exc
    if resolved == root_res or not resolved.is_relative_to(root_res):
        raise HTTPException(status_code=403, detail="Path escapes project root.")
    rel_posix = resolved.relative_to(root_res).as_posix()
    return resolved, rel_posix


def _chunk_max_amplitude(raw_bytes: bytes, sample_width: int) -> float:
    """Return max normalized absolute sample amplitude (0.0..1.0) in a PCM chunk."""
    if not raw_bytes:
        return 0.0
    if sample_width == 1:
        # Unsigned 8-bit PCM centered at 128
        max_dev = max(abs(b - 128) for b in raw_bytes)
        return min(1.0, max_dev / 128.0)
    if sample_width == 2:
        count = len(raw_bytes) // 2
        if count <= 0:
            return 0.0
        samples = struct.unpack(f"<{count}h", raw_bytes[: count * 2])
        return min(1.0, max(abs(s) for s in samples) / 32768.0)
    if sample_width == 3:
        count = len(raw_bytes) // 3
        if count <= 0:
            return 0.0
        max_abs = 0
        mv = memoryview(raw_bytes)
        for i in range(0, count * 3, 3):
            val = mv[i] | (mv[i + 1] << 8) | (mv[i + 2] << 16)
            if val & 0x800000:
                val -= 0x1000000
            aval = -val if val < 0 else val
            if aval > max_abs:
                max_abs = aval
        return min(1.0, max_abs / 8388608.0)
    if sample_width == 4:
        count = len(raw_bytes) // 4
        if count <= 0:
            return 0.0
        samples = struct.unpack(f"<{count}i", raw_bytes[: count * 4])
        return min(1.0, max(abs(s) for s in samples) / 2147483648.0)
    raise ValueError(f"Unsupported PCM sample width: {sample_width} bytes")


def _extract_wav_waveform(wav_path: Path, bars: int) -> dict[str, Any]:
    """Extract normalized amplitude peaks from a PCM WAV file using Python stdlib only."""
    file_size = wav_path.stat().st_size
    if file_size > MAX_WAV_BYTES:
        raise HTTPException(status_code=413, detail=f"WAV file exceeds {MAX_WAV_BYTES // (1024 * 1024)}MB limit.")

    try:
        with wave.open(str(wav_path), "rb") as wf:
            channels = wf.getnchannels()
            sample_width = wf.getsampwidth()
            sample_rate = wf.getframerate()
            frame_count = wf.getnframes()

            if channels < 1 or sample_rate <= 0:
                raise HTTPException(status_code=400, detail="Invalid WAV stream metadata.")
            if sample_width not in (1, 2, 3, 4):
                raise HTTPException(status_code=400, detail=f"Unsupported WAV sample width: {sample_width * 8}-bit.")

            duration_sec = round(frame_count / float(sample_rate), 6) if frame_count > 0 else 0.0
            if frame_count <= 0:
                return {
                    "durationSec": 0.0,
                    "sampleRate": sample_rate,
                    "channels": channels,
                    "sampleWidth": sample_width,
                    "frameCount": 0,
                    "fileSize": file_size,
                    "peaks": [0.0] * bars,
                }

            peaks: list[float] = []
            if frame_count < bars:
                raw_all = wf.readframes(frame_count)
                frame_bytes = channels * sample_width
                frame_peaks = [
                    _chunk_max_amplitude(raw_all[idx * frame_bytes : (idx + 1) * frame_bytes], sample_width)
                    for idx in range(frame_count)
                ]
                for i in range(bars):
                    mapped = min(frame_count - 1, (i * frame_count) // bars)
                    peaks.append(round(frame_peaks[mapped], 4))
            else:
                chunk_limit = 16384
                for i in range(bars):
                    start = (i * frame_count) // bars
                    end = ((i + 1) * frame_count) // bars
                    remaining = max(1, end - start)
                    bucket_max = 0.0
                    while remaining > 0:
                        to_read = min(chunk_limit, remaining)
                        chunk = wf.readframes(to_read)
                        if not chunk:
                            break
                        amp = _chunk_max_amplitude(chunk, sample_width)
                        if amp > bucket_max:
                            bucket_max = amp
                        remaining -= to_read
                    peaks.append(round(min(1.0, max(0.0, bucket_max)), 4))

            return {
                "durationSec": duration_sec,
                "sampleRate": sample_rate,
                "channels": channels,
                "sampleWidth": sample_width,
                "frameCount": frame_count,
                "fileSize": file_size,
                "peaks": peaks,
            }
    except HTTPException:
        raise
    except (wave.Error, struct.error, EOFError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"Failed to decode WAV file: {exc}") from exc


def _safe_url_for_ui(raw_url: str) -> str:
    """Strip userinfo and sensitive query parameters from MCP HTTP endpoint URLs."""
    text = str(raw_url or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    if not parsed.scheme or not parsed.netloc:
        return ""
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    filtered_q: list[tuple[str, str]] = []
    if parsed.query:
        for k, v in parse_qsl(parsed.query, keep_blank_values=True):
            if _SECRET_KEY_RE.search(k) or _EXTRA_SECRET_QUERY_RE.match(k):
                continue
            filtered_q.append((k, v))
    query = urlencode(filtered_q, doseq=True)
    return urlunparse((parsed.scheme, netloc, parsed.path, parsed.params, query, ""))


def _url_has_secret_query(raw_url: str) -> bool:
    if not raw_url:
        return False
    parsed = urlparse(raw_url)
    if parsed.username or parsed.password:
        return True
    for k, v in parse_qsl(parsed.query, keep_blank_values=True):
        if v and (_SECRET_KEY_RE.search(k) or _EXTRA_SECRET_QUERY_RE.match(k)):
            return True
    return False


def _collect_all_secrets(cfg: McpServerConfig) -> list[str]:
    secrets = list(collect_secret_values(cfg))
    if cfg.url:
        parsed = urlparse(cfg.url)
        if parsed.password and len(parsed.password) >= 4:
            secrets.append(parsed.password)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True):
            vs = str(v or "").strip()
            if len(vs) >= 4 and (_SECRET_KEY_RE.search(k) or _EXTRA_SECRET_QUERY_RE.match(k)):
                secrets.append(vs)
    return sorted(set(secrets), key=len, reverse=True)


def _build_ui_server_summary(cfg: McpServerConfig) -> dict[str, Any]:
    """Build UI-safe MCP server descriptor without ever exposing env/header values."""
    summary = sanitize_server_summary(cfg)
    summary["source"] = cfg.source
    summary["envKeys"] = sorted(cfg.env.keys())
    summary["headerKeys"] = sorted(cfg.headers.keys())
    summary["hasSecrets"] = bool(cfg.env or cfg.headers or collect_secret_values(cfg) or _url_has_secret_query(cfg.url))
    if cfg.transport == "stdio":
        summary["command"] = cfg.command
        summary["args"] = list(cfg.args)
        summary["cwd"] = cfg.cwd
        summary["url"] = ""
    else:
        safe_url = _safe_url_for_ui(cfg.url)
        parsed = urlparse(safe_url)
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        netloc = f"{host}:{parsed.port}" if parsed.port else host
        summary["endpointHost"] = f"{parsed.scheme}://{netloc}{parsed.path}" if parsed.scheme and netloc else ""
        summary["command"] = ""
        summary["args"] = []
        summary["cwd"] = ""
        summary["url"] = safe_url
    return summary


def _read_mcp_config_doc(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"mcpServers": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {"mcpServers": {}}
    if not isinstance(raw, dict):
        return {"mcpServers": {}}
    doc = dict(raw)
    if isinstance(doc.get("mcpServers"), dict):
        doc["mcpServers"] = dict(doc["mcpServers"])
    elif isinstance(doc.get("servers"), dict):
        doc["mcpServers"] = dict(doc.pop("servers"))
    else:
        doc["mcpServers"] = {}
    return doc


def _merge_secret_map(
    prev: dict[str, Any],
    incoming: dict[str, Any] | None,
    remove_keys: list[str] | None,
    *,
    preserve_existing: bool,
) -> dict[str, str]:
    out: dict[str, str] = {}
    if preserve_existing:
        for k, v in prev.items():
            ks = str(k or "").strip()
            if ks and v is not None:
                out[ks] = str(v)
    if isinstance(incoming, dict):
        for k, v in incoming.items():
            ks = str(k or "").strip()
            if not ks:
                continue
            vs = "" if v is None else str(v)
            if preserve_existing and vs.strip() in ("", "[REDACTED]"):
                continue
            if vs.strip() == "":
                out.pop(ks, None)
            else:
                out[ks] = vs
    for rk in remove_keys or ():
        rks = str(rk or "").strip()
        if rks:
            out.pop(rks, None)
    return out


class ProgressPlanReq(BaseModel):
    project_id: str | None = None
    goal: str | None = None
    features: list[dict[str, Any]] = Field(default_factory=list)
    baseVersion: str | None = None
    replace: bool = False


class ProgressUpdateReq(BaseModel):
    project_id: str | None = None
    featureId: str
    status: str
    baseVersion: str | None = None
    evidence: dict[str, Any] | None = None
    note: str = ""
    allowUnmetDependencies: bool = False


class McpServerUpsertReq(BaseModel):
    project_id: str | None = None
    scope: Literal["project", "global"] = "project"
    serverId: str
    transport: Literal["stdio", "http"] = "stdio"
    enabled: bool | None = True
    allowWrites: bool | None = False
    timeoutSec: float | None = DEFAULT_TIMEOUT_SEC
    description: str | None = ""
    command: str | None = ""
    args: list[str] | None = None
    cwd: str | None = ""
    env: dict[str, Any] | None = None
    url: str | None = ""
    headers: dict[str, Any] | None = None
    allowedTools: list[str] | None = None
    deniedTools: list[str] | None = None
    preserveExistingSecrets: bool = True
    removeEnvKeys: list[str] | None = None
    removeHeaderKeys: list[str] | None = None


class McpProbeToolsReq(BaseModel):
    project_id: str | None = None
    refresh: bool = True


class SpriteProcessExternalReq(BaseModel):
    project_id: str | None = None
    sourcePath: str
    title: str | None = ""
    exportDir: str | None = ""
    cols: int = 1
    rows: int = 1
    removeBackground: bool = True
    bgTolerance: int = 28
    maxColors: int = 0
    anchor: str = "bottom_center"
    targetWidth: int = 0
    targetHeight: int = 0
    fps: int = 8
    exportAseprite: bool = True
    exportGodot: bool = False
    assetId: str | None = None
    expectedVersionId: str | None = None


def create_stage2_ui_router(
    cfg_store: Any,
    *,
    data_dir: Path | str | None = None,
    mcp_manager: McpClientManager | None = None,
    mcp_manager_getter: Callable[[], McpClientManager | None] | None = None,
) -> APIRouter:
    """Create the FastAPI router exposing Stage 2B progress, 2D/SFX asset, waveform, and MCP config APIs."""
    router = APIRouter()
    default_mcp_mgr = mcp_manager if mcp_manager is not None else McpClientManager()

    def _data_dir() -> Path:
        if data_dir is not None:
            return Path(data_dir).resolve()
        cfg_path = getattr(cfg_store, "path", None)
        if cfg_path is not None:
            return Path(cfg_path).resolve().parent
        return APP_DATA_DIR.resolve()

    def _resolve_project(project_id: str | None) -> tuple[str, Path]:
        proj = cfg_store.get_project(project_id or None)
        if not proj:
            raise HTTPException(status_code=404, detail=f"Project not found: {project_id or ''}")
        pid = str(proj.get("id") or "").strip()
        raw_root = str(proj.get("root") or "").strip()
        if not pid or not raw_root:
            raise HTTPException(status_code=404, detail="Project is missing id or root path.")
        return pid, Path(raw_root).resolve()

    def _iter_managers() -> list[McpClientManager]:
        managers: list[McpClientManager] = [default_mcp_mgr]
        if callable(mcp_manager_getter):
            extra = mcp_manager_getter()
            if isinstance(extra, McpClientManager) and extra is not default_mcp_mgr:
                managers.append(extra)
        return managers

    async def _evict_mcp_cache(server_id: str, *, scope: str, project_id: str) -> None:
        for mgr in _iter_managers():
            if scope == "global":
                keys = [k for k in list(getattr(mgr, "_transports", {}).keys()) if len(k) == 2 and k[1] == server_id]
                tool_keys = [k for k in list(getattr(mgr, "_tool_cache", {}).keys()) if len(k) == 2 and k[1] == server_id]
                pids = {project_id} | {k[0] for k in keys} | {k[0] for k in tool_keys}
                for p in pids:
                    try:
                        await mgr.close_server(p, server_id)
                    except Exception:
                        pass
            else:
                try:
                    await mgr.close_server(project_id, server_id)
                except Exception:
                    pass

    def _mcp_config_path(scope: str, project_root: Path | None) -> Path:
        if scope == "global":
            return _data_dir() / "mcp_servers.json"
        if project_root is None:
            raise HTTPException(status_code=404, detail="Project not found.")
        return project_root.resolve() / ".gamecraft" / "mcp_servers.json"

    # ------------------------------------------------------------------
    # 1. Progress Ledger API
    # ------------------------------------------------------------------

    @router.get("/api/stage2/progress")
    async def stage2_progress_read(
        project_id: str | None = Query(default=None),
        status: str | None = Query(default=None),
    ) -> dict[str, Any]:
        pid, root = await asyncio.to_thread(_resolve_project, project_id)
        store = ProgressLedgerStore(root, pid)
        try:
            return await asyncio.to_thread(store.read, status_filter=status or "")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            return {"ok": False, "code": "LEDGER_ERROR", "message": str(exc)}

    @router.post("/api/stage2/progress/plan")
    async def stage2_progress_plan(req: ProgressPlanReq) -> dict[str, Any]:
        pid, root = await asyncio.to_thread(_resolve_project, req.project_id)
        store = ProgressLedgerStore(root, pid)
        try:
            return await asyncio.to_thread(
                store.plan_features,
                goal=req.goal,
                features=req.features,
                base_version=req.baseVersion,
                replace=bool(req.replace),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            return {"ok": False, "code": "LEDGER_ERROR", "message": str(exc)}

    @router.post("/api/stage2/progress/update")
    async def stage2_progress_update(req: ProgressUpdateReq) -> dict[str, Any]:
        pid, root = await asyncio.to_thread(_resolve_project, req.project_id)
        store = ProgressLedgerStore(root, pid)
        try:
            return await asyncio.to_thread(
                store.update_feature,
                feature_id=req.featureId,
                status=req.status,
                base_version=req.baseVersion,
                evidence=req.evidence,
                note=req.note,
                allow_unmet_dependencies=bool(req.allowUnmetDependencies),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            return {"ok": False, "code": "LEDGER_ERROR", "message": str(exc)}

    # ------------------------------------------------------------------
    # 2. 2D Sprite & SFX Assets History + WAV Waveform API
    # ------------------------------------------------------------------

    @router.get("/api/stage2/assets")
    async def stage2_assets_list(project_id: str | None = Query(default=None)) -> dict[str, Any]:
        pid, root = await asyncio.to_thread(_resolve_project, project_id)
        dd = _data_dir()

        return await asyncio.to_thread(_list_assets, pid, root, dd)

    def _list_assets(pid: str, root: Path, dd: Path) -> dict[str, Any]:
        raw_sprites = Sprite2DAssetStore(dd).list_assets(project_id=pid)
        sprites: list[dict[str, Any]] = []
        for item in raw_sprites:
            if str(item.get("projectId") or "") != pid:
                continue
            versions = []
            for ver in item.get("versions") or []:
                if not isinstance(ver, dict):
                    continue
                versions.append(
                    {
                        "versionId": str(ver.get("versionId") or ""),
                        "revision": int(ver.get("revision") or 0),
                        "savedAt": str(ver.get("savedAt") or ""),
                        "label": str(ver.get("label") or ""),
                    }
                )
            sprites.append(
                {
                    "assetId": str(item.get("assetId") or ""),
                    "title": str(item.get("title") or ""),
                    "kind": str(item.get("kind") or ""),
                    "versionId": str(item.get("versionId") or ""),
                    "revision": int(item.get("revision") or 0),
                    "updatedAt": str(item.get("updatedAt") or ""),
                    "exportDir": _to_project_rel_posix(item.get("exportDir") or "", root),
                    "previewPath": _to_project_rel_posix(item.get("previewPath") or "", root),
                    "outputPaths": _sanitize_output_paths(item.get("outputPaths"), root),
                    "qa": _scrub_abs_paths(item.get("qa") if isinstance(item.get("qa"), dict) else {}, root),
                    "versions": versions,
                }
            )
        sprites.sort(key=lambda x: (x["updatedAt"], x["assetId"]), reverse=True)

        raw_sfx = SfxAssetStore(dd).list_assets(project_id=pid)
        sfx_list: list[dict[str, Any]] = []
        for item in raw_sfx:
            if str(item.get("projectId") or "") != pid:
                continue
            wav_paths = [
                rel
                for p in (item.get("wavPaths") or [])
                if isinstance(p, str) and (rel := _to_project_rel_posix(p, root))
            ]
            versions = []
            for ver in item.get("versions") or []:
                if not isinstance(ver, dict):
                    continue
                versions.append(
                    {
                        "versionId": str(ver.get("versionId") or ""),
                        "revision": int(ver.get("revision") or 0),
                        "createdAt": str(ver.get("createdAt") or ""),
                    }
                )
            sfx_list.append(
                {
                    "assetId": str(item.get("assetId") or ""),
                    "title": str(item.get("title") or ""),
                    "versionId": str(item.get("versionId") or ""),
                    "revision": int(item.get("revision") or 0),
                    "updatedAt": str(item.get("updatedAt") or ""),
                    "exportDir": _to_project_rel_posix(item.get("exportDir") or "", root),
                    "wavPaths": wav_paths,
                    "qaSummary": _scrub_abs_paths(
                        item.get("qaSummary") if isinstance(item.get("qaSummary"), dict) else {},
                        root,
                    ),
                    "versions": versions,
                }
            )
        sfx_list.sort(key=lambda x: (x["updatedAt"], x["assetId"]), reverse=True)

        return {
            "ok": True,
            "projectId": pid,
            "sprites": sprites,
            "sfx": sfx_list,
        }

    @router.get("/api/stage2/sfx/waveform")
    async def stage2_sfx_waveform(
        project_id: str | None = Query(default=None),
        path: str = Query(...),
        bars: int = Query(default=DEFAULT_WAVEFORM_BARS),
    ) -> dict[str, Any]:
        _pid, root = await asyncio.to_thread(_resolve_project, project_id)
        target, rel_posix = _resolve_safe_project_file(root, path)
        if target.suffix.lower() != ".wav":
            raise HTTPException(status_code=400, detail="Only .wav files are supported for waveform extraction.")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="WAV file not found.")
        clamped_bars = max(MIN_WAVEFORM_BARS, min(MAX_WAVEFORM_BARS, int(bars)))
        metrics = await asyncio.to_thread(_extract_wav_waveform, target, clamped_bars)
        return {
            "ok": True,
            "path": rel_posix,
            **metrics,
        }

    # ------------------------------------------------------------------
    # 3. External MCP Server Management API
    # ------------------------------------------------------------------

    @router.get("/api/stage2/mcp-servers")
    async def stage2_mcp_list(project_id: str | None = Query(default=None)) -> dict[str, Any]:
        pid, root = await asyncio.to_thread(_resolve_project, project_id)
        cfgs = await asyncio.to_thread(load_mcp_server_configs, data_dir=_data_dir(), project_root=root)
        servers = [_build_ui_server_summary(cfgs[k]) for k in sorted(cfgs.keys())]
        return {
            "ok": True,
            "projectId": pid,
            "servers": servers,
        }

    @router.post("/api/stage2/mcp-servers/upsert")
    async def stage2_mcp_upsert(req: McpServerUpsertReq) -> dict[str, Any]:
        sid = str(req.serverId or "").strip()
        if not _SERVER_ID_RE.match(sid):
            raise HTTPException(status_code=400, detail=f"Invalid serverId: {sid!r}")

        if req.scope == "project":
            pid, root = await asyncio.to_thread(_resolve_project, req.project_id)
        else:
            try:
                pid, root = await asyncio.to_thread(_resolve_project, req.project_id)
            except HTTPException:
                pid, root = "", None

        parsed = await asyncio.to_thread(_upsert_config, req, root, sid)
        await _evict_mcp_cache(sid, scope=req.scope, project_id=pid)
        return {"ok": True, "server": _build_ui_server_summary(parsed)}

    def _upsert_config(req: McpServerUpsertReq, root: Path | None, sid: str) -> McpServerConfig:
        cfg_path = _mcp_config_path(req.scope, root)
        with _path_lock(cfg_path):
            doc = _read_mcp_config_doc(cfg_path)
            servers = doc.setdefault("mcpServers", {})
            prev_raw = servers.get(sid) if isinstance(servers.get(sid), dict) else {}
            prev_env = prev_raw.get("env") if isinstance(prev_raw.get("env"), dict) else {}
            prev_headers = prev_raw.get("headers") if isinstance(prev_raw.get("headers"), dict) else {}

            entry: dict[str, Any] = {
                "transport": req.transport,
                "enabled": True if req.enabled is None else bool(req.enabled),
                "allowWrites": False if req.allowWrites is None else bool(req.allowWrites),
                "timeoutSec": float(DEFAULT_TIMEOUT_SEC if req.timeoutSec is None else req.timeoutSec),
            }
            desc = str(req.description or "").strip()[:240]
            if desc:
                entry["description"] = desc

            if req.transport == "stdio":
                cmd = str(req.command or "").strip()
                entry["command"] = cmd
                entry["args"] = [str(a) for a in (req.args or [])]
                cwd_val = str(req.cwd or "").strip()
                if cwd_val:
                    entry["cwd"] = cwd_val
                merged_env = _merge_secret_map(
                    prev_env,
                    req.env,
                    req.removeEnvKeys,
                    preserve_existing=bool(req.preserveExistingSecrets),
                )
                if merged_env:
                    entry["env"] = merged_env
            else:
                entry["url"] = str(req.url or "").strip()
                merged_headers = _merge_secret_map(
                    prev_headers,
                    req.headers,
                    req.removeHeaderKeys,
                    preserve_existing=bool(req.preserveExistingSecrets),
                )
                if merged_headers:
                    entry["headers"] = merged_headers

            allowed = [str(t).strip() for t in (req.allowedTools or []) if isinstance(t, str) and t.strip()]
            denied = [str(t).strip() for t in (req.deniedTools or []) if isinstance(t, str) and t.strip()]
            if allowed:
                entry["allowedTools"] = allowed
            if denied:
                entry["deniedTools"] = denied

            parsed = parse_server_entry(sid, entry, source=req.scope, project_root=root)
            if parsed is None:
                raise HTTPException(status_code=400, detail=f"Invalid MCP server configuration for '{sid}'.")

            servers[sid] = entry
            _atomic_write_json(cfg_path, doc)

        return parsed

    @router.delete("/api/stage2/mcp-servers/{server_id}")
    async def stage2_mcp_delete(
        server_id: str,
        scope: str = Query(default="project"),
        project_id: str | None = Query(default=None),
    ) -> Any:
        sid = str(server_id or "").strip()
        if not _SERVER_ID_RE.match(sid):
            raise HTTPException(status_code=400, detail=f"Invalid serverId: {sid!r}")
        sc = str(scope or "").strip().lower()
        if sc not in ("project", "global"):
            raise HTTPException(status_code=400, detail="scope must be 'project' or 'global'.")

        if sc == "project":
            pid, root = await asyncio.to_thread(_resolve_project, project_id)
        else:
            try:
                pid, root = await asyncio.to_thread(_resolve_project, project_id)
            except HTTPException:
                pid, root = "", None

        removed = await asyncio.to_thread(_delete_config, sc, root, sid)
        if not removed:
            return JSONResponse(
                status_code=404,
                content={"ok": False, "code": "NOT_FOUND", "message": f"MCP server '{sid}' not found in {sc} config."},
            )

        await _evict_mcp_cache(sid, scope=sc, project_id=pid)
        return {
            "ok": True,
            "deleted": True,
            "serverId": sid,
            "scope": sc,
        }

    def _delete_config(sc: str, root: Path | None, sid: str) -> bool:
        cfg_path = _mcp_config_path(sc, root)
        removed = False
        with _path_lock(cfg_path):
            if cfg_path.is_file():
                doc = _read_mcp_config_doc(cfg_path)
                servers = doc.setdefault("mcpServers", {})
                if sid in servers:
                    servers.pop(sid, None)
                    _atomic_write_json(cfg_path, doc)
                    removed = True
        return removed

    @router.post("/api/stage2/mcp-servers/{server_id}/tools")
    async def stage2_mcp_probe_tools(server_id: str, req: McpProbeToolsReq) -> dict[str, Any]:
        sid = str(server_id or "").strip()
        if not _SERVER_ID_RE.match(sid):
            raise HTTPException(status_code=400, detail=f"Invalid serverId: {sid!r}")

        pid, root = await asyncio.to_thread(_resolve_project, req.project_id)
        cfgs = await asyncio.to_thread(load_mcp_server_configs, data_dir=_data_dir(), project_root=root)
        cfg = cfgs.get(sid)
        if cfg is None:
            return {"ok": False, "serverId": sid, "code": "NOT_FOUND", "error": f"MCP server '{sid}' not found."}

        secrets = _collect_all_secrets(cfg)
        timeout_sec = max(1.0, min(60.0, float(cfg.timeout_sec or DEFAULT_TIMEOUT_SEC)))
        try:
            tools = await asyncio.wait_for(
                default_mcp_mgr.list_tools(pid, cfg, refresh=bool(req.refresh)),
                timeout=timeout_sec,
            )
            return {
                "ok": True,
                "serverId": sid,
                "tools": tools,
            }
        except asyncio.TimeoutError:
            return {
                "ok": False,
                "serverId": sid,
                "error": f"MCP tool probe timed out after {timeout_sec:.1f}s",
            }
        except Exception as exc:
            err_text = redact_secrets_in_text(str(exc) or exc.__class__.__name__, secrets)
            return {
                "ok": False,
                "serverId": sid,
                "error": err_text,
            }

    # ------------------------------------------------------------------
    # 4. External Image -> Sprite2D Deterministic Ingest API
    # ------------------------------------------------------------------

    @router.post("/api/stage2/sprite/process-external")
    async def stage2_sprite_process_external(req: SpriteProcessExternalReq) -> dict[str, Any]:
        pid, root = await asyncio.to_thread(_resolve_project, req.project_id)
        root_str = str(root)
        try:
            return await asyncio.to_thread(
                process_external_image_to_sprite,
                project_root=root,
                project_id=pid,
                data_dir=_data_dir(),
                source_rel_path=req.sourcePath,
                title=req.title or "",
                export_dir=req.exportDir or "",
                cols=req.cols,
                rows=req.rows,
                remove_background=req.removeBackground,
                bg_tolerance=req.bgTolerance,
                max_colors=req.maxColors,
                anchor=req.anchor,
                target_width=req.targetWidth,
                target_height=req.targetHeight,
                fps=req.fps,
                export_aseprite=req.exportAseprite,
                export_godot=req.exportGodot,
                asset_id=req.assetId,
                expected_version_id=req.expectedVersionId,
            )
        except PermissionError as exc:
            detail = str(exc).replace(root_str, "<project>")
            raise HTTPException(status_code=403, detail=detail) from exc
        except FileNotFoundError as exc:
            detail = str(exc).replace(root_str, "<project>")
            raise HTTPException(status_code=404, detail=detail) from exc
        except ValueError as exc:
            detail = str(exc).replace(root_str, "<project>")
            raise HTTPException(status_code=400, detail=detail) from exc

    return router
