"""Native GameCraft Built-In MCP Gateway, Cloudflared Tunnel Manager, and Gemini Web Sync Engine.

Replaces standalone Gemini-Bridge completely by exposing GameCraft's native tools
(Roblox Studio bridge, multi-angle sector orbit, Blender, Forma, SAM spatial context,
live parameter tuning, checkpoints, and shared session memory) on an ISOLATED loopback
port (default 127.0.0.1:47891) so the main UI/admin API (47890) is NEVER exposed to
any external tunnel.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from typing import Any, Awaitable, Callable

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route

from .. import __version__
from ..config import APP_DATA_DIR, SNAPSHOTS_DIR, ConfigStore
from ..db import StudioDB
from .concept_art import discover_reference_images
from .live_tuning import patch_luau_config_param, scan_project_configs
from .studio_bridge import StudioBridge

BroadcastFn = Callable[[dict[str, Any]], Awaitable[None]]

_SECRET_FILE = APP_DATA_DIR / "mcp_gateway_secret.json"
_OAUTH_STATE_FILE = APP_DATA_DIR / "mcp_oauth_state.json"
_TUNNEL_STATE_FILE = APP_DATA_DIR / "mcp_tunnel_daemon.json"
_TUNNEL_LOG_FILE = APP_DATA_DIR / "mcp_tunnel.log"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_DETACHED_FLAGS = (
    (
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        | getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    )
    if os.name == "nt"
    else 0
)
_TUNNEL_URL_RE = re.compile(rb"https://[a-z0-9-]+\.trycloudflare\.com")
_GOOGLE_OAUTH_HOSTS = {
    "oauth-redirect.googleusercontent.com",
    "oauth-redirect-sandbox.googleusercontent.com",
    "oauth-redirect-test.googleusercontent.com",
}
_OAUTH_AUTH_METHODS = ("none", "client_secret_post", "client_secret_basic")
_OAUTH_CLIENT_LIMIT = 128
_OAUTH_TICKET_TTL = 300
_S256_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43}")
_PKCE_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")
_MUTATING_MCP_TOOLS = {
    "gamecraft_write_file",
    "gamecraft_edit_file",
    "gamecraft_run_command",
    "gamecraft_execute_luau",
    "gamecraft_playtest_verify",
    "gamecraft_studio_save",
    "gamecraft_open_cloud_upload_asset",
    "gamecraft_open_cloud_invoke",
    "gamecraft_insert_asset",
    "gamecraft_blender_run",
    "gamecraft_forma_run",
    "gamecraft_live_tune_patch",
    "gamecraft_checkpoint_create",
    "gamecraft_workbench_action",
}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
_GEMINI_DL_NAME_RE = re.compile(r"(gemini[_ -]?generated|imagen|unnamed|whisk|gamecraft|dreamcraft|^image(?: \(\d+\))?\.(?:png|jpe?g|webp)$)", re.IGNORECASE)

MCP_SERVER_INSTRUCTIONS = (
    "You are connected directly to **GameCraft** running on the user's computer. "
    "ALWAYS start a new or resumed task by calling `gamecraft_get_session_brief` to read the active game project root, "
    "recent unified-chat memory & progress summary, build checklist, latest SAM pixel-contour picks with 3D world coordinates, "
    "and discovered reference concept art. "
    "Use `gamecraft_list_files` / `gamecraft_read_file` / `gamecraft_search_files` / `gamecraft_write_file` / `gamecraft_edit_file` "
    "for local project files; use `gamecraft_studio_capture`, `gamecraft_studio_capture_multi_angle`, "
    "`gamecraft_studio_isolate_inspect`, `gamecraft_execute_luau`, and `gamecraft_playtest_verify` for Roblox Studio; "
    "use `gamecraft_blender_run`, `gamecraft_forma_run`, and `gamecraft_mesh_qa` for 3D assets; "
    "use `gamecraft_live_tune_scan` / `gamecraft_live_tune_patch` for gameplay parameter tuning; "
    "and call `gamecraft_sync_progress` after finishing a meaningful milestone so the shared timeline & memory stay synced "
    "with the user's GameCraft workspace. "
    "Note: If you need to inspect a captured screenshot visually and MCP image blocks are not rendered in your client, "
    "ask the user to click '发给 Gemini 网页' in the right-hand GameCraft Canvas."
)


# ---------------------------------------------------------------------------
# Secret Token & OAuth 2.1 Helpers
# ---------------------------------------------------------------------------

def ensure_gateway_secret(secret_path: Path | None = None, *, rotate: bool = False) -> str:
    path = secret_path or _SECRET_FILE
    if not rotate and path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            tok = str(data.get("token") or "").strip()
            if len(tok) >= 32:
                return tok
        except (OSError, ValueError):
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tok = secrets.token_urlsafe(32)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps({"token": tok, "createdAt": int(time.time())}, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return tok


def is_allowed_google_redirect(uri: str) -> bool:
    if not isinstance(uri, str) or any(ord(c) <= 32 or ord(c) == 127 for c in uri) or "#" in uri:
        return False
    try:
        u = urllib.parse.urlsplit(uri)
    except ValueError:
        return False
    return (
        u.scheme == "https"
        and u.netloc.lower() in _GOOGLE_OAUTH_HOSTS
        and u.path.startswith(("/r/", "/a/"))
        and not u.fragment
    )


def _pkce_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _is_forwarded(request: Request) -> bool:
    return any(
        name.startswith(("x-forwarded-", "cf-")) or name in {"forwarded", "x-real-ip", "via"}
        for name in request.headers
    )


def _is_direct_loopback(request: Request) -> bool:
    # cloudflared connects from loopback too. Never infer locality from a
    # forwarded address or from the socket peer alone.
    if not request.client or len(request.headers.getlist("host")) != 1:
        return False
    try:
        if not ipaddress.ip_address(request.client.host).is_loopback:
            return False
    except ValueError:
        return False
    if _is_forwarded(request):
        return False
    host = request.headers["host"].lower()
    if not re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?", host):
        return False
    return all(origin in (f"http://{host}", f"https://{host}") for origin in request.headers.getlist("origin"))


async def _oauth_form(request: Request) -> dict[str, Any] | None:
    """Accept the existing JSON and form transports without flattening repeated form fields."""
    try:
        if "application/json" in request.headers.get("content-type", "").lower():
            data = await request.json()
            return data if isinstance(data, dict) else None
        form = await request.form()
        if len(form) != len(form.multi_items()):
            return None
        return dict(form)
    except ValueError:
        return None


def _oauth_client_matches(request: Request, data: dict[str, Any], client: dict[str, Any]) -> bool:
    """Check credentials against the client bound to the grant, never a caller-selected client."""
    cid = client["client_id"]
    if data.get("client_id", cid) != cid:
        return False
    auth = request.headers.getlist("authorization")
    method = client.get("token_endpoint_auth_method")
    if auth:
        scheme, _, encoded = auth[0].partition(" ")
        if len(auth) != 1 or scheme.lower() != "basic" or "client_secret" in data:
            return False
        try:
            basic_id, secret = base64.b64decode(encoded, validate=True).decode("ascii").split(":", 1)
        except ValueError:
            return False
        if basic_id != cid or method not in (None, "client_secret_basic"):
            return False
    elif "client_secret" in data:
        if data.get("client_id") != cid or method not in (None, "client_secret_post"):
            return False
        secret = data["client_secret"]
    else:
        return method == "none"
    # Older registrations did not persist an auth method. Require the issued
    # secret for those records rather than silently treating them as public.
    expected = client.get("client_secret")
    return (
        isinstance(secret, str) and secret.isascii() and bool(secret)
        and isinstance(expected, str) and expected.isascii()
        and hmac.compare_digest(secret, expected)
    )


def find_cloudflared_bin() -> str:
    found = shutil.which("cloudflared")
    if found:
        return found
    candidates: list[Path] = []
    if os.name == "nt":
        candidates.extend(
            [
                Path(r"C:\Program Files (x86)\cloudflared\cloudflared.exe"),
                Path(r"C:\Program Files\cloudflared\cloudflared.exe"),
                Path(os.environ.get("LOCALAPPDATA", "")) / "cloudflared" / "cloudflared.exe",
                Path(os.environ.get("LOCALAPPDATA", "")) / "GeminiBridge" / "install" / "bin" / "cloudflared.exe",
            ]
        )
    else:
        candidates.extend(
            [
                Path("/opt/homebrew/bin/cloudflared"),
                Path("/usr/local/bin/cloudflared"),
                Path.home() / ".local" / "bin" / "cloudflared",
            ]
        )
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return ""


def _pick_free_port(preferred: int = 0) -> int:
    for port in ([preferred, 0] if preferred else [0]):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return int(s.getsockname()[1])
            except OSError:
                continue
    return preferred or 47891


def _probe_cloudflared_ready(metrics_port: int, timeout: float = 1.5) -> bool:
    if not metrics_port:
        return False
    conn: http.client.HTTPConnection | None = None
    try:
        conn = http.client.HTTPConnection("127.0.0.1", int(metrics_port), timeout=timeout)
        conn.request("GET", "/ready")
        resp = conn.getresponse()
        resp.read()
        return resp.status == 200
    except OSError:
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass


def _is_cloudflared_pid_alive(pid: int) -> bool:
    """Fast check (<1ms on Windows) verifying PID is alive AND belongs to cloudflared (guards PID reuse)."""
    if not pid or pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            code = wintypes.DWORD(0)
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != STILL_ACTIVE:
                return False
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(512)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return "cloudflared" in Path(buf.value).name.lower()
            return True
        finally:
            k32.CloseHandle(h)

    try:
        os.kill(int(pid), 0)
    except OSError:
        return False
    try:
        cp = subprocess.run(["ps", "-p", str(int(pid)), "-o", "comm="], capture_output=True, text=True, timeout=1.5)
        if cp.returncode == 0 and cp.stdout.strip():
            return "cloudflared" in cp.stdout.strip().lower()
    except Exception:
        pass
    return True


def _terminate_cloudflared_pid(pid: int) -> None:
    if not pid or pid <= 0 or not _is_cloudflared_pid_alive(pid):
        return
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.windll.kernel32
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.TerminateProcess.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        h = k32.OpenProcess(0x0001, False, int(pid))  # PROCESS_TERMINATE
        if h:
            try:
                k32.TerminateProcess(h, 0)
            finally:
                k32.CloseHandle(h)
        return
    import signal

    try:
        os.kill(int(pid), signal.SIGTERM)
        for _ in range(10):
            if not _is_cloudflared_pid_alive(pid):
                return
            time.sleep(0.1)
        os.kill(int(pid), signal.SIGKILL)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Cloudflared Tunnel Manager (Detached Persistent Daemon Support)
# ---------------------------------------------------------------------------

class CloudflaredManager:
    """Manages a Cloudflare Quick or Named Tunnel forwarding ONLY to the isolated MCP port.

    Runs ``cloudflared`` detached with file-backed logging so closing & reopening GameCraft
    keeps the EXACT same ``trycloudflare.com`` URL and Gemini MCP connection alive with zero re-pairing.
    """

    def __init__(self, state_path: Path | None = None, log_path: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._state_path = state_path or _TUNNEL_STATE_FILE
        self._log_path = log_path or _TUNNEL_LOG_FILE
        self._proc: subprocess.Popen[bytes] | None = None
        self._external_pid: int = 0
        self._adopted: bool = False
        self._origin: str = ""
        self._mode: str = "none"  # none | quick | named
        self._metrics_port: int = 0
        self._mcp_port: int = 0
        self._last_error: str = ""
        self._started_at: float = 0.0

    def _read_daemon_state(self) -> dict[str, Any]:
        try:
            if self._state_path.is_file():
                data = json.loads(self._state_path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            pass
        return {}

    def _write_daemon_state(self, payload: dict[str, Any]) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._state_path)
        except OSError:
            pass

    def _clear_daemon_state(self) -> None:
        try:
            self._state_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _is_alive_locked(self) -> bool:
        if self._proc is not None:
            if self._proc.poll() is None:
                return True
            self._proc = None
        if self._external_pid > 0:
            if _is_cloudflared_pid_alive(self._external_pid):
                return True
            self._external_pid = 0
        return False

    def has_live_daemon(self, expected_mcp_port: int) -> bool:
        """Return True if a detached cloudflared daemon for this port is already running on disk."""
        data = self._read_daemon_state()
        pid = int(data.get("pid") or 0)
        mport = int(data.get("metricsPort") or 0)
        port = int(data.get("mcpPort") or 0)
        orig = str(data.get("origin") or "")
        return bool(
            pid > 0
            and port == int(expected_mcp_port)
            and orig.startswith("https://")
            and _is_cloudflared_pid_alive(pid)
            and (not mport or _probe_cloudflared_ready(mport, timeout=1.0))
        )

    def adopt_existing(
        self,
        expected_mcp_port: int,
        *,
        desired_mode: str = "",
        expected_named_origin: str = "",
    ) -> bool:
        """Instantly re-attach (<20ms) to an already-running detached cloudflared daemon."""
        with self._lock:
            if self._is_alive_locked() and self._mcp_port == int(expected_mcp_port) and self._origin:
                if desired_mode and self._mode != desired_mode:
                    return False
                if desired_mode == "named" and expected_named_origin and self._origin != expected_named_origin.rstrip("/"):
                    return False
                return True

            data = self._read_daemon_state()
            pid = int(data.get("pid") or 0)
            mport = int(data.get("metricsPort") or 0)
            port = int(data.get("mcpPort") or 0)
            orig = str(data.get("origin") or "").rstrip("/")
            mode = str(data.get("mode") or "quick")
            started_at = float(data.get("startedAt") or time.time())

            if not (pid > 0 and port == int(expected_mcp_port) and orig.startswith("https://")):
                return False
            if desired_mode and mode != desired_mode:
                return False
            if desired_mode == "named" and expected_named_origin and orig != expected_named_origin.rstrip("/"):
                return False
            if not _is_cloudflared_pid_alive(pid):
                self._clear_daemon_state()
                return False
            if mport and not _probe_cloudflared_ready(mport, timeout=1.2):
                return False

            self._proc = None
            self._external_pid = pid
            self._adopted = True
            self._origin = orig
            self._mode = mode
            self._metrics_port = mport
            self._mcp_port = port
            self._started_at = started_at
            self._last_error = ""
            return True

    def status(self) -> dict[str, Any]:
        with self._lock:
            alive = self._is_alive_locked()
            if not alive and self._origin:
                self._origin = ""
                self._mode = "none"
                self._adopted = False
                self._metrics_port = 0
                self._mcp_port = 0
            ready = alive and (_probe_cloudflared_ready(self._metrics_port) if self._metrics_port else True)
            pid = (self._proc.pid if self._proc is not None else self._external_pid) if alive else 0
            return {
                "installed": bool(find_cloudflared_bin()),
                "binary": find_cloudflared_bin(),
                "running": alive,
                "ready": ready,
                "adopted": bool(self._adopted) if alive else False,
                "pid": pid,
                "mode": self._mode if alive else "none",
                "origin": self._origin if alive else "",
                "metricsPort": self._metrics_port if alive else 0,
                "startedAt": int(self._started_at) if alive else 0,
                "error": self._last_error,
            }

    def _spawn_detached(self, cmd: list[str], *, env: dict[str, str] | None = None) -> subprocess.Popen[bytes]:
        """Spawn cloudflared detached with file-backed log so exiting parent NEVER sends SIGPIPE/broken pipe."""
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        log_fh = open(self._log_path, "wb")
        try:
            kwargs: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "stdout": log_fh,
                "stderr": subprocess.STDOUT,
            }
            if env is not None:
                kwargs["env"] = env
            if sys.platform == "win32":
                kwargs["creationflags"] = _DETACHED_FLAGS
                kwargs["close_fds"] = True
            else:
                kwargs["start_new_session"] = True
                kwargs["close_fds"] = True
            return subprocess.Popen(cmd, **kwargs)
        finally:
            try:
                log_fh.close()
            except OSError:
                pass

    def _read_log_tail(self, max_bytes: int = 32768) -> bytes:
        try:
            if self._log_path.is_file():
                data = self._log_path.read_bytes()
                return data[-max_bytes:]
        except OSError:
            pass
        return b""

    def start_quick(self, mcp_port: int, *, timeout: float = 40.0) -> str:
        exe = find_cloudflared_bin()
        if not exe:
            raise RuntimeError("未找到 cloudflared，请先安装（Windows: winget install Cloudflare.cloudflared；macOS: brew install cloudflared）。")
        # Reuse existing healthy detached quick tunnel on the exact same port!
        if self.adopt_existing(mcp_port, desired_mode="quick"):
            return self._origin
        self.stop(keep_daemon=False)
        mport = _pick_free_port(0)
        cmd = [
            exe,
            "tunnel",
            "--no-autoupdate",
            "--config",
            os.devnull,
            "--protocol",
            "http2",
            "--retries",
            "15",
            "--proxy-tcp-keepalive",
            "15s",
            "--proxy-keepalive-timeout",
            "1m",
            "--metrics",
            f"127.0.0.1:{mport}",
            "--url",
            f"http://127.0.0.1:{int(mcp_port)}",
        ]
        proc = self._spawn_detached(cmd)

        url = ""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            raw = self._read_log_tail()
            m = _TUNNEL_URL_RE.search(raw)
            if m:
                url = m.group().decode("ascii")
                break
            if proc.poll() is not None:
                break
            time.sleep(0.18)

        if not url:
            err = self._read_log_tail(2000).decode("utf-8", errors="replace")
            self._terminate_proc(proc)
            if err and ("429" in err or "Too Many Requests" in err):
                self._last_error = "Cloudflare 免费临时隧道触发限流（HTTP 429），请等待 20 秒重试或配置固定 Named Tunnel。"
            elif time.monotonic() >= deadline:
                self._last_error = "等待 Cloudflare 临时隧道超时（40s），请检查网络或代理。"
            else:
                self._last_error = f"cloudflared 未返回隧道地址：{err.strip()[-260:]}"
            raise RuntimeError(self._last_error)

        started_at = time.time()
        with self._lock:
            self._proc = proc
            self._external_pid = proc.pid
            self._adopted = False
            self._origin = url.rstrip("/")
            self._mode = "quick"
            self._metrics_port = mport
            self._mcp_port = int(mcp_port)
            self._started_at = started_at
            self._last_error = ""
            self._write_daemon_state(
                {
                    "pid": proc.pid,
                    "origin": self._origin,
                    "mode": "quick",
                    "metricsPort": mport,
                    "mcpPort": int(mcp_port),
                    "startedAt": started_at,
                }
            )
        return self._origin

    def start_named(self, token: str, origin: str, *, mcp_port: int = 47891, timeout: float = 20.0) -> str:
        exe = find_cloudflared_bin()
        if not exe:
            raise RuntimeError("未找到 cloudflared，请先安装后再启用固定隧道。")
        tok = (token or "").strip()
        orig = (origin or "").strip().rstrip("/")
        if not tok:
            raise RuntimeError("固定 Named Tunnel 必须填写 Tunnel Token。")
        if not orig.startswith("https://"):
            raise RuntimeError("固定 Named Tunnel 必须填写 https:// 开头的绑定域名。")
        if self.adopt_existing(mcp_port, desired_mode="named", expected_named_origin=orig):
            return self._origin
        self.stop(keep_daemon=False)
        mport = _pick_free_port(0)
        env = os.environ.copy()
        env["TUNNEL_TOKEN"] = tok
        cmd = [
            exe,
            "tunnel",
            "--no-autoupdate",
            "--protocol",
            "http2",
            "--retries",
            "15",
            "--metrics",
            f"127.0.0.1:{mport}",
            "run",
        ]
        proc = self._spawn_detached(cmd, env=env)

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                err_txt = self._read_log_tail(1200).decode("utf-8", errors="replace").strip()
                self._last_error = f"Named Tunnel 退出：{err_txt[-240:]}"
                raise RuntimeError(self._last_error)
            if _probe_cloudflared_ready(mport, timeout=1.0):
                break
            time.sleep(0.35)

        started_at = time.time()
        with self._lock:
            self._proc = proc
            self._external_pid = proc.pid
            self._adopted = False
            self._origin = orig
            self._mode = "named"
            self._metrics_port = mport
            self._mcp_port = int(mcp_port)
            self._started_at = started_at
            self._last_error = ""
            self._write_daemon_state(
                {
                    "pid": proc.pid,
                    "origin": self._origin,
                    "mode": "named",
                    "metricsPort": mport,
                    "mcpPort": int(mcp_port),
                    "startedAt": started_at,
                }
            )
        return self._origin

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen[bytes] | None) -> None:
        if proc is None:
            return
        from .op_registry import terminate_process_tree
        terminate_process_tree(proc, timeout=4.0)

    def stop(self, *, keep_daemon: bool = False) -> None:
        with self._lock:
            proc = self._proc
            ext_pid = self._external_pid
            disk_pid = int(self._read_daemon_state().get("pid") or 0)
            self._proc = None
            self._external_pid = 0
            self._adopted = False
            self._origin = ""
            self._mode = "none"
            self._metrics_port = 0
            self._mcp_port = 0
            self._started_at = 0.0
            if not keep_daemon:
                self._clear_daemon_state()
        if keep_daemon:
            return
        self._terminate_proc(proc)
        for pid in {ext_pid, disk_pid}:
            if pid and (proc is None or pid != proc.pid):
                _terminate_cloudflared_pid(pid)


# ---------------------------------------------------------------------------
# MCP Tool Definitions
# ---------------------------------------------------------------------------

MCP_TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "gamecraft_get_session_brief",
        "description": (
            "Read the active GameCraft project root, recent unified-chat memory & work summary, "
            "build checklist, latest SAM pixel-contour picks (with 3D world coords and part paths), "
            "4-tier reference concept art, and Roblox Studio connection status. Call this FIRST when starting or continuing work."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_builds": {"type": "boolean", "description": "Include build steps checklist (default true)."},
                "include_picks": {"type": "boolean", "description": "Include latest spatial picks & 3D anchors (default true)."},
            },
        },
    },
    {
        "name": "gamecraft_list_files",
        "description": "List files and subdirectories inside the active game project directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "rel_dir": {"type": "string", "description": "Relative directory path (empty for project root)."},
                "max_depth": {"type": "integer", "description": "Max traversal depth (1-4, default 2)."},
            },
        },
    },
    {
        "name": "gamecraft_read_file",
        "description": "Read a text/code/config file inside the active project with line ranges.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path inside project root."},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "gamecraft_search_files",
        "description": "Search text or regex across source files in the active project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search keyword or regex."},
                "rel_dir": {"type": "string"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "gamecraft_write_file",
        "description": "Create or overwrite a file inside the active project directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "gamecraft_edit_file",
        "description": "Targeted search-and-replace edit on an existing file inside the active project.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_text": {"type": "string"},
                "new_text": {"type": "string"},
                "replace_all": {"type": "boolean"},
            },
            "required": ["path", "old_text", "new_text"],
        },
    },
    {
        "name": "gamecraft_run_command",
        "description": "Run a shell command inside the active project directory (bounded timeout).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "timeout_sec": {"type": "integer", "description": "Timeout in seconds (default 60, max 180)."},
            },
            "required": ["command"],
        },
    },
    {
        "name": "gamecraft_studio_status",
        "description": "Check connected Roblox Studio instances and current Edit/Play state.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "gamecraft_studio_capture",
        "description": "Capture a live Roblox Studio viewport screenshot and sync it onto the GameCraft Canvas.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "camera_preset": {"type": "string", "enum": ["current", "overview", "front", "side", "top"]},
            },
        },
    },
    {
        "name": "gamecraft_studio_capture_multi_angle",
        "description": "Capture synchronized multi-angle (4-view orbit) screenshots around a full sector or target model in Roblox Studio and sync all views onto the Canvas.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_path": {"type": "string", "description": "Optional Workspace path of target sector/model."},
                "scope": {"type": "string", "enum": ["sector", "model"]},
                "title": {"type": "string"},
            },
        },
    },
    {
        "name": "gamecraft_studio_isolate_inspect",
        "description": "Isolate a single model in Roblox Studio on a clean neutral stage and render a 4-view inspection sheet.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_path": {"type": "string"},
                "query": {"type": "string"},
            },
        },
    },
    {
        "name": "gamecraft_execute_luau",
        "description": "Execute Luau directly in the live connected Roblox Studio session (read or modify scene).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "script": {"type": "string", "description": "Luau source code to execute."},
                "datamodel_type": {"type": "string", "enum": ["Edit", "Server", "Client"]},
            },
            "required": ["script"],
        },
    },
    {
        "name": "gamecraft_playtest_verify",
        "description": "Boot live Roblox Studio Playtest (Server+Client), run probes, capture frames, check console errors, and sync results to Canvas.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "test_goal": {"type": "string"},
                "client_test_luau": {"type": "string"},
                "server_test_luau": {"type": "string"},
            },
        },
    },
    {
        "name": "gamecraft_studio_save",
        "description": "Save the open Roblox Studio place file cleanly.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "gamecraft_open_cloud_upload_asset",
        "description": (
            "Upload a local 3D model (.glb/.fbx/.rbxm), image, or audio file to Roblox Open Cloud via Studio MCP "
            "(zero API key needed) and optionally insert it directly into the live Roblox Studio scene."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Project-relative file path"},
                "display_name": {"type": "string"},
                "description": {"type": "string"},
                "asset_type": {"type": "string", "enum": ["Model", "Decal", "Audio"]},
                "insert_into_scene": {"type": "boolean"},
                "parent_path": {"type": "string"},
                "position": {"type": "array", "items": {"type": "number"}},
                "poll_timeout_sec": {"type": "number"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "gamecraft_open_cloud_invoke",
        "description": (
            "Invoke any Roblox Open Cloud REST endpoint through Studio MCP "
            "(zero API key needed; Studio manages permissions)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "endpoint": {"type": "string"},
                "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]},
                "body": {},
                "body_encoding": {"type": "string", "enum": ["json", "multipart"]},
                "files": {"type": "array", "items": {"type": "object"}},
                "confirm_high_risk": {"type": "boolean"},
            },
            "required": ["endpoint"],
        },
    },
    {
        "name": "gamecraft_search_asset",
        "description": "Search Roblox user/group/universe inventory or Creator Store assets.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "asset_type": {"type": "string"},
                "max_results": {"type": "integer"},
            },
        },
    },
    {
        "name": "gamecraft_insert_asset",
        "description": "Insert an existing Roblox asset by asset_id into the open Roblox Studio scene.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "asset_id": {"type": "integer"},
                "asset_name": {"type": "string"},
                "asset_type": {"type": "string"},
                "parent_path": {"type": "string"},
                "position": {"type": "array", "items": {"type": "number"}},
            },
            "required": ["asset_id"],
        },
    },
    {
        "name": "gamecraft_blender_run",
        "description": "Execute a headless Blender 5.2 Python script in the active project and hot-reload updated 3D models on Canvas.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "script_path": {"type": "string"},
                "inline_code": {"type": "string"},
                "timeout_sec": {"type": "integer"},
            },
        },
    },
    {
        "name": "gamecraft_forma_run",
        "description": "Run a Forma/Sculta parametric 3D CAD script (.sculta/.json) to build watertight hard-surface meshes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "script_path": {"type": "string"},
                "out_mesh": {"type": "string"},
                "render_png": {"type": "string"},
            },
            "required": ["script_path"],
        },
    },
    {
        "name": "gamecraft_mesh_qa",
        "description": "Run pre-import QA audit (triangle budget, watertightness, materials, UV/textures) on a project 3D model.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path to .glb/.obj/.fbx model."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "gamecraft_live_tune_scan",
        "description": "Scan tunable gameplay numeric/boolean/color parameters across Luau config files in the project.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "gamecraft_live_tune_patch",
        "description": "Surgically patch a single tunable gameplay parameter in a Luau config file (preserving formatting and comments).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "string"},
                "line": {"type": "integer"},
                "key": {"type": "string"},
                "value": {},
                "param_type": {"type": "string", "enum": ["number", "boolean", "color"]},
            },
            "required": ["file", "line", "key", "value"],
        },
    },
    {
        "name": "gamecraft_checkpoint_create",
        "description": "Create a one-click rollback checkpoint (code + optional Studio save) before risky edits.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "label": {"type": "string"},
                "save_studio": {"type": "boolean"},
            },
        },
    },
    {
        "name": "gamecraft_sync_progress",
        "description": (
            "Write a milestone summary from Gemini Web directly into GameCraft's shared session timeline, "
            "project memory, and optional build step status so switching back to unified chat stays 100% continuous."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "Concise summary of what was completed or decided."},
                "modified_files": {"type": "array", "items": {"type": "string"}},
                "next_step": {"type": "string"},
            },
            "required": ["summary"],
        },
    },
    {
        "name": "gamecraft_discover_capabilities",
        "description": (
            "Dynamically inspect GameCraft's registered tools, active engine capabilities, live Studio connection state, "
            "all 51 official Skill clusters, limitations, and safety guardrails."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional search query across tools, skills, and engine ops."},
                "domain": {"type": "string", "description": "Optional domain filter (modeling, map, vfx, studio, skills, etc.)."},
            },
        },
    },
    {
        "name": "gamecraft_world_state",
        "description": (
            "Read the unified world-state snapshot separating live engine facts, computed instance/mount/draft state, "
            "and protection constraints (read-only)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "Optional project ID filter."},
            },
        },
    },
    {
        "name": "gamecraft_skills_catalog",
        "description": (
            "Browse, search, or lazy-read GameCraft's 51 official development Skills (read-only)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["catalog", "search", "read"]},
                "query": {"type": "string"},
                "cluster": {"type": "string"},
                "skill_id": {"type": "string"},
                "section": {"type": "string"},
                "limit": {"type": "integer"},
            },
        },
    },
    {
        "name": "gamecraft_workbench_action",
        "description": (
            "Execute a GameCraft workbench tool (`map_editor_action`, `asset_workbench_action`, `vfx_workbench_action`, "
            "or `creation_flow_action`) through the same backend contracts used by the UI and local Agent."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tool": {
                    "type": "string",
                    "enum": [
                        "map_editor_action",
                        "asset_workbench_action",
                        "vfx_workbench_action",
                        "creation_flow_action",
                    ],
                },
                "args": {"type": "object", "description": "Arguments passed to the selected workbench tool."},
            },
            "required": ["tool", "args"],
        },
    },
]

# Explicit MCP 2025-03-26 ToolAnnotations so clients (e.g. Gemini Web) know read-only
# inspection/capture tools are safe to run without destructive-action confirmation modals.
_READONLY_MCP_TOOLS = {
    "gamecraft_get_session_brief",
    "gamecraft_list_files",
    "gamecraft_read_file",
    "gamecraft_search_files",
    "gamecraft_studio_status",
    "gamecraft_studio_capture",
    "gamecraft_studio_capture_multi_angle",
    "gamecraft_studio_isolate_inspect",
    "gamecraft_mesh_qa",
    "gamecraft_live_tune_scan",
    "gamecraft_search_asset",
    "gamecraft_discover_capabilities",
    "gamecraft_world_state",
    "gamecraft_skills_catalog",
}
_NON_DESTRUCTIVE_MCP_TOOLS = {
    "gamecraft_studio_save",
    "gamecraft_checkpoint_create",
    "gamecraft_sync_progress",
}
for _spec in MCP_TOOL_SPECS:
    _tname = str(_spec.get("name") or "")
    if _tname in _READONLY_MCP_TOOLS:
        _spec["annotations"] = {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        }
    elif _tname in _NON_DESTRUCTIVE_MCP_TOOLS:
        _spec["annotations"] = {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": _tname == "gamecraft_studio_save",
            "openWorldHint": False,
        }
    else:
        _spec["annotations"] = {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": False,
        }


# ---------------------------------------------------------------------------
# Handoff & Auto-Ingest Helpers (Right Canvas <-> Left Gemini Web)
# ---------------------------------------------------------------------------

def build_session_handoff_brief(
    db: StudioDB,
    config_store: ConfigStore,
    *,
    session_id: str = "",
    project_id: str = "",
    pick_ids: list[str] | None = None,
    extra_note: str = "",
) -> dict[str, Any]:
    """Build a crisp, token-efficient handoff brief + primary image path to send from GameCraft to Gemini Web."""
    from ..agent.feature_builder import load_builds

    sess = db.get_session(session_id) if session_id else None
    pid = project_id or (sess.get("project_id") if sess else "") or ""
    proj = config_store.get_project(pid or None)
    pid = proj["id"]
    root = Path(proj["root"])
    if sess is None:
        slist = db.list_sessions(pid, limit=1)
        sess = slist[0] if slist else None
    sid = str((sess or {}).get("id") or "")

    mem = (db.get_session_memory(sid) if sid else None) or {"summary_md": "", "facts": {}}
    facts = mem.get("facts") if isinstance(mem.get("facts"), dict) else {}
    summary_md = str(mem.get("summary_md") or "").strip()
    recent_msgs = db.list_messages(sid, limit=6) if sid else []
    recent_lines: list[str] = []
    for m in recent_msgs[-4:]:
        role = "用户" if m.get("role") == "user" else "助手"
        txt = re.sub(r"\s+", " ", str(m.get("content") or "")).strip()[:160]
        if txt:
            recent_lines.append(f"- {role}: {txt}")

    builds = load_builds(root)
    b_steps = builds.get("steps") or []
    pending_steps = [str(s.get("title") or "") for s in b_steps if s.get("status") not in ("done", "completed")][:5]
    done_count = sum(1 for s in b_steps if s.get("status") in ("done", "completed"))

    picks: list[dict[str, Any]] = []
    for pk_id in (pick_ids or [])[:4]:
        rec = db.get_pick(pk_id)
        if rec:
            picks.append(rec)

    primary_image = ""
    pick_lines: list[str] = []
    for pk in picks:
        anc = pk.get("anchor") if isinstance(pk.get("anchor"), dict) else {}
        prim = anc.get("primary") if isinstance(anc.get("primary"), dict) else {}
        owner = prim.get("ownerModel") if isinstance(prim.get("ownerModel"), dict) else {}
        hit = prim.get("hitInstance") if isinstance(prim.get("hitInstance"), dict) else {}
        sil = anc.get("silhouette") if isinstance(anc.get("silhouette"), dict) else {}
        name = owner.get("fullName") or hit.get("fullName") or sil.get("label") or f"UV({pk.get('u', 0):.2f},{pk.get('v', 0):.2f})"
        wpos = prim.get("worldPosition")
        pos_s = f" @ {wpos}" if wpos else ""
        pick_lines.append(f"- 选中目标：{name}{pos_s}")
        if not primary_image:
            for cand in (pk.get("annotated_path"), pk.get("crop_path")):
                if cand and Path(str(cand)).is_file():
                    primary_image = str(Path(str(cand)).resolve())
                    break

    if not primary_image:
        snaps = db.list_snapshots(pid, limit=4)
        for sn in snaps:
            ip = str(sn.get("image_path") or "")
            if ip and Path(ip).is_file():
                primary_image = str(Path(ip).resolve())
                break

    disc = discover_reference_images(
        db=db,
        project_id=pid,
        project_root=root,
        user_text=extra_note or "当前项目参考图",
        domain="map_level",
    )

    parts: list[str] = [
        f"【GameCraft 同步上下文】项目：`{proj['name']}`（路径：`{root}`，会话：`{(sess or {}).get('title') or '默认'}`）",
    ]
    if pick_lines:
        parts.append("【当前画布精准选区】\n" + "\n".join(pick_lines))
    if summary_md:
        parts.append(f"【阶段摘要】\n{summary_md[:600]}")
    if recent_lines:
        parts.append("【最近对话要点】\n" + "\n".join(recent_lines))
    touched = facts.get("touchedFiles") if isinstance(facts.get("touchedFiles"), list) else []
    if touched:
        parts.append("【近期改动文件】" + "、".join(f"`{f}`" for f in touched[-8:]))
    if b_steps:
        parts.append(f"【构建进度】已完成 {done_count}/{len(b_steps)}" + (f"；待办：{' / '.join(pending_steps)}" if pending_steps else ""))
    if disc.get("primaryRel"):
        parts.append(f"【当前参考效果图】`{disc['primaryRel']}`")
    if extra_note.strip():
        parts.append(f"【本轮补充指令】{extra_note.strip()}")
    parts.append("（如需读取最新场景/文件或直接修改，请直接调用 GameCraft 内置 MCP 工具，首步可调 `gamecraft_get_session_brief`。）")

    return {
        "ok": True,
        "projectId": pid,
        "projectName": proj["name"],
        "projectRoot": str(root),
        "sessionId": sid,
        "sessionTitle": str((sess or {}).get("title") or ""),
        "geminiWebUrl": str((sess or {}).get("gemini_web_url") or ""),
        "handoffText": "\n\n".join(parts),
        "primaryImagePath": primary_image,
        "referenceRel": str(disc.get("primaryRel") or ""),
        "picksCount": len(picks),
        "buildsDone": done_count,
        "buildsTotal": len(b_steps),
    }


def _win32_set_clipboard_text(text: str) -> bool:
    """Write UTF-16LE CF_UNICODETEXT directly to the Windows clipboard (zero GBK/PowerShell mojibake)."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    u32.OpenClipboard.argtypes = [wintypes.HWND]
    u32.OpenClipboard.restype = wintypes.BOOL
    u32.EmptyClipboard.argtypes = []
    u32.EmptyClipboard.restype = wintypes.BOOL
    u32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    u32.SetClipboardData.restype = wintypes.HANDLE
    u32.CloseClipboard.argtypes = []
    u32.CloseClipboard.restype = wintypes.BOOL
    k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    k32.GlobalAlloc.restype = wintypes.HGLOBAL
    k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalUnlock.restype = wintypes.BOOL
    k32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    k32.GlobalFree.restype = wintypes.HGLOBAL

    normalized = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    raw = normalized.encode("utf-16-le") + b"\x00\x00"
    hmem = k32.GlobalAlloc(0x0002, len(raw))  # GMEM_MOVEABLE
    if not hmem:
        return False
    ptr = k32.GlobalLock(hmem)
    if not ptr:
        k32.GlobalFree(hmem)
        return False
    ctypes.memmove(ptr, raw, len(raw))
    k32.GlobalUnlock(hmem)

    opened = False
    for _ in range(12):
        if u32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.02)
    if not opened:
        k32.GlobalFree(hmem)
        return False
    try:
        u32.EmptyClipboard()
        if not u32.SetClipboardData(13, hmem):  # CF_UNICODETEXT = 13
            k32.GlobalFree(hmem)
            return False
        # OS owns hmem once SetClipboardData succeeds
        return True
    finally:
        u32.CloseClipboard()


def _win32_set_clipboard_image(img_path: Path) -> bool:
    """Fast (~15ms) native Win32 CF_DIB clipboard copy via Pillow + ctypes (no PowerShell delay)."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes
    import io

    try:
        from PIL import Image

        with Image.open(img_path) as im:
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                bg = Image.new("RGB", im.size, (255, 255, 255))
                rgba = im.convert("RGBA")
                bg.paste(rgba, mask=rgba.split()[-1])
                rgb = bg
            else:
                rgb = im.convert("RGB")
            buf = io.BytesIO()
            rgb.save(buf, "BMP")
            bmp_data = buf.getvalue()
        if len(bmp_data) <= 14:
            return False
        dib = bmp_data[14:]  # Strip 14-byte BITMAPFILEHEADER -> pure CF_DIB
    except Exception:
        return False

    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    u32.OpenClipboard.argtypes = [wintypes.HWND]
    u32.OpenClipboard.restype = wintypes.BOOL
    u32.EmptyClipboard.argtypes = []
    u32.EmptyClipboard.restype = wintypes.BOOL
    u32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    u32.SetClipboardData.restype = wintypes.HANDLE
    u32.CloseClipboard.argtypes = []
    u32.CloseClipboard.restype = wintypes.BOOL
    k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    k32.GlobalAlloc.restype = wintypes.HGLOBAL
    k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalUnlock.restype = wintypes.BOOL
    k32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    k32.GlobalFree.restype = wintypes.HGLOBAL

    hmem = k32.GlobalAlloc(0x0002, len(dib))  # GMEM_MOVEABLE
    if not hmem:
        return False
    ptr = k32.GlobalLock(hmem)
    if not ptr:
        k32.GlobalFree(hmem)
        return False
    ctypes.memmove(ptr, dib, len(dib))
    k32.GlobalUnlock(hmem)

    opened = False
    for _ in range(12):
        if u32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.02)
    if not opened:
        k32.GlobalFree(hmem)
        return False
    try:
        u32.EmptyClipboard()
        if not u32.SetClipboardData(8, hmem):  # CF_DIB = 8
            k32.GlobalFree(hmem)
            return False
        return True
    finally:
        u32.CloseClipboard()


def copy_handoff_to_os_clipboard(image_path: str = "", text: str = "", *, copy_mode: str = "auto") -> dict[str, Any]:
    """Native OS clipboard helper for Chrome single-window Gemini embed (supports image, text, or auto)."""
    copied_image = False
    copied_text = False
    mode = (copy_mode or "auto").strip().lower()
    img_p = Path(image_path) if image_path else None
    if mode != "text" and img_p and img_p.is_file():
        if sys.platform == "win32":
            copied_image = _win32_set_clipboard_image(img_p)
            if not copied_image:
                try:
                    ps = (
                        "Add-Type -AssemblyName System.Windows.Forms; "
                        "Add-Type -AssemblyName System.Drawing; "
                        f"$img = [System.Drawing.Image]::FromFile('{str(img_p).replace(chr(39), chr(39)*2)}'); "
                        "[System.Windows.Forms.Clipboard]::SetImage($img); "
                        "$img.Dispose()"
                    )
                    cp = subprocess.run(
                        ["powershell", "-NoProfile", "-STA", "-Command", ps],
                        capture_output=True,
                        timeout=6,
                        creationflags=_NO_WINDOW,
                    )
                    copied_image = cp.returncode == 0
                except Exception:
                    copied_image = False
        elif sys.platform == "darwin":
            try:
                import io as _io
                import AppKit  # type: ignore
                import Foundation  # type: ignore

                raw_png = img_p.read_bytes()
                if img_p.suffix.lower() != ".png":
                    from PIL import Image as _PilImage

                    buf = _io.BytesIO()
                    _PilImage.open(img_p).convert("RGBA").save(buf, format="PNG")
                    raw_png = buf.getvalue()
                pb = AppKit.NSPasteboard.generalPasteboard()
                pb.clearContents()
                ns_data = Foundation.NSData.dataWithBytes_length_(raw_png, len(raw_png))
                copied_image = bool(pb.setData_forType_(ns_data, AppKit.NSPasteboardTypePNG))
            except Exception:
                try:
                    script = 'on run argv\nset the clipboard to (read (POSIX file (item 1 of argv)) as «class PNGf»)\nend run'
                    cp = subprocess.run(["osascript", "-e", script, "--", str(img_p)], capture_output=True, timeout=6)
                    copied_image = cp.returncode == 0
                except Exception:
                    copied_image = False
    if text and (mode == "text" or not copied_image):
        try:
            if sys.platform == "win32":
                copied_text = _win32_set_clipboard_text(text)
            elif sys.platform == "darwin":
                utf8_env = {**os.environ, "LANG": "en_US.UTF-8", "LC_CTYPE": "UTF-8"}
                cp = subprocess.run(["pbcopy"], input=text.encode("utf-8"), capture_output=True, timeout=5, env=utf8_env)
                copied_text = cp.returncode == 0
        except Exception:
            copied_text = False
    return {"copiedImage": copied_image, "copiedText": copied_text}


async def ingest_gemini_web_image(
    db: StudioDB,
    config_store: ConfigStore,
    *,
    project_id: str = "",
    session_id: str = "",
    src_path: str = "",
    data_b64: str = "",
    filename: str = "",
    note: str = "",
    broadcast: BroadcastFn | None = None,
) -> dict[str, Any]:
    """Save an image generated/saved in Gemini Web into project concept refs, Canvas snapshot, and shared session timeline."""
    proj = config_store.get_project(project_id or None)
    pid = proj["id"]
    root = Path(proj["root"])
    refs_dir = root / "docs" / "design" / "gemini_web_refs"
    refs_dir.mkdir(parents=True, exist_ok=True)
    snap_dir = SNAPSHOTS_DIR / pid
    snap_dir.mkdir(parents=True, exist_ok=True)

    raw_bytes: bytes = b""
    ext = ".png"
    clean_stem = ""

    if src_path:
        sp = Path(src_path).expanduser().resolve()
        if not sp.is_file():
            raise FileNotFoundError(f"Image file not found: {sp}")
        if sp.suffix.lower() not in _IMAGE_EXTS:
            raise ValueError(f"Unsupported image extension: {sp.suffix}")
        raw_bytes = sp.read_bytes()
        ext = sp.suffix.lower()
        clean_stem = sp.stem
    elif data_b64:
        b64_clean = data_b64.split(",", 1)[-1].strip()
        raw_bytes = base64.b64decode(b64_clean)
        if filename:
            fp = Path(filename)
            if fp.suffix.lower() in _IMAGE_EXTS:
                ext = fp.suffix.lower()
            clean_stem = fp.stem
    else:
        raise ValueError("Provide either src_path or data_b64")

    if not raw_bytes or len(raw_bytes) > 30 * 1024 * 1024:
        raise ValueError("Invalid or oversized image payload (>30MB)")

    safe_stem = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_", clean_stem).strip("_")[:48] or "gemini_concept"
    ts_tag = time.strftime("%Y%m%d_%H%M%S")
    out_name = f"{safe_stem}_{ts_tag}{ext}"
    ref_file = refs_dir / out_name
    ref_file.write_bytes(raw_bytes)
    rel_path = f"docs/design/gemini_web_refs/{out_name}"

    snap_id = f"snapgw_{uuid.uuid4().hex[:10]}"
    snap_file = snap_dir / f"{snap_id}{ext}"
    snap_file.write_bytes(raw_bytes)

    if not session_id:
        slist = db.list_sessions(pid, limit=1)
        session_id = str(slist[0]["id"]) if slist else ""

    title = f"Gemini 网页效果图 · {safe_stem}"
    snap = db.create_snapshot(
        snapshot_id=snap_id,
        project_id=pid,
        session_id=session_id,
        source="concept_art",
        title=title,
        image_path=str(snap_file),
        meta={
            "sourcePath": rel_path,
            "origin": "gemini_web",
            "conceptArt": {
                "subject": safe_stem,
                "angle": "primary",
                "origin": "gemini_web",
            },
            "note": note,
        },
        regions=[],
    )

    msg = None
    if session_id:
        msg = db.add_message(
            session_id,
            "assistant",
            f"已自动收入 Gemini 网页生成的效果图：`{rel_path}`（已加入无限画布与 4 级参考图雷达，可直接点选或切回统一对话继续制作）。",
            tool_events=[
                {
                    "tool": "gemini_web_ingest_image",
                    "ok": True,
                    "detail": rel_path,
                    "summary": f"已收入画布 · {out_name}",
                }
            ],
            snapshot_id=snap_id,
            meta={"source": "gemini_web_sync", "refPath": rel_path},
        )
        db.add_journal_entry(
            session_id=session_id,
            project_id=pid,
            speed="fast",
            stage_title="Gemini 网页收入效果图",
            status="done",
            summary=f"收入效果图 {rel_path}",
        )

    if broadcast is not None:
        await broadcast({"type": "snapshot_created", "projectId": pid, "sessionId": session_id, "snapshot": snap})
        if msg is not None:
            await broadcast({"type": "session_synced", "projectId": pid, "sessionId": session_id, "message": msg})

    return {"ok": True, "snapshot": snap, "relPath": rel_path, "message": msg}


# ---------------------------------------------------------------------------
# Main Built-In MCP Gateway Service
# ---------------------------------------------------------------------------

class GameCraftMcpGateway:
    """Isolated loopback Streamable HTTP MCP server + Cloudflared tunnel + live shared-session sync."""

    def __init__(
        self,
        *,
        db: StudioDB,
        config_store: ConfigStore,
        studio_bridge: StudioBridge,
        checkpoint_mgr: Any = None,
        broadcast: BroadcastFn | None = None,
        oauth_state_path: Path | None = None,
        tunnel_state_path: Path | None = None,
        tunnel_log_path: Path | None = None,
    ) -> None:
        self.db = db
        self.config_store = config_store
        self.studio_bridge = studio_bridge
        self.checkpoint_mgr = checkpoint_mgr
        self._broadcast = broadcast

        self.tunnel = CloudflaredManager(state_path=tunnel_state_path, log_path=tunnel_log_path)
        self._secret: str = ensure_gateway_secret()
        self._oauth_state_path: Path = oauth_state_path or _OAUTH_STATE_FILE
        self._server: Any = None
        self._server_task: asyncio.Task[Any] | None = None
        self._port: int = 47891
        self._running: bool = False
        self._started_at: float = 0.0
        self._last_error: str = ""
        self._active_session_id: str = ""

        # OAuth 2.1 disk-persisted registry so paired Gemini Web tokens survive app restarts!
        self._oauth_clients: dict[str, dict[str, Any]] = {}
        self._oauth_codes: dict[str, dict[str, Any]] = {}
        self._oauth_tokens: dict[str, dict[str, Any]] = {}
        self._load_oauth_state()

        # Pending approvals (both write-tool confirmations and OAuth pairing tickets)
        self._approvals: dict[str, dict[str, Any]] = {}
        self._approval_futures: dict[str, asyncio.Future[bool]] = {}

        # Recent MCP activity log, HTTP handshake trace & debounced timeline reflow buffer
        self._recent_calls: list[dict[str, Any]] = []
        self._recent_http: list[dict[str, Any]] = []
        self._reflow_buf: list[dict[str, Any]] = []
        self._reflow_task: asyncio.Task[Any] | None = None
        self._downloads_task: asyncio.Task[Any] | None = None
        self._seen_downloads: set[tuple[str, int]] = set()
        self._voice_adapter: Any = None

    def _load_oauth_state(self) -> None:
        try:
            if not self._oauth_state_path.is_file():
                return
            data = json.loads(self._oauth_state_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            now = time.time()
            clients = data.get("clients")
            if isinstance(clients, dict):
                # Older builds could persist 129 records. Capacity is enforced
                # on registration, never by discarding existing pairings here.
                self._oauth_clients = {
                    k: v for k, v in clients.items()
                    if isinstance(v, dict) and v.get("client_id") == k and isinstance(v.get("redirect_uris"), list)
                }
            tokens = data.get("tokens")
            if isinstance(tokens, dict):
                self._oauth_tokens = {
                    str(k): v
                    for k, v in tokens.items()
                    if isinstance(v, dict) and isinstance(v.get("client_id"), str)
                    and v["client_id"] in self._oauth_clients and isinstance(v.get("exp"), (int, float))
                    and now < v["exp"] < float("inf")
                }
        except (OSError, ValueError):
            pass

    def _save_oauth_state(self) -> None:
        try:
            now = time.time()
            live_tokens = {
                k: v for k, v in self._oauth_tokens.items() if isinstance(v, dict) and float(v.get("exp") or 0) > now
            }
            self._oauth_tokens = live_tokens
            self._oauth_state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._oauth_state_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"clients": self._oauth_clients, "tokens": live_tokens}, ensure_ascii=False),
                encoding="utf-8",
            )
            tmp.replace(self._oauth_state_path)
            if os.name != "nt":
                try:
                    os.chmod(self._oauth_state_path, 0o600)
                except OSError:
                    pass
        except OSError:
            pass

    def set_broadcast(self, fn: BroadcastFn) -> None:
        self._broadcast = fn

    def set_voice_adapter(self, adapter: Any) -> None:
        self._voice_adapter = adapter

    def set_active_session(self, session_id: str) -> None:
        if session_id:
            self._active_session_id = session_id

    def _cfg(self) -> dict[str, Any]:
        raw = self.config_store.load().get("mcpGateway")
        return raw if isinstance(raw, dict) else {}

    def _expire_oauth_requests(self, *, enabled: bool = True) -> None:
        # Pending consent and unused codes must not cross a mode change.
        # Existing paired clients and their persisted tokens remain intact.
        now = time.time()
        for ticket, item in list(self._approvals.items()):
            if item["kind"] == "oauth_pair" and (not enabled or item["createdAt"] + _OAUTH_TICKET_TTL <= now):
                self._approvals.pop(ticket, None)
        for code, grant in list(self._oauth_codes.items()):
            if not enabled or grant["exp"] <= now:
                self._oauth_codes.pop(code, None)

    def _effective_origin(self) -> str:
        t_st = self.tunnel.status()
        if t_st.get("running") and t_st.get("origin"):
            return str(t_st["origin"]).rstrip("/")
        return f"http://127.0.0.1:{self._port}"

    def _mcp_endpoint_url(self, origin: str = "") -> str:
        base = (origin or self._effective_origin()).rstrip("/")
        auth_mode = self._cfg().get("authMode", "secret_url")
        if auth_mode == "oauth":
            return f"{base}/mcp"
        return f"{base}/mcp/{self._secret}" if auth_mode == "secret_url" else ""

    def _mask_endpoint_url(self, url: str) -> str:
        raw = str(url or "")
        if not raw:
            return ""
        if self._secret and self._secret in raw:
            return raw.replace(self._secret, "<redacted>")
        return raw

    def status(self, *, include_secrets: bool = False) -> dict[str, Any]:
        cfg = self._cfg()
        t_st = self.tunnel.status()
        auth_mode = str(cfg.get("authMode", "secret_url"))
        self._expire_oauth_requests(enabled=auth_mode == "oauth")
        origin = self._effective_origin()
        pending = [
            {
                "id": k,
                "kind": v["kind"],
                "title": v["title"],
                "detail": v["detail"],
                "createdAt": v["createdAt"],
            }
            for k, v in self._approvals.items()
            if not v.get("resolved")
        ]
        local_url = self._mcp_endpoint_url(f"http://127.0.0.1:{self._port}")
        voice_url = f"http://127.0.0.1:{self._port}/mcp-voice/{self._secret}" if auth_mode == "secret_url" else ""
        public_url = self._mcp_endpoint_url(t_st["origin"]) if t_st.get("running") and t_st.get("origin") else ""
        active_url = self._mcp_endpoint_url(origin)
        if not include_secrets:
            local_url = self._mask_endpoint_url(local_url)
            voice_url = self._mask_endpoint_url(voice_url)
            public_url = self._mask_endpoint_url(public_url)
            active_url = self._mask_endpoint_url(active_url)
        return {
            "running": self._running,
            "port": self._port,
            "autoStart": bool(cfg.get("autoStart", False)),
            "keepTunnelAlive": bool(cfg.get("keepTunnelAlive", True)),
            "authMode": auth_mode,
            "permissionMode": str(cfg.get("permissionMode") or "confirm_write"),
            "tunnelMode": str(cfg.get("tunnelMode") or "quick"),
            "namedTunnelOrigin": str(cfg.get("namedTunnelOrigin") or ""),
            "hasNamedTunnelToken": bool(str(cfg.get("namedTunnelToken") or "").strip()),
            "hasSecretUrl": auth_mode == "secret_url" and bool(self._secret),
            "autoWatchDownloads": bool(cfg.get("autoWatchDownloads", True)),
            "localEndpointUrl": local_url,
            "voiceLocalEndpointUrl": voice_url,
            "publicEndpointUrl": public_url,
            "activeEndpointUrl": active_url,
            "tunnel": t_st,
            "pendingApprovals": pending,
            "recentCalls": self._recent_calls[-12:],
            "recentHttp": self._recent_http[-20:],
            "oauthClientsCount": len(self._oauth_clients),
            "oauthTokensCount": len(self._oauth_tokens),
            "startedAt": int(self._started_at) if self._running else 0,
            "error": self._last_error or t_st.get("error") or "",
        }

    def rotate_secret(self) -> dict[str, Any]:
        self._secret = ensure_gateway_secret(rotate=True)
        return self.status()

    async def start(self, *, with_tunnel: bool = True, tunnel_mode: str | None = None) -> dict[str, Any]:
        cfg = self._cfg()
        desired_port = int(cfg.get("port") or 47891)
        if not self._running:
            self._port = _pick_free_port(desired_port)
            asgi = self._build_asgi_app()
            import uvicorn
            u_cfg = uvicorn.Config(
                asgi,
                host="127.0.0.1",
                port=self._port,
                proxy_headers=False,
                log_level="warning",
                access_log=False,
                timeout_graceful_shutdown=2,
            )
            self._server = uvicorn.Server(u_cfg)
            self._server.install_signal_handlers = lambda: None  # type: ignore[assignment]
            self._server_task = asyncio.create_task(self._server.serve(), name="GAS-McpGatewayServer")
            # Wait up to 4s for loopback socket to bind
            for _ in range(40):
                if getattr(self._server, "started", False):
                    break
                if self._server_task.done():
                    exc = self._server_task.exception()
                    self._last_error = f"MCP 网关启动失败：{exc}"
                    raise RuntimeError(self._last_error)
                await asyncio.sleep(0.1)
            self._running = True
            self._started_at = time.time()
            self._last_error = ""

        t_mode = (tunnel_mode or str(cfg.get("tunnelMode") or "quick")).strip().lower()
        if with_tunnel and t_mode != "none":
            if t_mode == "named" and str(cfg.get("namedTunnelToken") or "").strip():
                await asyncio.to_thread(
                    self.tunnel.start_named,
                    str(cfg.get("namedTunnelToken") or ""),
                    str(cfg.get("namedTunnelOrigin") or ""),
                    mcp_port=self._port,
                )
            else:
                await asyncio.to_thread(self.tunnel.start_quick, self._port)

        # macOS may block directory access on a privacy prompt. Only request
        # Downloads when the Gemini Web panel is opened, never during Agent boot.
        if sys.platform != "darwin":
            self.ensure_downloads_watcher()

        st = self.status()
        await self._emit({"type": "mcp_gateway_status", "gateway": st})
        return st

    async def stop(self, *, keep_tunnel: bool = False) -> dict[str, Any]:
        await self._flush_reflow_now()
        if self._downloads_task and not self._downloads_task.done():
            self._downloads_task.cancel()
            try:
                await self._downloads_task
            except (asyncio.CancelledError, Exception):
                pass
            self._downloads_task = None

        await asyncio.to_thread(self.tunnel.stop, keep_daemon=keep_tunnel)

        # Resolve any waiting approvals as denied
        for req_id, fut in list(self._approval_futures.items()):
            if not fut.done():
                fut.set_result(False)
        self._approval_futures.clear()
        self._approvals.clear()
        self._oauth_codes.clear()

        if self._server is not None:
            self._server.should_exit = True
            if self._server_task is not None:
                try:
                    await asyncio.wait_for(self._server_task, timeout=3.0)
                except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                    self._server.force_exit = True
                    self._server_task.cancel()
            self._server = None
            self._server_task = None

        self._running = False
        self._started_at = 0.0
        st = self.status()
        await self._emit({"type": "mcp_gateway_status", "gateway": st})
        return st

    async def resolve_approval(self, req_id: str, approved: bool) -> dict[str, Any]:
        self._expire_oauth_requests(enabled=self._cfg().get("authMode") == "oauth")
        rec = self._approvals.get(req_id)
        if not rec or rec.get("resolved"):
            raise KeyError(f"Approval request not found: {req_id}")
        approved = approved is True
        rec["resolved"] = True
        rec["approved"] = approved
        fut = self._approval_futures.pop(req_id, None)
        if fut is not None and not fut.done():
            fut.set_result(approved)
        st = self.status()
        await self._emit({"type": "mcp_gateway_status", "gateway": st})
        return {"ok": True, "id": req_id, "approved": approved, "gateway": st}

    async def _request_approval(self, kind: str, title: str, detail: str, timeout: float = 120.0) -> bool:
        req_id = f"apr_{uuid.uuid4().hex[:10]}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        item = {
            "id": req_id,
            "kind": kind,
            "title": title,
            "detail": detail[:280],
            "createdAt": int(time.time()),
            "resolved": False,
            "approved": False,
        }
        self._approvals[req_id] = item
        self._approval_futures[req_id] = fut
        try:
            await self._emit({"type": "mcp_approval_request", "approval": item, "gateway": self.status()})
            return bool(await asyncio.wait_for(fut, timeout=timeout))
        except asyncio.TimeoutError:
            item["resolved"] = True
            item["approved"] = False
            await self._emit({"type": "mcp_gateway_status", "gateway": self.status()})
            return False
        finally:
            self._approval_futures.pop(req_id, None)
            self._approvals.pop(req_id, None)

    async def _emit(self, payload: dict[str, Any]) -> None:
        if self._broadcast is not None:
            try:
                await self._broadcast(payload)
            except Exception:
                pass

    # -----------------------------------------------------------------------
    # Downloads Watcher (Fallback for browser / pywebview mode)
    # -----------------------------------------------------------------------

    def ensure_downloads_watcher(self) -> None:
        if not self._cfg().get("autoWatchDownloads", True):
            return
        if self._downloads_task is None or self._downloads_task.done():
            try:
                self._downloads_task = asyncio.create_task(self._watch_downloads_loop(), name="GAS-GeminiDlWatch")
            except RuntimeError:
                pass

    @staticmethod
    def _download_candidates() -> list[tuple[Path, tuple[str, int], int]]:
        root = Path.home() / "Downloads"
        candidates = []
        for fp in root.iterdir():
            if fp.suffix.lower() not in _IMAGE_EXTS or not _GEMINI_DL_NAME_RE.search(fp.name):
                continue
            try:
                if fp.is_file() and not fp.is_symlink():
                    stat = fp.stat()
                    candidates.append((fp, (str(fp.resolve()), int(stat.st_mtime)), stat.st_size))
            except OSError:
                continue
        return candidates

    async def _watch_downloads_loop(self) -> None:
        # Seed first. Refusing access must not turn existing images into new imports.
        try:
            initial = await asyncio.to_thread(self._download_candidates)
        except OSError:
            return
        self._seen_downloads.update(key for _, key, _ in initial)
        while True:
            await asyncio.sleep(2.5)
            try:
                if not self._cfg().get("autoWatchDownloads", True):
                    return
                for fp, key, size in await asyncio.to_thread(self._download_candidates):
                    if key in self._seen_downloads or size < 2048:
                        continue
                    # Wait briefly to ensure Chromium finished writing the file
                    await asyncio.sleep(0.45)
                    self._seen_downloads.add(key)
                    await ingest_gemini_web_image(
                        self.db,
                        self.config_store,
                        session_id=self._active_session_id,
                        src_path=str(fp),
                        note="自动监测到 Gemini 网页下载图片",
                        broadcast=self._broadcast,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                continue

    # -----------------------------------------------------------------------
    # Debounced Timeline Reflow (Gemini Web MCP -> Shared Unified Timeline)
    # -----------------------------------------------------------------------

    def _schedule_reflow(self, entry: dict[str, Any]) -> None:
        self._reflow_buf.append(entry)
        if self._reflow_task and not self._reflow_task.done():
            self._reflow_task.cancel()
        try:
            self._reflow_task = asyncio.create_task(self._delayed_reflow(), name="GAS-McpTimelineReflow")
        except RuntimeError:
            pass

    async def _delayed_reflow(self) -> None:
        try:
            await asyncio.sleep(3.5)
            await self._flush_reflow_now()
        except asyncio.CancelledError:
            pass

    async def _flush_reflow_now(self) -> None:
        if not self._reflow_buf:
            return
        batch = list(self._reflow_buf)
        self._reflow_buf.clear()

        proj = self.config_store.get_project(None)
        pid = proj["id"]
        sid = self._active_session_id
        if not sid or not self.db.get_session(sid):
            slist = self.db.list_sessions(pid, limit=1)
            if slist:
                sid = str(slist[0]["id"])
            else:
                sid = str(self.db.create_session(pid, title="Gemini 网页同步对话", provider="cli_agy")["id"])
            self._active_session_id = sid

        lines: list[str] = ["**【Gemini 网页 · 已同步执行】**"]
        tool_events: list[dict[str, Any]] = []
        last_snap_id = ""
        touched_files: list[str] = []
        for item in batch:
            tname = str(item.get("tool") or "")
            summ = str(item.get("summary") or "")
            ok = bool(item.get("ok", True))
            if item.get("snapshotId"):
                last_snap_id = str(item["snapshotId"])
            for f in item.get("touchedFiles") or []:
                if f not in touched_files:
                    touched_files.append(f)
            icon = "✓" if ok else "✕"
            lines.append(f"- {icon} `{tname}`：{summ[:180]}")
            tool_events.append(
                {
                    "tool": tname,
                    "ok": ok,
                    "detail": str(item.get("detail") or "")[:90],
                    "duration_sec": item.get("durationSec"),
                    "summary": summ[:180],
                }
            )

        msg = self.db.add_message(
            sid,
            "assistant",
            "\n".join(lines),
            tool_events=tool_events,
            snapshot_id=last_snap_id,
            meta={"source": "gemini_web_mcp", "toolCount": len(batch)},
        )
        # Keep shared session_memory & journal up to date so switching back to unified chat remembers everything!
        mem = self.db.get_session_memory(sid) or {}
        facts = dict(mem.get("facts") or {})
        prev_files = list(facts.get("touchedFiles") or [])
        for f in touched_files:
            if f not in prev_files:
                prev_files.append(f)
        facts["touchedFiles"] = prev_files[-24:]
        facts["lastGeminiWebSyncAt"] = int(time.time())
        prev_sum = str(mem.get("summary_md") or "").strip()
        add_note = f"- [Gemini Web] " + "；".join(str(x.get("summary") or x.get("tool"))[:80] for x in batch[:4])
        new_sum = (prev_sum + "\n" + add_note).strip()[-2400:]
        self.db.upsert_session_memory(
            session_id=sid,
            project_id=pid,
            summary_md=new_sum,
            facts=facts,
            compacted_count=int(mem.get("compacted_count") or 0),
        )
        self.db.add_journal_entry(
            session_id=sid,
            project_id=pid,
            speed="fast",
            stage_title=f"Gemini 网页 MCP ×{len(batch)}",
            status="done" if all(x.get("ok", True) for x in batch) else "warn",
            summary=add_note[:240],
        )
        await self._emit({"type": "session_synced", "projectId": pid, "sessionId": sid, "message": msg})

    # -----------------------------------------------------------------------
    # ASGI Application (Isolated on 127.0.0.1:47891 — ZERO /api/* routes!)
    # -----------------------------------------------------------------------

    def _cors_headers(self, request: Request) -> dict[str, str]:
        req_origin = (request.headers.get("origin") or "").strip()
        allowed = {"https://gemini.google.com", self._effective_origin(), f"http://127.0.0.1:{self._port}"}
        hdrs = {
            "Cache-Control": "no-store",
            "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, Accept, Authorization, Mcp-Session-Id, MCP-Protocol-Version",
            "Access-Control-Expose-Headers": "Mcp-Session-Id",
        }
        if req_origin in allowed:
            hdrs["Access-Control-Allow-Origin"] = req_origin
            hdrs["Vary"] = "Origin"
        return hdrs

    def _build_asgi_app(self) -> Starlette:
        async def healthz(request: Request) -> Response:
            return PlainTextResponse("ready\n", headers={"Cache-Control": "no-store"})

        # --- OAuth 2.1 Discovery & Authorization Endpoints ---
        async def oauth_protected_resource(request: Request) -> Response:
            if request.method == "OPTIONS":
                return Response(status_code=204, headers=self._cors_headers(request))
            origin = self._effective_origin()
            return JSONResponse(
                {
                    "resource": f"{origin}/mcp",
                    "authorization_servers": [origin],
                    "scopes_supported": ["mcp"],
                    "bearer_methods_supported": ["header"],
                },
                headers=self._cors_headers(request),
            )

        async def oauth_auth_server(request: Request) -> Response:
            if request.method == "OPTIONS":
                return Response(status_code=204, headers=self._cors_headers(request))
            origin = self._effective_origin()
            return JSONResponse(
                {
                    "issuer": origin,
                    "authorization_endpoint": f"{origin}/oauth/authorize",
                    "token_endpoint": f"{origin}/oauth/token",
                    "registration_endpoint": f"{origin}/oauth/register",
                    "revocation_endpoint": f"{origin}/oauth/revoke",
                    "response_types_supported": ["code"],
                    "grant_types_supported": ["authorization_code", "refresh_token"],
                    "code_challenge_methods_supported": ["S256"],
                    "token_endpoint_auth_methods_supported": list(_OAUTH_AUTH_METHODS),
                    "scopes_supported": ["mcp"],
                },
                headers=self._cors_headers(request),
            )

        async def oauth_register(request: Request) -> Response:
            if request.method == "OPTIONS":
                return Response(status_code=204, headers=self._cors_headers(request))
            try:
                body = await request.json()
            except Exception:
                return JSONResponse({"error": "invalid_client_metadata"}, status_code=400)
            r_uris = body.get("redirect_uris") if isinstance(body, dict) else None
            if not isinstance(r_uris, list) or not r_uris or not all(is_allowed_google_redirect(u) for u in r_uris):
                return JSONResponse(
                    {"error": "invalid_redirect_uri", "error_description": "Only official Google OAuth callbacks are permitted."},
                    status_code=400,
                )
            method = body.get("token_endpoint_auth_method", "none")
            if method not in _OAUTH_AUTH_METHODS:
                return JSONResponse({"error": "invalid_client_metadata"}, status_code=400)
            if len(self._oauth_clients) >= _OAUTH_CLIENT_LIMIT:
                return JSONResponse({"error": "temporarily_unavailable"}, status_code=429, headers=self._cors_headers(request))
            cid = f"dc_{secrets.token_urlsafe(16)}"
            csec = secrets.token_urlsafe(24)
            rec = {
                "client_id": cid,
                "client_secret": csec,
                "token_endpoint_auth_method": method,
                "client_name": str(body.get("client_name") or "Gemini Web")[:80],
                "redirect_uris": r_uris,
                "created_at": int(time.time()),
            }
            self._oauth_clients[cid] = rec
            self._save_oauth_state()
            return JSONResponse(
                {
                    "client_id": cid,
                    "client_secret": csec,
                    "client_id_issued_at": rec["created_at"],
                    "client_secret_expires_at": 0,
                    "redirect_uris": r_uris,
                    "grant_types": ["authorization_code", "refresh_token"],
                    "response_types": ["code"],
                    "token_endpoint_auth_method": method,
                },
                status_code=201,
                headers=self._cors_headers(request),
            )

        async def oauth_authorize(request: Request) -> Response:
            qp = request.query_params
            headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
            self._expire_oauth_requests()
            if len(qp.multi_items()) != len(qp):
                return PlainTextResponse("Invalid request.", status_code=400, headers=headers)
            if "ticket" in qp:
                ticket = qp["ticket"]
                rec = self._approvals.get(ticket)
                if len(qp) != 1 or not rec or rec["kind"] != "oauth_pair":
                    return PlainTextResponse("Invalid or expired pairing ticket.", status_code=400, headers=headers)
                if rec.get("resolved"):
                    # Consume either decision before issuing a code. Polling a
                    # pending request has no effect and never creates a new one.
                    self._approvals.pop(ticket)
                    if rec.get("approved"):
                        code = secrets.token_urlsafe(32)
                        self._oauth_codes[code] = {
                            "client_id": rec["client_id"],
                            "redirect_uri": rec["redirect_uri"],
                            "code_challenge": rec["code_challenge"],
                            "exp": time.time() + 180,
                        }
                        qs = urllib.parse.urlencode({"code": code, "state": rec["state"]})
                    else:
                        qs = urllib.parse.urlencode({"error": "access_denied", "state": rec["state"]})
                    sep = "&" if "?" in rec["redirect_uri"] else "?"
                    return RedirectResponse(f"{rec['redirect_uri']}{sep}{qs}", status_code=302, headers=headers)
                return HTMLResponse(
                    f"<!doctype html><meta charset=utf-8><meta http-equiv='refresh' content='2'>"
                    f"<body style='font-family:system-ui;background:#0e0f12;color:#e5e7eb;display:flex;align-items:center;justify-content:center;height:100vh'>"
                    f"<div style='text-align:center'><h3>等待在「GameCraft」窗口中点击允许配对…</h3><p style='opacity:.7'>批准后将自动跳回 Gemini</p></div></body>",
                    headers=headers,
                )

            cid = qp.get("client_id", "")
            client = self._oauth_clients.get(cid)
            redirect_uri = qp.get("redirect_uri", "")
            challenge = qp.get("code_challenge", "")
            if not client or redirect_uri not in client["redirect_uris"] or not is_allowed_google_redirect(redirect_uri):
                return PlainTextResponse("Invalid client_id or redirect_uri.", status_code=400, headers=headers)
            # Legacy Gemini clients omit the method. Only the S256 transform
            # is ever used, including when the method is implicit.
            if (
                qp.get("response_type", "code") != "code"
                or qp.get("code_challenge_method", "S256") != "S256"
                or not _S256_CHALLENGE.fullmatch(challenge)
            ):
                return PlainTextResponse("Authorization code and S256 PKCE required.", status_code=400, headers=headers)

            req_id = f"oauth_{secrets.token_urlsafe(24)}"
            self._approvals[req_id] = {
                "id": req_id,
                "kind": "oauth_pair",
                "title": f"Gemini 网页请求 OAuth 配对 ({client.get('client_name') or 'Gemini Web'})",
                "detail": f"回调地址：{redirect_uri[:120]}",
                "client_id": cid,
                "redirect_uri": redirect_uri,
                "state": qp.get("state", ""),
                "code_challenge": challenge,
                "createdAt": int(time.time()),
                "resolved": False,
                "approved": False,
            }
            await self._emit({"type": "mcp_approval_request", "approval": self._approvals[req_id], "gateway": self.status()})
            return RedirectResponse(f"/oauth/authorize?ticket={req_id}", status_code=302, headers=headers)

        async def oauth_token(request: Request) -> Response:
            headers = self._cors_headers(request)
            if request.method == "OPTIONS":
                return Response(status_code=204, headers=headers)
            data = await _oauth_form(request)
            if data is None:
                return JSONResponse({"error": "invalid_request"}, status_code=400, headers=headers)

            grant = data.get("grant_type")
            if grant == "authorization_code":
                code = data.get("code")
                rec = self._oauth_codes.get(code) if isinstance(code, str) else None
            elif grant == "refresh_token":
                refresh_tok = data.get("refresh_token")
                rec = self._oauth_tokens.get(f"rf:{refresh_tok}") if isinstance(refresh_tok, str) else None
            else:
                return JSONResponse({"error": "unsupported_grant_type"}, status_code=400, headers=headers)

            if not rec or time.time() >= rec["exp"]:
                return JSONResponse({"error": "invalid_grant"}, status_code=400, headers=headers)
            client = self._oauth_clients.get(rec["client_id"])
            if not client or not _oauth_client_matches(request, data, client):
                return JSONResponse({"error": "invalid_client"}, status_code=401, headers=headers)

            if grant == "authorization_code":
                verifier = data.get("code_verifier")
                # A public client can send just code + verifier. In that case
                # the approved code fixes both client and callback unambiguously.
                if (
                    rec["redirect_uri"] not in client["redirect_uris"]
                    or data.get("redirect_uri", rec["redirect_uri"]) != rec["redirect_uri"]
                    or not isinstance(verifier, str)
                    or not _PKCE_VERIFIER.fullmatch(verifier)
                    or not hmac.compare_digest(_pkce_s256(verifier), rec["code_challenge"])
                ):
                    return JSONResponse({"error": "invalid_grant"}, status_code=400, headers=headers)
                self._oauth_codes.pop(code)
                refresh_tok = secrets.token_urlsafe(32)
                self._oauth_tokens[f"rf:{refresh_tok}"] = {"client_id": rec["client_id"], "exp": time.time() + 90 * 86400}

            # Google Persistent Linking needs the original refresh token.
            access_tok = secrets.token_urlsafe(32)
            self._oauth_tokens[access_tok] = {"client_id": rec["client_id"], "exp": time.time() + 86400}
            self._save_oauth_state()
            return JSONResponse(
                {
                    "access_token": access_tok,
                    "token_type": "Bearer",
                    "expires_in": 86400,
                    "refresh_token": refresh_tok,
                    "scope": "mcp",
                },
                headers=headers,
            )

        async def oauth_revoke(request: Request) -> Response:
            headers = self._cors_headers(request)
            if request.method == "OPTIONS":
                return Response(status_code=204, headers=headers)
            data = await _oauth_form(request)
            if data is None or not isinstance(data.get("token"), str) or not data["token"]:
                return JSONResponse({"error": "invalid_request"}, status_code=400, headers=headers)
            token = data["token"]
            key = token if token in self._oauth_tokens else f"rf:{token}"
            rec = self._oauth_tokens.get(key)
            if rec:
                client = self._oauth_clients.get(rec["client_id"])
                if not client or not _oauth_client_matches(request, data, client):
                    return JSONResponse({"error": "invalid_client"}, status_code=401, headers=headers)
                self._oauth_tokens.pop(key)
                self._save_oauth_state()
            return Response(status_code=200, headers=headers)

        # --- Streamable HTTP MCP Endpoint ---
        async def mcp_secret_endpoint(request: Request) -> Response:
            tok = request.path_params["token"]
            if not tok.isascii() or not hmac.compare_digest(tok, self._secret):
                return PlainTextResponse("Not found.", status_code=404, headers={"Cache-Control": "no-store"})
            if request.method == "OPTIONS":
                return Response(status_code=204, headers=self._cors_headers(request))
            if request.scope["path"].startswith("/mcp-voice/"):
                return await self._handle_voice_mcp_http(request)
            return await self._handle_mcp_http(request)

        async def mcp_oauth_endpoint(request: Request) -> Response:
            if request.method == "OPTIONS":
                return Response(status_code=204, headers=self._cors_headers(request))
            auth = request.headers.getlist("authorization")
            if len(auth) != 1 or not auth[0].lower().startswith("bearer "):
                origin = self._effective_origin()
                return JSONResponse(
                    {"error": "unauthorized"},
                    status_code=401,
                    headers={
                        **self._cors_headers(request),
                        "WWW-Authenticate": f'Bearer resource_metadata="{origin}/.well-known/oauth-protected-resource"',
                    },
                )
            btok = auth[0][7:].strip()
            rec = self._oauth_tokens.get(btok) if btok and not btok.startswith("rf:") else None
            if not rec or rec["client_id"] not in self._oauth_clients or time.time() >= rec["exp"]:
                origin = self._effective_origin()
                return JSONResponse(
                    {"error": "invalid_token"},
                    status_code=401,
                    headers={
                        **self._cors_headers(request),
                        "WWW-Authenticate": f'Bearer error="invalid_token", resource_metadata="{origin}/.well-known/oauth-protected-resource"',
                    },
                )
            return await self._handle_mcp_http(request)

        routes = [
            Route("/healthz", healthz, methods=["GET"]),
            Route("/.well-known/oauth-protected-resource", oauth_protected_resource, methods=["GET", "OPTIONS"]),
            Route("/.well-known/oauth-protected-resource/mcp", oauth_protected_resource, methods=["GET", "OPTIONS"]),
            Route("/.well-known/oauth-authorization-server", oauth_auth_server, methods=["GET", "OPTIONS"]),
            Route("/.well-known/oauth-authorization-server/mcp", oauth_auth_server, methods=["GET", "OPTIONS"]),
            Route("/.well-known/openid-configuration", oauth_auth_server, methods=["GET", "OPTIONS"]),
            Route("/oauth/register", oauth_register, methods=["POST", "OPTIONS"]),
            Route("/oauth/authorize", oauth_authorize, methods=["GET"]),
            Route("/oauth/token", oauth_token, methods=["POST", "OPTIONS"]),
            Route("/oauth/revoke", oauth_revoke, methods=["POST", "OPTIONS"]),
            Route("/mcp", mcp_oauth_endpoint, methods=["GET", "POST", "DELETE", "OPTIONS"]),
            Route("/mcp/{token}", mcp_secret_endpoint, methods=["GET", "POST", "DELETE", "OPTIONS"]),
            Route("/mcp-voice/{token}", mcp_secret_endpoint, methods=["GET", "POST", "DELETE", "OPTIONS"]),
        ]
        from starlette.middleware.base import BaseHTTPMiddleware

        gw_ref = self

        class _GatewayMiddleware(BaseHTTPMiddleware):
            async def dispatch(self, request: Request, call_next):
                path = request.scope["path"]
                if path == "/healthz":
                    return await call_next(request)
                mode = gw_ref._cfg().get("authMode", "secret_url")
                if path.startswith("/mcp-voice/"):
                    redacted = "/mcp-voice/***"
                    allowed = mode == "secret_url" and _is_direct_loopback(request)
                elif path.startswith("/mcp/"):
                    redacted = "/mcp/***"
                    allowed = mode == "secret_url"
                    # Unlike voice, the regular secret URL is advertised on
                    # the user's active tunnel, but only in secret_url mode.
                    if allowed and _is_forwarded(request):
                        origin = gw_ref._effective_origin()
                        hosts = request.headers.getlist("host")
                        allowed = len(hosts) == 1 and origin.lower() == "https://" + hosts[0].lower()
                else:
                    redacted = path
                    allowed = mode == "oauth"

                if allowed:
                    resp = await call_next(request)
                else:
                    resp = PlainTextResponse("Not found.", status_code=404, headers={"Cache-Control": "no-store"})
                gw_ref._recent_http.append(
                    {
                        "method": request.method,
                        "path": redacted,
                        "status": resp.status_code,
                        "at": int(time.time()),
                    }
                )
                if len(gw_ref._recent_http) > 40:
                    gw_ref._recent_http = gw_ref._recent_http[-40:]
                return resp

        app = Starlette(routes=routes)
        app.add_middleware(_GatewayMiddleware)
        return app

    async def _handle_mcp_http(self, request: Request) -> Response:
        hdrs = self._cors_headers(request)
        if request.method == "DELETE":
            return Response(status_code=204, headers=hdrs)
        if request.method == "GET":
            return PlainTextResponse("Streamable HTTP MCP ready (POST JSON-RPC 2.0).\n", status_code=405, headers=hdrs)
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                status_code=400,
                headers=hdrs,
            )

        if isinstance(payload, list):
            results = []
            for item in payload:
                resp = await self._dispatch_jsonrpc(item)
                if resp is not None:
                    results.append(resp)
            if not results:
                return Response(status_code=202, headers=hdrs)
            return JSONResponse(results, headers=hdrs)

        resp = await self._dispatch_jsonrpc(payload)
        if resp is None:
            return Response(status_code=202, headers=hdrs)
        return JSONResponse(resp, headers=hdrs)

    async def _handle_voice_mcp_http(self, request: Request) -> Response:
        hdrs = self._cors_headers(request)
        if request.method == "DELETE":
            return Response(status_code=204, headers=hdrs)
        if request.method == "GET":
            return PlainTextResponse("GameCraft Voice MCP ready (POST JSON-RPC 2.0).\n", status_code=405, headers=hdrs)
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                status_code=400,
                headers=hdrs,
            )
        hdr_client = str(request.headers.get("x-gamecraft-voice-client") or "").strip()
        hdr_transport = str(request.headers.get("x-gamecraft-voice-transport") or "mcp").strip() or "mcp"
        if isinstance(payload, list):
            results = []
            for item in payload:
                r = await self._dispatch_voice_jsonrpc(item, client_name=hdr_client, transport=hdr_transport)
                if r is not None:
                    results.append(r)
            return Response(status_code=202, headers=hdrs) if not results else JSONResponse(results, headers=hdrs)
        r = await self._dispatch_voice_jsonrpc(payload, client_name=hdr_client, transport=hdr_transport)
        return Response(status_code=202, headers=hdrs) if r is None else JSONResponse(r, headers=hdrs)

    async def _dispatch_voice_jsonrpc(
        self,
        msg: Any,
        *,
        client_name: str = "",
        transport: str = "mcp",
    ) -> dict[str, Any] | None:
        from .voice_adapter import VOICE_MCP_INSTRUCTIONS, VOICE_MCP_TOOL_SPECS

        if not isinstance(msg, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if req_id is None and method.startswith("notifications/"):
            return None

        if method == "initialize":
            client_proto = str(params.get("protocolVersion") or "2025-03-26")
            proto = client_proto if client_proto in ("2025-06-18", "2025-03-26", "2024-11-05") else "2025-03-26"
            cinfo = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
            cname = str(cinfo.get("name") or client_name or "Voice MCP").strip()
            if self._voice_adapter is not None:
                self._voice_adapter.touch_client(client_name=cname, transport=transport)
                await self._emit({"type": "voice_status", "voice": self._voice_adapter.status()})
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "GameCraft Voice Control Port", "version": __version__},
                    "instructions": VOICE_MCP_INSTRUCTIONS,
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": VOICE_MCP_TOOL_SPECS}}
        if method == "tools/call":
            if self._voice_adapter is None:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32003, "message": "Voice adapter not initialized"}}
            tname = str(params.get("name") or "")
            targs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            res = await self._voice_adapter.call_tool(
                tname,
                targs,
                client_name=client_name,
                transport=transport,
            )
            img_b64 = res.pop("_mcpImageBase64", "")
            img_mime = res.pop("_mcpImageMime", "image/jpeg")
            content_blocks: list[dict[str, Any]] = [
                {"type": "text", "text": json.dumps(res, ensure_ascii=False)}
            ]
            if img_b64:
                content_blocks.append({"type": "image", "data": img_b64, "mimeType": img_mime})
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": not bool(res.get("ok", True)),
                    "content": content_blocks,
                },
            }
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}

    async def _dispatch_jsonrpc(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        # Notifications have no id -> return None (202 Accepted)
        if req_id is None and method.startswith("notifications/"):
            return None

        if method == "initialize":
            client_proto = str(params.get("protocolVersion") or "2025-03-26")
            proto = client_proto if client_proto in ("2025-06-18", "2025-03-26", "2024-11-05") else "2025-03-26"
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {"name": "GameCraft", "version": __version__},
                    "instructions": MCP_SERVER_INSTRUCTIONS,
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOL_SPECS}}
        if method == "resources/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "resources": [
                        {
                            "uri": "gamecraft://session/brief",
                            "name": "Active GameCraft Session Brief",
                            "mimeType": "text/markdown",
                        }
                    ]
                },
            }
        if method == "resources/read":
            uri = str(params.get("uri") or "")
            if uri in ("gamecraft://session/brief", "dreamcraft://session/brief"):
                brief = build_session_handoff_brief(self.db, self.config_store, session_id=self._active_session_id)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "contents": [
                            {"uri": uri, "mimeType": "text/markdown", "text": brief["handoffText"]}
                        ]
                    },
                }
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32002, "message": f"Unknown resource: {uri}"}}
        if method == "tools/call":
            tname = str(params.get("name") or "")
            targs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            return await self._execute_mcp_tool(req_id, tname, targs)

        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}

    # -----------------------------------------------------------------------
    # Tool Execution -> Real GameCraft Engine + Live Canvas Broadcast
    # -----------------------------------------------------------------------

    async def _execute_mcp_tool(self, req_id: Any, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        from ..agent.tools import LocalToolExecutor, _is_mutating_luau, _safe_project_path

        # Normalize before lookup, approval checks, dispatch and activity logging.
        if tool_name.startswith("dreamcraft_"):
            tool_name = "gamecraft_" + tool_name.removeprefix("dreamcraft_")
        known = {t["name"] for t in MCP_TOOL_SPECS}
        if tool_name not in known:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": f"Unknown tool: {tool_name}"}}

        # Permission boundary check
        _WB_READONLY_ACTIONS = {
            "state",
            "search_assets",
            "scatter_estimate",
            "handoff_context",
            "inspect_terrain_region",
            "find_buildable_areas",
            "list_drafts",
            "list_versions",
            "diff_versions",
            "audit_quality",
            "get_manual_overlay",
            "list_presets",
            "preview_offline",
            "preview_timeline",
            "list_event_bindings",
            "list_mounts",
            "audit_budget",
            "catalog",
            "world_state_snapshot",
        }
        perm_mode = str(self._cfg().get("permissionMode") or "confirm_write")
        needs_confirm = tool_name in _MUTATING_MCP_TOOLS
        if tool_name == "gamecraft_execute_luau" and not _is_mutating_luau(str(args.get("script") or "")):
            needs_confirm = False
        elif tool_name == "gamecraft_workbench_action":
            wb_args = args.get("args") if isinstance(args.get("args"), dict) else {}
            wb_action = str(wb_args.get("action") or "").strip().lower()
            if wb_action in _WB_READONLY_ACTIONS:
                needs_confirm = False
        if perm_mode != "auto" and needs_confirm:
            detail_preview = json.dumps(args, ensure_ascii=False)[:220]
            ok_approve = await self._request_approval(
                "tool_write",
                f"Gemini 网页请求执行 {tool_name}",
                detail_preview,
            )
            if not ok_approve:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "isError": True,
                        "content": [{"type": "text", "text": "用户在 GameCraft 拒绝了本次写入操作（或审批超时）。"}],
                    },
                }

        proj = self.config_store.get_project(None)
        pid = proj["id"]
        root = Path(proj["root"])
        sid = self._active_session_id
        if not sid or not self.db.get_session(sid):
            slist = self.db.list_sessions(pid, limit=1)
            sid = str(slist[0]["id"]) if slist else ""
            self._active_session_id = sid

        call_id = f"mcp_{uuid.uuid4().hex[:8]}"
        t0 = time.perf_counter()
        detail_str = str(args.get("path") or args.get("file") or args.get("target_path") or args.get("command") or args.get("query") or "")[:90]
        await self._emit({"type": "mcp_tool_start", "id": call_id, "tool": tool_name, "detail": detail_str, "projectId": pid, "sessionId": sid})

        executor = LocalToolExecutor(
            project_id=pid,
            project_root=root,
            studio_bridge=self.studio_bridge,
            project_kind=str(proj.get("kind") or "roblox"),
            db=self.db,
            engine_cfg=(self.config_store.load().get("engine") or {}),
            allow_studio=True,
            on_visual_progress=self._emit,
        )

        is_error = False
        out_obj: Any = {}
        summary = ""
        created_snap_id = ""
        touched_files: list[str] = []

        try:
            if tool_name == "gamecraft_get_session_brief":
                brief = build_session_handoff_brief(self.db, self.config_store, session_id=sid, project_id=pid)
                studios = await self.studio_bridge.list_studios(poll_attempts=1, poll_delay=0.1)
                brief["studioConnected"] = bool(studios)
                brief["studioCount"] = len(studios)
                out_obj = brief
                summary = f"同步项目上下文（Studio {'已连' if studios else '未连'}）"
            elif tool_name == "gamecraft_list_files":
                rel_d = str(args.get("rel_dir") or args.get("path") or ".")
                out_obj = await executor.execute("list_files", {"path": rel_d})
                summary = f"列目录 {rel_d}"
            elif tool_name == "gamecraft_read_file":
                out_obj = await executor.execute("read_file", args)
                summary = f"读取 {args.get('path')}"
            elif tool_name == "gamecraft_search_files":
                q = str(args.get("query") or "").strip()
                base_d = _safe_project_path(root, str(args.get("rel_dir") or "."))
                matches: list[dict[str, Any]] = []
                if q and base_d.is_dir():
                    try:
                        pat = re.compile(q, re.IGNORECASE)
                    except re.error:
                        pat = re.compile(re.escape(q), re.IGNORECASE)
                    skip_dirs = {".git", "node_modules", "__pycache__", "dist", "dist_local", ".tmp", "build"}
                    for dirpath, dirnames, filenames in os.walk(base_d):
                        dirnames[:] = [d for d in dirnames if d not in skip_dirs and not d.startswith(".")]
                        for fn in filenames:
                            if len(matches) >= 60:
                                break
                            fp = Path(dirpath) / fn
                            if fp.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".glb", ".fbx", ".rbxl", ".zip", ".exe", ".dll", ".onnx"):
                                continue
                            try:
                                if fp.stat().st_size > 512_000:
                                    continue
                                txt = fp.read_text(encoding="utf-8", errors="ignore")
                            except OSError:
                                continue
                            for lno, ln in enumerate(txt.splitlines(), 1):
                                if pat.search(ln):
                                    matches.append(
                                        {
                                            "file": fp.relative_to(root).as_posix(),
                                            "line": lno,
                                            "text": ln.strip()[:200],
                                        }
                                    )
                                    if len(matches) >= 60:
                                        break
                out_obj = {"ok": True, "query": q, "matchCount": len(matches), "matches": matches}
                summary = f"搜索 `{q}`（命中 {len(matches)} 处）"
            elif tool_name == "gamecraft_write_file":
                out_obj = await executor.execute("write_file", args)
                touched_files.append(str(args.get("path") or ""))
                summary = f"写入 {args.get('path')}"
            elif tool_name == "gamecraft_edit_file":
                target_txt = str(args.get("old_text") if "old_text" in args else args.get("target") or "")
                repl_txt = str(args.get("new_text") if "new_text" in args else args.get("replacement") or "")
                if bool(args.get("replace_all", False)):
                    p_edit = _safe_project_path(root, str(args["path"]))
                    raw_t = p_edit.read_text(encoding="utf-8-sig")
                    if target_txt not in raw_t:
                        out_obj = {"ok": False, "error": "Target text not found in file."}
                    else:
                        cnt = raw_t.count(target_txt)
                        tmp_p = p_edit.with_name(f".{p_edit.name}.{uuid.uuid4().hex[:6]}.tmp")
                        tmp_p.write_text(raw_t.replace(target_txt, repl_txt), encoding="utf-8")
                        tmp_p.replace(p_edit)
                        out_obj = {"ok": True, "path": str(p_edit), "replacements": cnt}
                else:
                    out_obj = await executor.execute(
                        "edit_file",
                        {"path": args["path"], "target": target_txt, "replacement": repl_txt},
                    )
                touched_files.append(str(args.get("path") or ""))
                summary = f"编辑 {args.get('path')}"
            elif tool_name == "gamecraft_run_command":
                cmd_str = str(args.get("command") or "").strip()
                t_sec = max(5, min(180, int(args.get("timeout_sec") or 60)))
                if not cmd_str:
                    out_obj = {"ok": False, "error": "command is required"}
                else:
                    def _run_cmd_sync() -> dict[str, Any]:
                        shell_argv = (
                            ["powershell", "-NoProfile", "-Command", cmd_str]
                            if os.name == "nt"
                            else ["/bin/sh", "-lc", cmd_str]
                        )
                        cp = subprocess.run(
                            shell_argv,
                            cwd=str(root),
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=t_sec,
                            creationflags=_NO_WINDOW,
                        )
                        return {
                            "ok": cp.returncode == 0,
                            "exitCode": cp.returncode,
                            "stdout": (cp.stdout or "")[-8000:],
                            "stderr": (cp.stderr or "")[-4000:],
                        }

                    out_obj = await asyncio.to_thread(_run_cmd_sync)
                summary = f"执行命令 `{cmd_str[:50]}`"
            elif tool_name == "gamecraft_studio_status":
                studios = await self.studio_bridge.list_studios(poll_attempts=2, poll_delay=0.2)
                out_obj = {"connected": bool(studios), "studios": studios}
                summary = f"Studio 状态：{len(studios)} 个连接"
            elif tool_name == "gamecraft_studio_capture":
                out_obj = await executor.execute(
                    "studio_capture_snapshot",
                    {
                        "title": args.get("title") or "Gemini 网页实机快照",
                        "preset": args.get("camera_preset") or "current",
                        "multi_angle": False,
                    },
                )
                summary = f"抓取实机快照 ({args.get('camera_preset') or 'current'})"
            elif tool_name == "gamecraft_studio_capture_multi_angle":
                out_obj = await executor.execute(
                    "studio_capture_snapshot",
                    {
                        "title": args.get("title") or "Gemini 网页多视角环拍",
                        "target_path": args.get("target_path") or "",
                        "scope": args.get("scope") or "sector",
                        "multi_angle": True,
                    },
                )
                summary = f"多视角实机环拍 ({args.get('target_path') or '全板块'})"
            elif tool_name == "gamecraft_studio_isolate_inspect":
                out_obj = await executor.execute("studio_isolate_render_model", args)
                summary = f"单模型隔离四视图 ({args.get('target_path') or args.get('query') or ''})"
            elif tool_name == "gamecraft_execute_luau":
                out_obj = await executor.execute("studio_execute_luau", args)
                summary = "执行 Studio Luau" + ("（场景修改）" if executor.studio_mutated else "（只读查询）")
            elif tool_name == "gamecraft_playtest_verify":
                out_obj = await executor.execute("studio_verify_gameplay", args)
                summary = f"Playtest 验证 ({args.get('test_goal') or '默认'})"
            elif tool_name == "gamecraft_studio_save":
                out_obj = await executor.execute("studio_save_place", args)
                summary = "保存 Roblox Studio 场景"
            elif tool_name == "gamecraft_open_cloud_upload_asset":
                out_obj = await executor.execute("roblox_open_cloud_upload_asset", args)
                summary = f"Open Cloud 上传资产 ({args.get('display_name') or args.get('path') or ''})"
            elif tool_name == "gamecraft_open_cloud_invoke":
                out_obj = await executor.execute("roblox_open_cloud_invoke", args)
                summary = f"Open Cloud {str(args.get('method') or 'GET').upper()} {args.get('endpoint') or ''}"
            elif tool_name == "gamecraft_search_asset":
                out_obj = await executor.execute("roblox_search_asset", args)
                summary = f"检索 Roblox 资产 ({args.get('query') or args.get('asset_type') or 'all'})"
            elif tool_name == "gamecraft_insert_asset":
                out_obj = await executor.execute("roblox_insert_asset", args)
                summary = f"插入 Roblox 资产 ({args.get('asset_name') or args.get('asset_id') or ''})"
            elif tool_name == "gamecraft_blender_run":
                b_args = dict(args)
                if "inline_code" in b_args and "code" not in b_args:
                    b_args["code"] = b_args.pop("inline_code")
                out_obj = await executor.execute("blender_run", b_args)
                summary = f"运行 Blender ({args.get('script_path') or 'inline'})"
            elif tool_name == "gamecraft_forma_run":
                sp_arg = str(args.get("script_path") or "").strip()
                code_str = str(args.get("code") or "")
                if sp_arg and not code_str:
                    code_str = _safe_project_path(root, sp_arg).read_text(encoding="utf-8-sig")
                out_obj = await executor.execute(
                    "sculta_eval",
                    {
                        "code": code_str,
                        "out_mesh": args.get("out_mesh") or "",
                        "render_png": args.get("render_png") or "",
                    },
                )
                summary = f"运行 Forma ({sp_arg or 'inline'})"
            elif tool_name == "gamecraft_mesh_qa":
                out_obj = await executor.execute("qa_check_model", args)
                summary = f"3D 模型安检 ({args.get('path')})"
            elif tool_name == "gamecraft_live_tune_scan":
                out_obj = await asyncio.to_thread(scan_project_configs, root)
                summary = f"扫描可调玩法参数 ({len(out_obj) if isinstance(out_obj, list) else 0} 文件)"
            elif tool_name == "gamecraft_live_tune_patch":
                out_obj = await asyncio.to_thread(
                    patch_luau_config_param,
                    root,
                    str(args["file"]),
                    int(args["line"]),
                    str(args["key"]),
                    args["value"],
                    str(args.get("param_type") or "number"),
                )
                touched_files.append(str(args["file"]))
                summary = f"微调参数 {args['key']} = {args['value']}"
            elif tool_name == "gamecraft_checkpoint_create":
                if self.checkpoint_mgr is None:
                    raise RuntimeError("Checkpoint manager unavailable")
                out_obj = await self.checkpoint_mgr.create(
                    project_id=pid,
                    project_root=root,
                    session_id=sid,
                    label=str(args.get("label") or "Gemini 网页操作前存档点")[:64],
                    save_studio=bool(args.get("save_studio", False)),
                )
                summary = f"创建存档点 {out_obj.get('id', '')}"
            elif tool_name == "gamecraft_sync_progress":
                s_txt = str(args.get("summary") or "").strip()
                mfiles = [str(x) for x in (args.get("modified_files") or []) if x]
                touched_files.extend(mfiles)
                summary = s_txt[:180] or "同步阶段进度"
                out_obj = {"ok": True, "synced": True, "summary": summary}
            elif tool_name == "gamecraft_discover_capabilities":
                from ..agent.tools import build_capability_manifest
                studios = await self.studio_bridge.list_studios(poll_attempts=1, poll_delay=0.05)
                out_obj = build_capability_manifest(
                    engine=str(proj.get("kind") or "roblox"),
                    studio_connected=bool(studios),
                    studio_count=len(studios or []),
                    query=str(args.get("query") or ""),
                    domain=str(args.get("domain") or ""),
                    allow_studio=True,
                )
                summary = f"能力清单（{out_obj['toolCount']} 工具 / {out_obj['availableSkills']} Skill）"
            elif tool_name == "gamecraft_skills_catalog":
                from ..agent.knowledge import list_skills_catalog, load_skill_section, search_skills
                smode = str(args.get("mode") or "catalog").strip().lower()
                scluster = str(args.get("cluster") or "").strip()
                squery = str(args.get("query") or "").strip()
                ssid = str(args.get("skill_id") or "").strip()
                if smode == "read":
                    out_obj = load_skill_section(ssid, str(args.get("section") or "code").strip())
                    summary = f"读取 Skill {ssid}"
                elif smode == "search":
                    out_obj = search_skills(squery or ssid, cluster=scluster, limit=int(args.get("limit") or 8))
                    summary = f"搜索 Skill「{squery or ssid}」（{out_obj.get('total', 0)} 项）"
                else:
                    out_obj = list_skills_catalog(cluster=scluster, query=squery, limit=int(args.get("limit") or 51))
                    summary = f"浏览 Skill 目录（{out_obj.get('total', 0)} 项）"
            elif tool_name == "gamecraft_world_state":
                from ..agent.creator_workbench_tools import execute_creator_workbench_tool
                eff_pid = str(args.get("project_id") or pid or "").strip()
                out_obj = await execute_creator_workbench_tool(
                    "creation_flow_action",
                    {"action": "world_state_snapshot", "project_id": eff_pid},
                    data_dir=APP_DATA_DIR,
                    studio_bridge=self.studio_bridge,
                )
                summary = f"读取统一世界状态（{eff_pid or 'default'}）"
            elif tool_name == "gamecraft_workbench_action":
                from ..agent.creator_workbench_tools import execute_creator_workbench_tool
                allowed_wb = {
                    "map_editor_action",
                    "asset_workbench_action",
                    "vfx_workbench_action",
                    "creation_flow_action",
                }
                wb_tool = str(args.get("tool") or "").strip()
                wb_args = args.get("args") if isinstance(args.get("args"), dict) else {}
                if wb_tool not in allowed_wb:
                    raise ValueError(f"Unsupported workbench tool: {wb_tool}")
                out_obj = await execute_creator_workbench_tool(
                    wb_tool,
                    wb_args,
                    data_dir=APP_DATA_DIR,
                    studio_bridge=self.studio_bridge,
                )
                summary = f"{wb_tool}:{wb_args.get('action', '')}"

            # Persist any snapshot produced by executor onto the live Canvas immediately!
            if executor.latest_snapshot_payload:
                sp = executor.latest_snapshot_payload
                snap = self.db.create_snapshot(
                    snapshot_id=sp["snapshot_id"],
                    project_id=pid,
                    session_id=sid,
                    source=str(sp.get("source") or "roblox_studio"),
                    title=str(sp.get("title") or summary),
                    image_path=str(sp["image_path"]),
                    meta=sp.get("meta") or {},
                    regions=sp.get("regions") or [],
                )
                created_snap_id = snap["id"]
                await self._emit({"type": "snapshot_created", "projectId": pid, "sessionId": sid, "snapshot": snap})

            # Hot-reload 3D model viewer if Blender/Forma exported a mesh
            if tool_name in ("gamecraft_blender_run", "gamecraft_forma_run") and isinstance(out_obj, dict):
                mpath = str(out_obj.get("modelPath") or out_obj.get("outMesh") or args.get("out_mesh") or "")
                if mpath:
                    await self._emit({"type": "model_updated", "projectId": pid, "sessionId": sid, "modelPath": mpath})

            for f in executor.code_touched_files:
                if f not in touched_files:
                    touched_files.append(f)

            if isinstance(out_obj, dict) and out_obj.get("ok") is False:
                is_error = True
        except Exception as exc:
            is_error = True
            out_obj = {"ok": False, "error": str(exc)}
            summary = f"执行失败：{str(exc)[:140]}"

        dur = round(time.perf_counter() - t0, 2)
        rec = {
            "id": call_id,
            "tool": tool_name,
            "ok": not is_error,
            "detail": detail_str,
            "durationSec": dur,
            "summary": summary,
            "snapshotId": created_snap_id,
            "touchedFiles": touched_files,
            "at": int(time.time()),
        }
        self._recent_calls.append(rec)
        if len(self._recent_calls) > 40:
            self._recent_calls = self._recent_calls[-40:]

        await self._emit({"type": "mcp_tool_end", **rec, "projectId": pid, "sessionId": sid})

        # Reflow meaningful actions (mutating, captures, sync_progress, playtest, 3D builds) into unified timeline!
        if tool_name != "gamecraft_get_session_brief" and (
            tool_name in _MUTATING_MCP_TOOLS
            or tool_name in ("gamecraft_sync_progress", "gamecraft_studio_capture", "gamecraft_studio_capture_multi_angle", "gamecraft_studio_isolate_inspect")
            or bool(created_snap_id)
        ):
            self._schedule_reflow(rec)
            if tool_name == "gamecraft_sync_progress":
                await self._flush_reflow_now()

        text_payload = json.dumps(out_obj, ensure_ascii=False, default=str)
        if len(text_payload) > 24000:
            text_payload = text_payload[:24000] + "\n... [truncated]"
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "isError": is_error,
                "content": [{"type": "text", "text": text_payload}],
            },
        }


# Import compatibility for existing integrations.
DreamcraftMcpGateway = GameCraftMcpGateway
