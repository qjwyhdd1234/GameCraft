"""Project-scoped and global MCP Server configuration loader with strict validation and secret redaction."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DEFAULT_TIMEOUT_SEC = 25.0
MAX_TIMEOUT_SEC = 120.0
MAX_OUTPUT_CHARS = 24_000
MAX_SERVERS = 32

_SERVER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SECRET_KEY_RE = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|auth|bearer|cookie|credential|private[_-]?key)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class McpServerConfig:
    """Validated configuration for one external MCP server."""

    server_id: str
    transport: str  # "stdio" | "http"
    source: str  # "project" | "global" | "ctx"
    enabled: bool = True
    # stdio fields
    command: str = ""
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    cwd: str = ""
    # http fields
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    # security & safety policy
    allow_writes: bool = False
    allowed_tools: frozenset[str] = field(default_factory=frozenset)
    denied_tools: frozenset[str] = field(default_factory=frozenset)
    timeout_sec: float = DEFAULT_TIMEOUT_SEC
    description: str = ""


def _bounded_timeout(raw: Any) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SEC
    if val != val or val <= 0:
        return DEFAULT_TIMEOUT_SEC
    return max(1.0, min(MAX_TIMEOUT_SEC, val))


def _str_dict(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        ks = str(k or "").strip()
        if ks and v is not None:
            out[ks] = str(v)
    return out


def _str_set(raw: Any) -> frozenset[str]:
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return frozenset()
    return frozenset(str(x).strip() for x in raw if isinstance(x, str) and x.strip())


def parse_server_entry(server_id: str, raw: Any, *, source: str, project_root: Path | None = None) -> McpServerConfig | None:
    """Parse one `mcpServers.<id>` entry (compatible with Claude Desktop / Cursor / Antigravity JSON)."""
    sid = str(server_id or "").strip()
    if not _SERVER_ID_RE.match(sid) or not isinstance(raw, dict):
        return None
    enabled = bool(raw.get("enabled", True)) and not bool(raw.get("disabled", False))

    raw_transport = str(raw.get("transport") or raw.get("type") or "").strip().lower()
    raw_url = str(raw.get("url") or raw.get("serverUrl") or raw.get("endpoint") or "").strip()
    raw_cmd = str(raw.get("command") or "").strip()

    if raw_transport in ("http", "streamable_http", "streamable-http", "sse") or (not raw_transport and raw_url):
        parsed = urlparse(raw_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return None
        transport = "http"
        command = ""
        args: tuple[str, ...] = ()
        cwd = ""
    elif raw_transport in ("stdio", "") and raw_cmd:
        transport = "stdio"
        command = raw_cmd
        raw_args = raw.get("args")
        args = tuple(str(a) for a in raw_args) if isinstance(raw_args, list) else ()
        raw_cwd = str(raw.get("cwd") or "").strip()
        if raw_cwd and project_root is not None:
            # Resolve relative cwd strictly inside project_root
            cand = Path(raw_cwd)
            if not cand.is_absolute():
                resolved = (project_root.resolve() / cand).resolve()
                if not resolved.is_relative_to(project_root.resolve()):
                    return None
                cwd = str(resolved)
            else:
                cwd = str(cand)
        else:
            cwd = raw_cwd
    else:
        return None

    return McpServerConfig(
        server_id=sid,
        transport=transport,
        source=source,
        enabled=enabled,
        command=command,
        args=args,
        env=_str_dict(raw.get("env")),
        cwd=cwd,
        url=raw_url if transport == "http" else "",
        headers=_str_dict(raw.get("headers")),
        allow_writes=bool(raw.get("allowWrites", raw.get("allow_writes", False))),
        allowed_tools=_str_set(raw.get("allowedTools") or raw.get("allowed_tools")),
        denied_tools=_str_set(raw.get("deniedTools") or raw.get("denied_tools")),
        timeout_sec=_bounded_timeout(raw.get("timeoutSec", raw.get("timeout", DEFAULT_TIMEOUT_SEC))),
        description=str(raw.get("description") or "").strip()[:240],
    )


def _read_servers_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    if not isinstance(doc, dict):
        return {}
    if isinstance(doc.get("mcpServers"), dict):
        return dict(doc["mcpServers"])
    if isinstance(doc.get("servers"), dict):
        return dict(doc["servers"])
    return {}


def load_mcp_server_configs(
    *,
    data_dir: Path | None = None,
    project_root: Path | None = None,
    inline_servers: dict[str, Any] | None = None,
) -> dict[str, McpServerConfig]:
    """Load merged MCP server configs in deterministic precedence: global < project < explicit ctx."""
    merged: dict[str, McpServerConfig] = {}

    # 1) Global data_dir/config.json ("mcpServers") and data_dir/mcp_servers.json
    if data_dir is not None:
        dd = Path(data_dir)
        for fp in (dd / "config.json", dd / "mcp_servers.json"):
            for sid, raw in _read_servers_dict(fp).items():
                parsed = parse_server_entry(sid, raw, source="global", project_root=project_root)
                if parsed is not None:
                    merged[parsed.server_id] = parsed

    # 2) Project-scoped <project_root>/.gamecraft/mcp_servers.json (strictly isolated per project)
    if project_root is not None:
        pr = Path(project_root).resolve()
        proj_cfg = pr / ".gamecraft" / "mcp_servers.json"
        for sid, raw in _read_servers_dict(proj_cfg).items():
            parsed = parse_server_entry(sid, raw, source="project", project_root=pr)
            if parsed is not None:
                merged[parsed.server_id] = parsed

    # 3) Explicit inline overrides (for testing or scoped runtime injection)
    if isinstance(inline_servers, dict):
        for sid, raw in inline_servers.items():
            parsed = parse_server_entry(sid, raw, source="ctx", project_root=project_root)
            if parsed is not None:
                merged[parsed.server_id] = parsed

    # Enforce hard ceiling deterministically
    if len(merged) > MAX_SERVERS:
        keys = sorted(merged.keys())[:MAX_SERVERS]
        merged = {k: merged[k] for k in keys}
    return merged


def collect_secret_values(cfg: McpServerConfig) -> list[str]:
    """Collect configured secret values so error messages and outputs never leak credentials."""
    secrets: list[str] = []
    for k, v in list(cfg.env.items()) + list(cfg.headers.items()):
        val = str(v or "").strip()
        if not val or len(val) < 4:
            continue
        if _SECRET_KEY_RE.search(k) or k.lower() in ("authorization", "x-api-key"):
            secrets.append(val)
            if " " in val:
                tail = val.rsplit(" ", 1)[-1].strip()
                if len(tail) >= 4:
                    secrets.append(tail)
    return sorted(set(secrets), key=len, reverse=True)


def redact_secrets_in_text(text: str, secret_values: list[str] | tuple[str, ...]) -> str:
    """Replace any configured secret strings inside output or error text with `[REDACTED]`."""
    out = str(text or "")
    for sec in secret_values:
        if sec and sec in out:
            out = out.replace(sec, "[REDACTED]")
    return out


def sanitize_server_summary(cfg: McpServerConfig) -> dict[str, Any]:
    """Model-safe server descriptor: NEVER exposes env values, header values, or secrets."""
    summary: dict[str, Any] = {
        "serverId": cfg.server_id,
        "transport": cfg.transport,
        "source": cfg.source,
        "enabled": cfg.enabled,
        "allowWrites": cfg.allow_writes,
        "timeoutSec": cfg.timeout_sec,
        "description": cfg.description,
    }
    if cfg.transport == "stdio":
        summary["command"] = os.path.basename(cfg.command) or cfg.command
        summary["argCount"] = len(cfg.args)
        summary["envKeys"] = sorted(cfg.env.keys())
    else:
        parsed = urlparse(cfg.url)
        summary["endpointHost"] = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        summary["headerKeys"] = sorted(cfg.headers.keys())
    if cfg.allowed_tools:
        summary["allowedTools"] = sorted(cfg.allowed_tools)
    if cfg.denied_tools:
        summary["deniedTools"] = sorted(cfg.denied_tools)
    return summary
