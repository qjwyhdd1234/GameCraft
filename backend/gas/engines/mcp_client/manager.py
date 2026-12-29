"""Pooled, project-scoped MCP Client Manager with tool discovery, policy enforcement, and bounded result projection."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import re
import tempfile
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from .config import (
    MAX_OUTPUT_CHARS,
    McpServerConfig,
    collect_secret_values,
    load_mcp_server_configs,
    redact_secrets_in_text,
    sanitize_server_summary,
)
from .transport import (
    HttpMcpTransport,
    McpTransport,
    McpTransportError,
    StdioMcpTransport,
)


def _classify_tool_annotations(raw_tool: dict[str, Any]) -> dict[str, Any]:
    """Read standard MCP ToolAnnotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`)."""
    ann = raw_tool.get("annotations") if isinstance(raw_tool.get("annotations"), dict) else {}
    # Conservative security default: unannotated external MCP tools are NEVER treated as read-only!
    read_only = ann.get("readOnlyHint") is True
    destructive = ann.get("destructiveHint") is True
    idempotent = ann.get("idempotentHint") is True
    open_world = ann.get("openWorldHint") is True
    return {
        "readOnly": read_only,
        "destructive": destructive,
        "idempotent": idempotent,
        "openWorld": open_world,
    }


MAX_MCP_IMAGE_BYTES = 16 * 1024 * 1024
_MAX_MCP_IMAGE_PIXELS = 4096 * 4096
_ALLOWED_IMAGE_FORMATS: dict[str, tuple[str, str]] = {
    "PNG": ("png", "image/png"),
    "JPEG": ("jpg", "image/jpeg"),
    "WEBP": ("webp", "image/webp"),
}
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _safe_artifact_token(raw: str, fallback: str) -> str:
    cleaned = _SAFE_NAME_RE.sub("_", str(raw or "").strip()).strip("_-")
    return (cleaned or fallback)[:32]


def _save_mcp_image_block(
    blk: dict[str, Any],
    *,
    artifact_dir: Path,
    project_root: Path | None,
    server_id: str,
    tool_name: str,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Validate and atomically persist a base64 MCP image block into artifact_dir."""
    btype = str(blk.get("type") or "image")
    raw_b64 = blk.get("data")
    if raw_b64 is None:
        raw_b64 = blk.get("blob")
    raw_b64_str = str(raw_b64 or "")
    clean_b64 = "".join(raw_b64_str.split())
    if clean_b64.startswith("data:") and ";base64," in clean_b64:
        clean_b64 = clean_b64.split(";base64,", 1)[1]

    est_bytes = (len(clean_b64) * 3) // 4
    base_omitted: dict[str, Any] = {
        "type": btype,
        "mimeType": str(blk.get("mimeType") or "application/octet-stream"),
        "byteEstimate": est_bytes,
        **({"uri": str(blk["uri"])} if "uri" in blk else {}),
        "omittedBinary": True,
    }
    if not clean_b64:
        base_omitted["omittedReason"] = "empty_image_data"
        return base_omitted, None

    max_b64_len = ((MAX_MCP_IMAGE_BYTES + 2) // 3) * 4 + 4
    if len(clean_b64) > max_b64_len:
        base_omitted["omittedReason"] = "exceeds_max_image_bytes"
        return base_omitted, None

    try:
        raw = base64.b64decode(clean_b64, validate=True)
    except (binascii.Error, ValueError):
        base_omitted["omittedReason"] = "invalid_base64"
        return base_omitted, None

    if len(raw) > MAX_MCP_IMAGE_BYTES:
        base_omitted["byteEstimate"] = len(raw)
        base_omitted["omittedReason"] = "exceeds_max_image_bytes"
        return base_omitted, None

    old_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = _MAX_MCP_IMAGE_PIXELS
    try:
        with Image.open(BytesIO(raw)) as im_verify:
            im_verify.verify()
        with Image.open(BytesIO(raw)) as im_decode:
            fmt = str(im_decode.format or "").upper()
            fmt_info = _ALLOWED_IMAGE_FORMATS.get(fmt)
            if fmt_info is None:
                base_omitted["byteEstimate"] = len(raw)
                base_omitted["omittedReason"] = "unsupported_image_format"
                return base_omitted, None
            width, height = im_decode.size
            if width <= 0 or height <= 0 or width * height > _MAX_MCP_IMAGE_PIXELS:
                base_omitted["byteEstimate"] = len(raw)
                base_omitted["omittedReason"] = "invalid_image_dimensions"
                return base_omitted, None
            im_decode.load()
    except Exception:
        base_omitted["byteEstimate"] = len(raw)
        base_omitted["omittedReason"] = "invalid_image"
        return base_omitted, None
    finally:
        Image.MAX_IMAGE_PIXELS = old_limit

    ext, norm_mime = fmt_info
    safe_server = _safe_artifact_token(server_id, "mcp")
    safe_tool = _safe_artifact_token(tool_name, "tool")
    uid = uuid.uuid4().hex[:10]

    art_root = Path(artifact_dir).resolve()
    art_root.mkdir(parents=True, exist_ok=True)
    filename = f"{safe_server}_{safe_tool}_{uid}.{ext}"
    dest = (art_root / filename).resolve()
    if dest.parent != art_root or not dest.is_relative_to(art_root):
        base_omitted["byteEstimate"] = len(raw)
        base_omitted["omittedReason"] = "invalid_artifact_path"
        return base_omitted, None

    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.stem}.", suffix=".tmp", dir=str(art_root))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    entry: dict[str, Any] = {
        "type": btype,
        "mimeType": norm_mime,
        "bytes": len(raw),
        "byteEstimate": len(raw),
        "width": width,
        "height": height,
        "format": fmt,
        "savedPath": str(dest),
        "omittedBinary": False,
    }
    if "uri" in blk:
        entry["uri"] = str(blk["uri"])

    rel_path = ""
    if project_root is not None:
        proj_res = Path(project_root).resolve()
        if dest.is_relative_to(proj_res):
            rel_path = dest.relative_to(proj_res).as_posix()
            entry["relativePath"] = rel_path

    summary_item: dict[str, Any] = {
        "savedPath": str(dest),
        "format": fmt,
        "mimeType": norm_mime,
        "width": width,
        "height": height,
        "bytes": len(raw),
    }
    if rel_path:
        summary_item["relativePath"] = rel_path
    return entry, summary_item


def _normalize_mcp_content(
    raw_result: Any,
    secret_values: list[str],
    *,
    max_chars: int = MAX_OUTPUT_CHARS,
    artifact_dir: Path | None = None,
    project_root: Path | None = None,
    server_id: str = "",
    tool_name: str = "",
) -> dict[str, Any]:
    """Normalize MCP `tools/call` or `resources/read` payloads with secret redaction & hard size bounds."""
    is_error = bool(isinstance(raw_result, dict) and raw_result.get("isError") is True)
    blocks_out: list[dict[str, Any]] = []
    saved_images: list[dict[str, Any]] = []
    text_parts: list[str] = []
    used = 0
    truncated = False

    raw_blocks = []
    if isinstance(raw_result, dict):
        if isinstance(raw_result.get("content"), list):
            raw_blocks = raw_result["content"]
        elif isinstance(raw_result.get("contents"), list):
            raw_blocks = raw_result["contents"]
    elif isinstance(raw_result, str):
        raw_blocks = [{"type": "text", "text": raw_result}]

    for blk in raw_blocks:
        if not isinstance(blk, dict):
            continue
        btype = str(blk.get("type") or ("resource" if "uri" in blk else "text"))
        if "text" in blk and isinstance(blk["text"], str):
            clean = redact_secrets_in_text(blk["text"], secret_values)
            rem = max(0, max_chars - used)
            if len(clean) > rem:
                clean = clean[:rem]
                truncated = True
            used += len(clean)
            entry: dict[str, Any] = {"type": btype, "text": clean}
            if "uri" in blk:
                entry["uri"] = str(blk["uri"])
            if "mimeType" in blk:
                entry["mimeType"] = str(blk["mimeType"])
            blocks_out.append(entry)
            if clean:
                text_parts.append(clean)
            if truncated:
                break
        elif btype == "image" or "blob" in blk:
            if artifact_dir is not None and btype == "image":
                img_entry, saved_meta = _save_mcp_image_block(
                    blk,
                    artifact_dir=artifact_dir,
                    project_root=project_root,
                    server_id=server_id,
                    tool_name=tool_name,
                )
                blocks_out.append(img_entry)
                if saved_meta is not None:
                    saved_images.append(saved_meta)
            else:
                b64 = str(blk.get("data") or blk.get("blob") or "")
                blocks_out.append(
                    {
                        "type": btype,
                        "mimeType": str(blk.get("mimeType") or "application/octet-stream"),
                        "byteEstimate": (len(b64) * 3) // 4,
                        **({"uri": str(blk["uri"])} if "uri" in blk else {}),
                        "omittedBinary": True,
                    }
                )
        else:
            dumped = redact_secrets_in_text(json.dumps(blk, ensure_ascii=False, default=str), secret_values)
            rem = max(0, max_chars - used)
            if len(dumped) > rem:
                dumped = dumped[:rem]
                truncated = True
            used += len(dumped)
            blocks_out.append({"type": btype, "raw": dumped})
            if truncated:
                break

    structured = None
    if isinstance(raw_result, dict) and isinstance(raw_result.get("structuredContent"), (dict, list)):
        s_txt = redact_secrets_in_text(
            json.dumps(raw_result["structuredContent"], ensure_ascii=False, default=str),
            secret_values,
        )
        if len(s_txt) <= max_chars:
            try:
                structured = json.loads(s_txt)
            except ValueError:
                structured = None
        else:
            truncated = True

    combined_text = "\n".join(text_parts)
    if len(combined_text) > max_chars:
        combined_text = combined_text[:max_chars]
        truncated = True

    return {
        "isError": is_error,
        "text": combined_text,
        "blocks": blocks_out,
        "savedImages": saved_images,
        **({"structuredContent": structured} if structured is not None else {}),
        "truncated": truncated,
        "returnedChars": len(combined_text),
    }


class McpClientManager:
    """Manages external MCP server transports and tool catalogs scoped to `(project_id, server_id)`."""

    def __init__(self, *, http_transport_factory: Any = None) -> None:
        self._http_transport_factory = http_transport_factory
        self._transports: dict[tuple[str, str], tuple[McpServerConfig, McpTransport]] = {}
        self._tool_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._lock = asyncio.Lock()

    def load_configs(
        self,
        *,
        data_dir: Path | None = None,
        project_root: Path | None = None,
        inline_servers: dict[str, Any] | None = None,
    ) -> dict[str, McpServerConfig]:
        return load_mcp_server_configs(
            data_dir=data_dir,
            project_root=project_root,
            inline_servers=inline_servers,
        )

    def _create_transport(self, cfg: McpServerConfig) -> McpTransport:
        if cfg.transport == "stdio":
            return StdioMcpTransport(cfg)
        custom_http: httpx.AsyncBaseTransport | None = None
        if callable(self._http_transport_factory):
            custom_http = self._http_transport_factory(cfg)
        return HttpMcpTransport(cfg, http_transport=custom_http)

    async def get_transport(self, project_id: str, cfg: McpServerConfig) -> McpTransport:
        key = (str(project_id or ""), cfg.server_id)
        async with self._lock:
            existing = self._transports.get(key)
            if existing is not None:
                old_cfg, tr = existing
                if old_cfg == cfg and tr.is_ready:
                    return tr
                await tr.close()
                self._transports.pop(key, None)
                self._tool_cache.pop(key, None)
            tr = self._create_transport(cfg)
            self._transports[key] = (cfg, tr)
        try:
            await tr.ensure_initialized()
        except Exception:
            await tr.close()
            async with self._lock:
                self._transports.pop(key, None)
            raise
        return tr

    def _is_tool_allowed_by_config(self, cfg: McpServerConfig, tool_name: str) -> tuple[bool, str]:
        if tool_name in cfg.denied_tools:
            return False, f"工具 '{tool_name}' 已被 MCP 服务 '{cfg.server_id}' 的 deniedTools 禁止。"
        if cfg.allowed_tools and tool_name not in cfg.allowed_tools:
            return False, f"工具 '{tool_name}' 不在 MCP 服务 '{cfg.server_id}' 的 allowedTools 白名单中。"
        return True, ""

    async def list_tools(
        self,
        project_id: str,
        cfg: McpServerConfig,
        *,
        refresh: bool = False,
        query: str = "",
        limit: int = 40,
    ) -> list[dict[str, Any]]:
        key = (str(project_id or ""), cfg.server_id)
        raw_tools: list[dict[str, Any]] | None = None if refresh else self._tool_cache.get(key)
        if raw_tools is None:
            tr = await self.get_transport(project_id, cfg)
            res = await tr.request("tools/list", {})
            items = res.get("tools") if isinstance(res, dict) and isinstance(res.get("tools"), list) else []
            normalized: list[dict[str, Any]] = []
            for t in items:
                if not isinstance(t, dict) or not isinstance(t.get("name"), str) or not t["name"].strip():
                    continue
                tname = t["name"].strip()
                allowed, _ = self._is_tool_allowed_by_config(cfg, tname)
                if not allowed:
                    continue
                flags = _classify_tool_annotations(t)
                normalized.append(
                    {
                        "serverId": cfg.server_id,
                        "name": tname,
                        "description": str(t.get("description") or "").strip()[:400],
                        "inputSchema": t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {"type": "object", "properties": {}},
                        "annotations": flags,
                        "writeAllowed": True if flags["readOnly"] else bool(cfg.allow_writes),
                    }
                )
            self._tool_cache[key] = normalized
            raw_tools = normalized

        q = str(query or "").strip().lower()
        filtered = [
            t
            for t in raw_tools
            if not q or q in t["name"].lower() or q in t["description"].lower()
        ]
        eff_limit = max(1, min(100, int(limit)))
        return filtered[:eff_limit]

    async def call_tool(
        self,
        project_id: str,
        cfg: McpServerConfig,
        *,
        tool_name: str,
        arguments: dict[str, Any],
        read_only_mode: bool,
        artifact_dir: Path | None = None,
        project_root: Path | None = None,
    ) -> dict[str, Any]:
        tname = str(tool_name or "").strip()
        if not tname:
            raise ValueError("缺少外部 MCP 工具名 tool。")
        allowed, deny_reason = self._is_tool_allowed_by_config(cfg, tname)
        if not allowed:
            raise PermissionError(deny_reason)

        # Always resolve tool metadata first so readOnlyHint / allowWrites policy is enforced strictly!
        catalog = await self.list_tools(project_id, cfg, refresh=False, limit=100)
        tool_meta = next((t for t in catalog if t["name"] == tname), None)
        if tool_meta is None:
            catalog = await self.list_tools(project_id, cfg, refresh=True, limit=100)
            tool_meta = next((t for t in catalog if t["name"] == tname), None)
        if tool_meta is None:
            raise LookupError(f"MCP 服务 '{cfg.server_id}' 未暴露工具 '{tname}'。")

        is_read_only_tool = bool((tool_meta.get("annotations") or {}).get("readOnly") is True)
        if read_only_mode and not is_read_only_tool:
            raise PermissionError(
                f"当前处于只读/非写入模式，外部 MCP 工具 '{cfg.server_id}.{tname}' 未声明 readOnlyHint=true，已拒绝执行。"
            )
        if not is_read_only_tool and not cfg.allow_writes:
            raise PermissionError(
                f"外部 MCP 服务 '{cfg.server_id}' 默认禁止写入类工具（allowWrites=false），已拒绝执行 '{tname}'。"
            )

        tr = await self.get_transport(project_id, cfg)
        raw_res = await tr.request("tools/call", {"name": tname, "arguments": dict(arguments or {})})
        secrets = collect_secret_values(cfg)
        norm = _normalize_mcp_content(
            raw_res,
            secrets,
            artifact_dir=artifact_dir,
            project_root=project_root,
            server_id=cfg.server_id,
            tool_name=tname,
        )
        return {
            "serverId": cfg.server_id,
            "tool": tname,
            "readOnlyTool": is_read_only_tool,
            "externalSideEffect": not is_read_only_tool,
            "result": norm,
        }

    async def list_resources(self, project_id: str, cfg: McpServerConfig) -> list[dict[str, Any]]:
        tr = await self.get_transport(project_id, cfg)
        res = await tr.request("resources/list", {})
        items = res.get("resources") if isinstance(res, dict) and isinstance(res.get("resources"), list) else []
        out: list[dict[str, Any]] = []
        for r in items[:100]:
            if isinstance(r, dict) and isinstance(r.get("uri"), str):
                out.append(
                    {
                        "uri": r["uri"],
                        "name": str(r.get("name") or r["uri"]),
                        "description": str(r.get("description") or "")[:240],
                        "mimeType": str(r.get("mimeType") or ""),
                    }
                )
        return out

    async def read_resource(self, project_id: str, cfg: McpServerConfig, *, uri: str) -> dict[str, Any]:
        clean_uri = str(uri or "").strip()
        if not clean_uri:
            raise ValueError("缺少资源 URI。")
        tr = await self.get_transport(project_id, cfg)
        raw_res = await tr.request("resources/read", {"uri": clean_uri})
        secrets = collect_secret_values(cfg)
        return {
            "serverId": cfg.server_id,
            "uri": clean_uri,
            "result": _normalize_mcp_content(raw_res, secrets),
        }

    async def close_server(self, project_id: str, server_id: str) -> None:
        key = (str(project_id or ""), str(server_id or ""))
        async with self._lock:
            entry = self._transports.pop(key, None)
            self._tool_cache.pop(key, None)
        if entry is not None:
            await entry[1].close()

    async def close_all(self) -> None:
        async with self._lock:
            entries = list(self._transports.values())
            self._transports.clear()
            self._tool_cache.clear()
        for _, tr in entries:
            try:
                await tr.close()
            except Exception:
                pass

    def list_server_summaries(
        self,
        *,
        data_dir: Path | None = None,
        project_root: Path | None = None,
        inline_servers: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        cfgs = self.load_configs(data_dir=data_dir, project_root=project_root, inline_servers=inline_servers)
        return [sanitize_server_summary(cfgs[k]) for k in sorted(cfgs.keys())]
