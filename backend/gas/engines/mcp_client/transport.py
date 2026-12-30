"""Async JSON-RPC 2.0 MCP Client transports: stdio subprocess and Streamable HTTP / SSE."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from abc import ABC, abstractmethod
from typing import Any

import httpx

from ... import __version__
from .config import McpServerConfig, collect_secret_values, redact_secrets_in_text

MCP_PROTOCOL_VERSION = "2025-03-26"
CLIENT_INFO = {"name": "GameCraft", "version": __version__}

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_MAX_STDIO_LINE_BYTES = 8 * 1024 * 1024  # 8 MiB ceiling for single JSON-RPC line


class McpTransportError(RuntimeError):
    """Base error for MCP transport failures."""


class McpTimeoutError(McpTransportError):
    """Raised when an MCP server call exceeds its configured timeout."""


class McpProtocolError(McpTransportError):
    """Raised when an MCP server returns invalid JSON-RPC or a JSON-RPC error object."""

    def __init__(self, message: str, *, rpc_code: int | None = None) -> None:
        super().__init__(message)
        self.rpc_code = rpc_code


class McpTransport(ABC):
    """Uniform async JSON-RPC 2.0 client transport interface."""

    def __init__(self, config: McpServerConfig) -> None:
        self.config = config
        self._secrets = collect_secret_values(config)
        self._req_id = 0
        self._initialized = False
        self.server_info: dict[str, Any] = {}
        self.server_capabilities: dict[str, Any] = {}

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    def _redact(self, msg: Any) -> str:
        return redact_secrets_in_text(str(msg or ""), self._secrets)

    @abstractmethod
    async def connect(self) -> None:
        ...

    @abstractmethod
    async def request(self, method: str, params: dict[str, Any] | None = None, *, timeout_sec: float | None = None) -> Any:
        ...

    @abstractmethod
    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        ...

    @abstractmethod
    async def close(self) -> None:
        ...

    @property
    def is_ready(self) -> bool:
        return self._initialized

    async def ensure_initialized(self) -> None:
        if self._initialized:
            return
        await self.connect()
        init_res = await self.request(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            },
        )
        if isinstance(init_res, dict):
            self.server_info = dict(init_res.get("serverInfo") or {})
            self.server_capabilities = dict(init_res.get("capabilities") or {})
        await self.notify("notifications/initialized", {})
        self._initialized = True


class StdioMcpTransport(McpTransport):
    """Line-delimited JSON-RPC 2.0 over child subprocess stdin/stdout with guaranteed zombie cleanup."""

    def __init__(self, config: McpServerConfig) -> None:
        super().__init__(config)
        self._proc: asyncio.subprocess.Process | None = None
        self._io_lock = asyncio.Lock()

    async def connect(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            return
        env = os.environ.copy()
        env.update(self.config.env)
        kwargs: dict[str, Any] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "env": env,
            "limit": _MAX_STDIO_LINE_BYTES,
        }
        if self.config.cwd:
            kwargs["cwd"] = self.config.cwd
        if os.name == "nt" and _NO_WINDOW:
            kwargs["creationflags"] = _NO_WINDOW
        try:
            self._proc = await asyncio.create_subprocess_exec(
                self.config.command,
                *self.config.args,
                **kwargs,
            )
        except OSError as exc:
            raise McpTransportError(self._redact(f"无法启动 MCP stdio 进程：{exc}")) from exc

    async def _send_line(self, payload: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None or self._proc.returncode is not None:
            raise McpTransportError("MCP stdio 进程未运行或已退出。")
        line = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        self._proc.stdin.write(line)
        await self._proc.stdin.drain()

    async def _read_response_for(self, expected_id: int, timeout_sec: float) -> Any:
        assert self._proc is not None and self._proc.stdout is not None
        deadline = asyncio.get_running_loop().time() + timeout_sec
        while True:
            rem = deadline - asyncio.get_running_loop().time()
            if rem <= 0:
                await self.close()
                raise McpTimeoutError(f"MCP 服务 '{self.config.server_id}' 响应超时（>{timeout_sec:.1f}s），已终止子进程。")
            try:
                raw_line = await asyncio.wait_for(self._proc.stdout.readline(), timeout=rem)
            except asyncio.TimeoutError as exc:
                await self.close()
                raise McpTimeoutError(f"MCP 服务 '{self.config.server_id}' 响应超时（>{timeout_sec:.1f}s），已终止子进程。") from exc

            if not raw_line:
                stderr_hint = ""
                if self._proc.stderr is not None:
                    try:
                        err_bytes = await asyncio.wait_for(self._proc.stderr.read(2048), timeout=0.3)
                        stderr_hint = self._redact(err_bytes.decode("utf-8", errors="replace").strip())[:300]
                    except Exception:
                        pass
                await self.close()
                detail = f"（stderr: {stderr_hint}）" if stderr_hint else ""
                raise McpTransportError(f"MCP 服务 '{self.config.server_id}' 连接意外关闭{detail}。")

            text = raw_line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except ValueError:
                # Ignore stray non-JSON log lines printed to stdout by noisy servers
                continue
            if not isinstance(msg, dict):
                continue
            # Skip server notifications or mismatched IDs
            if msg.get("id") != expected_id:
                continue
            if "error" in msg and msg["error"] is not None:
                err = msg["error"]
                if isinstance(err, dict):
                    code = err.get("code")
                    em = self._redact(err.get("message") or json.dumps(err, ensure_ascii=False))
                    raise McpProtocolError(em, rpc_code=int(code) if isinstance(code, int) else None)
                raise McpProtocolError(self._redact(err))
            return msg.get("result")

    async def request(self, method: str, params: dict[str, Any] | None = None, *, timeout_sec: float | None = None) -> Any:
        eff_timeout = float(timeout_sec or self.config.timeout_sec)
        async with self._io_lock:
            if self._proc is None or self._proc.returncode is not None:
                self._initialized = False
                await self.connect()
            rid = self._next_id()
            payload: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
            if params is not None:
                payload["params"] = params
            await self._send_line(payload)
            return await self._read_response_for(rid, eff_timeout)

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        async with self._io_lock:
            if self._proc is None or self._proc.returncode is not None:
                return
            payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                payload["params"] = params
            await self._send_line(payload)

    async def close(self) -> None:
        self._initialized = False
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:
            pass
        if proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                return
            except Exception:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=1.5)
                except Exception:
                    pass
        # Explicitly close underlying asyncio pipe transport to avoid Windows Proactor ResourceWarning
        raw_transport = getattr(proc, "_transport", None)
        if raw_transport is not None:
            try:
                raw_transport.close()
            except Exception:
                pass


def _parse_sse_jsonrpc_messages(body_text: str) -> list[dict[str, Any]]:
    """Parse JSON-RPC objects emitted inside an `text/event-stream` Streamable HTTP response."""
    msgs: list[dict[str, Any]] = []
    data_lines: list[str] = []

    def _flush() -> None:
        if not data_lines:
            return
        blob = "\n".join(data_lines).strip()
        data_lines.clear()
        if not blob or blob == "[DONE]":
            return
        try:
            obj = json.loads(blob)
            if isinstance(obj, dict):
                msgs.append(obj)
        except ValueError:
            pass

    for line in body_text.splitlines():
        if line == "":
            _flush()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    _flush()
    return msgs


class HttpMcpTransport(McpTransport):
    """Streamable HTTP MCP transport (supports both `application/json` and `text/event-stream` responses)."""

    def __init__(self, config: McpServerConfig, *, http_transport: httpx.AsyncBaseTransport | None = None) -> None:
        super().__init__(config)
        self._http_transport = http_transport
        self._client: httpx.AsyncClient | None = None
        self._session_id: str | None = None

    async def connect(self) -> None:
        if self._client is not None:
            return
        self._client = httpx.AsyncClient(
            transport=self._http_transport,
            timeout=httpx.Timeout(self.config.timeout_sec),
            follow_redirects=False,
        )

    def _headers(self) -> dict[str, str]:
        hdrs = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
        }
        hdrs.update(self.config.headers)
        if self._session_id:
            hdrs["Mcp-Session-Id"] = self._session_id
        return hdrs

    def _extract_rpc_result(self, payload: Any, expected_id: int) -> Any:
        if isinstance(payload, dict):
            if "error" in payload and payload["error"] is not None:
                err = payload["error"]
                if isinstance(err, dict):
                    code = err.get("code")
                    em = self._redact(err.get("message") or json.dumps(err, ensure_ascii=False))
                    raise McpProtocolError(em, rpc_code=int(code) if isinstance(code, int) else None)
                raise McpProtocolError(self._redact(err))
            return payload.get("result")
        if isinstance(payload, list):
            for item in payload:
                if isinstance(item, dict) and item.get("id") == expected_id:
                    return self._extract_rpc_result(item, expected_id)
        raise McpProtocolError("MCP HTTP 响应未包含有效的 JSON-RPC 结果。")

    async def request(self, method: str, params: dict[str, Any] | None = None, *, timeout_sec: float | None = None) -> Any:
        await self.connect()
        assert self._client is not None
        rid = self._next_id()
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            body["params"] = params
        eff_timeout = float(timeout_sec or self.config.timeout_sec)
        try:
            resp = await self._client.post(self.config.url, json=body, headers=self._headers(), timeout=eff_timeout)
        except httpx.TimeoutException as exc:
            raise McpTimeoutError(f"MCP HTTP 服务 '{self.config.server_id}' 超时（>{eff_timeout:.1f}s）。") from exc
        except httpx.HTTPError as exc:
            raise McpTransportError(self._redact(f"MCP HTTP 请求失败：{exc}")) from exc

        sid_hdr = resp.headers.get("mcp-session-id") or resp.headers.get("Mcp-Session-Id")
        if sid_hdr:
            self._session_id = sid_hdr.strip()

        if resp.status_code >= 400:
            snippet = self._redact(resp.text[:300])
            raise McpTransportError(f"MCP HTTP 服务 '{self.config.server_id}' 返回 HTTP {resp.status_code}：{snippet}")

        ctype = (resp.headers.get("content-type") or "").lower()
        if "text/event-stream" in ctype:
            msgs = _parse_sse_jsonrpc_messages(resp.text)
            for m in reversed(msgs):
                if m.get("id") == rid:
                    return self._extract_rpc_result(m, rid)
            if msgs:
                return self._extract_rpc_result(msgs[-1], rid)
            raise McpProtocolError("MCP SSE 流未返回任何 JSON-RPC 响应事件。")

        try:
            parsed = resp.json()
        except ValueError as exc:
            raise McpProtocolError(self._redact(f"MCP HTTP 返回非 JSON 响应：{resp.text[:200]}")) from exc
        return self._extract_rpc_result(parsed, rid)

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        await self.connect()
        assert self._client is not None
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        try:
            resp = await self._client.post(self.config.url, json=body, headers=self._headers(), timeout=5.0)
            sid_hdr = resp.headers.get("mcp-session-id") or resp.headers.get("Mcp-Session-Id")
            if sid_hdr:
                self._session_id = sid_hdr.strip()
        except Exception:
            # Notifications are best-effort; servers that don't expose a separate notification endpoint shouldn't fail connect
            pass

    async def close(self) -> None:
        self._initialized = False
        self._session_id = None
        client = self._client
        self._client = None
        if client is not None:
            try:
                await client.aclose()
            except Exception:
                pass
