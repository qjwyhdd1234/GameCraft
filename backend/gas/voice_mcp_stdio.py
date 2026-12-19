"""Pure-stdlib cross-platform MCP stdio <-> GameCraft Voice HTTP bridge.

Invoked via:
    GameCraft.exe --voice-mcp-stdio
    python dreamcraft_entry.py --voice-mcp-stdio

Intercepted in `dreamcraft_entry.py` BEFORE importing uvicorn / FastAPI / WebView so startup
takes <100ms, uses minimal RAM, works identically on Windows and macOS, and never writes logs
to stdout (strictly preserving JSON-RPC 2.0 framing for Freefall / Claude / Cursor / Opensky).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request
from typing import Any


def _app_data_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "GameAgentStudio"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "GameAgentStudio"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "GameAgentStudio"


def _discover_voice_mcp_endpoint(explicit_url: str = "") -> tuple[str, str]:
    """Return `(voice_mcp_url, error_hint)` without requiring hardcoded secrets in client config."""
    if explicit_url.strip():
        return explicit_url.strip(), ""
    env_url = os.environ.get("GAMECRAFT_VOICE_MCP_URL", "").strip()
    if env_url:
        return env_url, ""

    data_dir = _app_data_dir()
    port = 47891
    cfg_path = data_dir / "config.json"
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            gw = cfg.get("mcpGateway") if isinstance(cfg, dict) else None
            if isinstance(gw, dict) and gw.get("port"):
                port = int(gw["port"])
        except Exception:
            pass

    secret = ""
    sec_path = data_dir / "mcp_gateway_secret.json"
    if sec_path.is_file():
        try:
            sdata = json.loads(sec_path.read_text(encoding="utf-8"))
            secret = str(sdata.get("token") or "").strip()
        except Exception:
            pass

    if not secret:
        return "", "尚未找到 GameCraft 本机密钥，请先启动 GameCraft 主程序。"
    return f"http://127.0.0.1:{port}/mcp-voice/{secret}", ""


def _read_message(stdin_buf: Any) -> tuple[dict[str, Any] | None, bool]:
    """Read one JSON-RPC message supporting both newline-delimited JSON and Content-Length framing.

    Returns `(parsed_dict_or_none, used_content_length_framing)`.
    """
    while True:
        line = stdin_buf.readline()
        if not line:
            return None, False
        stripped = line.strip()
        if not stripped:
            continue
        low = stripped.lower()
        if low.startswith(b"content-length:"):
            try:
                length = int(stripped.split(b":", 1)[1].strip())
            except ValueError:
                continue
            # Consume remaining headers until blank line
            while True:
                hdr = stdin_buf.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stdin_buf.read(length)
            if not body:
                return None, True
            return json.loads(body.decode("utf-8", errors="replace")), True
        return json.loads(stripped.decode("utf-8", errors="replace")), False


def _write_message(stdout_buf: Any, msg: dict[str, Any], use_content_length: bool) -> None:
    raw = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if use_content_length:
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        stdout_buf.write(header + raw)
    else:
        stdout_buf.write(raw + b"\n")
    stdout_buf.flush()


def _forward_to_http(url: str, payload: dict[str, Any], client_name: str = "") -> dict[str, Any] | None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-GameCraft-Voice-Transport": "stdio",
    }
    if client_name:
        headers["X-GameCraft-Voice-Client"] = client_name
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    # Never route loopback traffic through system HTTP proxy
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=120.0) as resp:
            if resp.status == 202:
                return None
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:300]
        return {
            "jsonrpc": "2.0",
            "id": payload.get("id"),
            "error": {"code": -32000, "message": f"GameCraft Voice MCP HTTP {exc.code}: {err_body}"},
        }
    except Exception as exc:
        # Friendly offline response so voice agents speak naturally instead of crashing
        method = str(payload.get("method") or "")
        req_id = payload.get("id")
        if req_id is None:
            return None
        if method == "tools/call":
            offline_payload = {
                "ok": False,
                "mode": "sync",
                "spokenSummary": "GameCraft 主程序还没打开，请先启动 GameCraft 再继续语音协作。",
                "error": str(exc),
            }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": json.dumps(offline_payload, ensure_ascii=False)}],
                },
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32001, "message": f"无法连接 GameCraft Voice MCP ({url}): {exc}"},
        }


def run_voice_mcp_stdio(argv: list[str] | None = None) -> int:
    args = list(argv or [])
    explicit_url = ""
    client_name = "Stdio Voice MCP"
    i = 0
    while i < len(args):
        if args[i] == "--url" and i + 1 < len(args):
            explicit_url = args[i + 1]
            i += 2
            continue
        if args[i] == "--client" and i + 1 < len(args):
            client_name = args[i + 1]
            i += 2
            continue
        i += 1

    if sys.stdin is None or sys.stdout is None:
        return 1

    stdin_buf = getattr(sys.stdin, "buffer", sys.stdin)
    stdout_buf = getattr(sys.stdout, "buffer", sys.stdout)

    while True:
        try:
            msg, framed = _read_message(stdin_buf)
        except Exception as exc:
            err_msg = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            try:
                _write_message(stdout_buf, err_msg, False)
            except Exception:
                break
            continue

        if msg is None:
            break

        # Capture clientInfo.name during initialize for Dynamic Island badge!
        if str(msg.get("method") or "") == "initialize":
            cinfo = (msg.get("params") or {}).get("clientInfo") if isinstance(msg.get("params"), dict) else None
            if isinstance(cinfo, dict) and str(cinfo.get("name") or "").strip():
                client_name = str(cinfo["name"]).strip()[:40]

        deadline = time.monotonic() + 12.0
        resp = None
        last_err_hint = ""
        while True:
            url, err_hint = _discover_voice_mcp_endpoint(explicit_url)
            last_err_hint = err_hint
            if url:
                resp = _forward_to_http(url, msg, client_name=client_name)
                if resp is None:
                    break
                err_obj = resp.get("error") if isinstance(resp, dict) else None
                res_obj = resp.get("result") if isinstance(resp, dict) else None
                is_offline = (isinstance(err_obj, dict) and err_obj.get("code") == -32001) or (
                    isinstance(res_obj, dict) and res_obj.get("isError") is True
                    and "GameCraft 主程序还没打开" in str(res_obj.get("content") or "")
                )
                if not is_offline:
                    break
            if time.monotonic() >= deadline:
                if not url and msg.get("id") is not None:
                    resp = {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32002, "message": last_err_hint}}
                break
            time.sleep(0.4)
        if resp is not None:
            try:
                _write_message(stdout_buf, resp, framed)
            except Exception:
                break

    return 0


if __name__ == "__main__":
    raise SystemExit(run_voice_mcp_stdio(sys.argv[1:]))
