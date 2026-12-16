"""Native Dreamcraft Studio Built-In MCP Gateway, Cloudflared Tunnel Manager, and Gemini Web Sync Engine.

Replaces standalone Gemini-Bridge completely by exposing Dreamcraft Studio's native tools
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
import uvicorn

from .. import __version__
from ..config import APP_DATA_DIR, SNAPSHOTS_DIR, ConfigStore
from ..db import StudioDB
from .concept_art import discover_reference_images
from .live_tuning import patch_luau_config_param, scan_project_configs
from .studio_bridge import StudioBridge

BroadcastFn = Callable[[dict[str, Any]], Awaitable[None]]

_SECRET_FILE = APP_DATA_DIR / "mcp_gateway_secret.json"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_TUNNEL_URL_RE = re.compile(rb"https://[a-z0-9-]+\.trycloudflare\.com")
_GOOGLE_OAUTH_HOSTS = {
    "oauth-redirect.googleusercontent.com",
    "oauth-redirect-sandbox.googleusercontent.com",
    "oauth-redirect-test.googleusercontent.com",
}
_MUTATING_MCP_TOOLS = {
    "dreamcraft_write_file",
    "dreamcraft_edit_file",
    "dreamcraft_run_command",
    "dreamcraft_execute_luau",
    "dreamcraft_studio_save",
    "dreamcraft_blender_run",
    "dreamcraft_forma_run",
    "dreamcraft_live_tune_patch",
    "dreamcraft_checkpoint_create",
}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
_GEMINI_DL_NAME_RE = re.compile(r"(gemini[_ -]?generated|imagen|unnamed|whisk|dreamcraft|^image(?: \(\d+\))?\.(?:png|jpe?g|webp)$)", re.IGNORECASE)

MCP_SERVER_INSTRUCTIONS = (
    "You are connected directly to **造梦工坊 (Dreamcraft Studio)** running on the user's computer. "
    "ALWAYS start a new or resumed task by calling `dreamcraft_get_session_brief` to read the active game project root, "
    "recent unified-chat memory & progress summary, build checklist, latest SAM pixel-contour picks with 3D world coordinates, "
    "and discovered reference concept art. "
    "Use `dreamcraft_list_files` / `dreamcraft_read_file` / `dreamcraft_search_files` / `dreamcraft_write_file` / `dreamcraft_edit_file` "
    "for local project files; use `dreamcraft_studio_capture`, `dreamcraft_studio_capture_multi_angle`, "
    "`dreamcraft_studio_isolate_inspect`, `dreamcraft_execute_luau`, and `dreamcraft_playtest_verify` for Roblox Studio; "
    "use `dreamcraft_blender_run`, `dreamcraft_forma_run`, and `dreamcraft_mesh_qa` for 3D assets; "
    "use `dreamcraft_live_tune_scan` / `dreamcraft_live_tune_patch` for gameplay parameter tuning; "
    "and call `dreamcraft_sync_progress` after finishing a meaningful milestone so the shared timeline & memory stay synced "
    "with the user's Dreamcraft Studio workspace. "
    "Note: If you need to inspect a captured screenshot visually and MCP image blocks are not rendered in your client, "
    "ask the user to click '发给 Gemini 网页' in the right-hand Dreamcraft Canvas."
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
    try:
        u = urllib.parse.urlsplit(str(uri or "").strip())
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


# ---------------------------------------------------------------------------
# Cloudflared Tunnel Manager
# ---------------------------------------------------------------------------

class CloudflaredManager:
    """Manages an optional Cloudflare Quick or Named Tunnel forwarding ONLY to the isolated MCP port."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._origin: str = ""
        self._mode: str = "none"  # none | quick | named
        self._metrics_port: int = 0
        self._last_error: str = ""
        self._started_at: float = 0.0

    def status(self) -> dict[str, Any]:
        with self._lock:
            alive = self._proc is not None and self._proc.poll() is None
            if self._proc is not None and not alive:
                self._proc = None
                self._origin = ""
                self._mode = "none"
            ready = alive and (_probe_cloudflared_ready(self._metrics_port) if self._metrics_port else True)
            return {
                "installed": bool(find_cloudflared_bin()),
                "binary": find_cloudflared_bin(),
                "running": alive,
                "ready": ready,
                "mode": self._mode if alive else "none",
                "origin": self._origin if alive else "",
                "metricsPort": self._metrics_port if alive else 0,
                "startedAt": int(self._started_at) if alive else 0,
                "error": self._last_error,
            }

    def start_quick(self, mcp_port: int, *, timeout: float = 40.0) -> str:
        exe = find_cloudflared_bin()
        if not exe:
            raise RuntimeError("未找到 cloudflared，请先安装（Windows: winget install Cloudflare.cloudflared；macOS: brew install cloudflared）。")
        self.stop()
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
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=_NO_WINDOW,
        )
        res_q: queue.Queue[tuple[str | None, str | None]] = queue.Queue(maxsize=1)

        def _drain() -> None:
            tail = b""
            reported = False
            assert proc.stdout is not None
            try:
                while True:
                    chunk = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(4096)
                    if not chunk:
                        break
                    if not reported:
                        tail = (tail + chunk)[-16384:]
                        m = _TUNNEL_URL_RE.search(tail)
                        if m:
                            res_q.put((m.group().decode("ascii"), None))
                            reported = True
            except Exception:
                pass
            if not reported:
                res_q.put((None, tail[-600:].decode("utf-8", errors="replace")))

        threading.Thread(target=_drain, daemon=True, name="GAS-CloudflaredDrain").start()
        try:
            url, err = res_q.get(timeout=timeout)
        except queue.Empty:
            self._terminate_proc(proc)
            self._last_error = "等待 Cloudflare 临时隧道超时（40s），请检查网络或代理。"
            raise RuntimeError(self._last_error)

        if not url:
            self._terminate_proc(proc)
            if err and ("429" in err or "Too Many Requests" in err):
                self._last_error = "Cloudflare 免费临时隧道触发限流（HTTP 429），请等待 20 秒重试或配置固定 Named Tunnel。"
            else:
                self._last_error = f"cloudflared 未返回隧道地址：{(err or '').strip()[:260]}"
            raise RuntimeError(self._last_error)

        with self._lock:
            self._proc = proc
            self._origin = url.rstrip("/")
            self._mode = "quick"
            self._metrics_port = mport
            self._started_at = time.time()
            self._last_error = ""
        return self._origin

    def start_named(self, token: str, origin: str, *, timeout: float = 20.0) -> str:
        exe = find_cloudflared_bin()
        if not exe:
            raise RuntimeError("未找到 cloudflared，请先安装后再启用固定隧道。")
        tok = (token or "").strip()
        orig = (origin or "").strip().rstrip("/")
        if not tok:
            raise RuntimeError("固定 Named Tunnel 必须填写 Tunnel Token。")
        if not orig.startswith("https://"):
            raise RuntimeError("固定 Named Tunnel 必须填写 https:// 开头的绑定域名。")
        self.stop()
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
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=_NO_WINDOW,
        )
        tail_buf = bytearray()

        def _drain() -> None:
            assert proc.stdout is not None
            try:
                while True:
                    chunk = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(4096)
                    if not chunk:
                        break
                    tail_buf.extend(chunk)
                    if len(tail_buf) > 16384:
                        del tail_buf[:-16384]
            except Exception:
                pass

        threading.Thread(target=_drain, daemon=True, name="GAS-CloudflaredNamedDrain").start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                err_txt = bytes(tail_buf[-500:]).decode("utf-8", errors="replace").strip()
                self._last_error = f"Named Tunnel 退出：{err_txt[:240]}"
                raise RuntimeError(self._last_error)
            if _probe_cloudflared_ready(mport, timeout=1.0):
                break
            time.sleep(0.4)

        with self._lock:
            self._proc = proc
            self._origin = orig
            self._mode = "named"
            self._metrics_port = mport
            self._started_at = time.time()
            self._last_error = ""
        return self._origin

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen[bytes] | None) -> None:
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
        except Exception:
            pass

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            self._origin = ""
            self._mode = "none"
            self._metrics_port = 0
            self._started_at = 0.0
        self._terminate_proc(proc)


# ---------------------------------------------------------------------------
# MCP Tool Definitions
# ---------------------------------------------------------------------------

MCP_TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "dreamcraft_get_session_brief",
        "description": (
            "Read the active Dreamcraft Studio project root, recent unified-chat memory & work summary, "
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
        "name": "dreamcraft_list_files",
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
        "name": "dreamcraft_read_file",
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
        "name": "dreamcraft_search_files",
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
        "name": "dreamcraft_write_file",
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
        "name": "dreamcraft_edit_file",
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
        "name": "dreamcraft_run_command",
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
        "name": "dreamcraft_studio_status",
        "description": "Check connected Roblox Studio instances and current Edit/Play state.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "dreamcraft_studio_capture",
        "description": "Capture a live Roblox Studio viewport screenshot and sync it onto the Dreamcraft Canvas.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "camera_preset": {"type": "string", "enum": ["current", "overview", "front", "side", "top"]},
            },
        },
    },
    {
        "name": "dreamcraft_studio_capture_multi_angle",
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
        "name": "dreamcraft_studio_isolate_inspect",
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
        "name": "dreamcraft_execute_luau",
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
        "name": "dreamcraft_playtest_verify",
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
        "name": "dreamcraft_studio_save",
        "description": "Save the open Roblox Studio place file cleanly.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "dreamcraft_blender_run",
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
        "name": "dreamcraft_forma_run",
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
        "name": "dreamcraft_mesh_qa",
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
        "name": "dreamcraft_live_tune_scan",
        "description": "Scan tunable gameplay numeric/boolean/color parameters across Luau config files in the project.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "dreamcraft_live_tune_patch",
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
        "name": "dreamcraft_checkpoint_create",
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
        "name": "dreamcraft_sync_progress",
        "description": (
            "Write a milestone summary from Gemini Web directly into Dreamcraft Studio's shared session timeline, "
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
]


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
    """Build a crisp, token-efficient handoff brief + primary image path to send from Dreamcraft to Gemini Web."""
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
        f"【造梦工坊同步上下文】项目：`{proj['name']}`（路径：`{root}`，会话：`{(sess or {}).get('title') or '默认'}`）",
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
    parts.append("（如需读取最新场景/文件或直接修改，请直接调用造梦工坊内置 MCP 工具，首步可调 `dreamcraft_get_session_brief`。）")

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


def copy_handoff_to_os_clipboard(image_path: str = "", text: str = "", *, copy_mode: str = "auto") -> dict[str, Any]:
    """Native OS clipboard helper for Chrome single-window Gemini embed (supports image, text, or auto)."""
    copied_image = False
    copied_text = False
    mode = (copy_mode or "auto").strip().lower()
    img_p = Path(image_path) if image_path else None
    if mode != "text" and img_p and img_p.is_file():
        if sys.platform == "win32":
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
                script = f'set the clipboard to (read (POSIX file "{str(img_p)}") as «class PNGf»)'
                cp = subprocess.run(["osascript", "-e", script], capture_output=True, timeout=6)
                copied_image = cp.returncode == 0
            except Exception:
                copied_image = False
    if text and (mode == "text" or not copied_image):
        try:
            if sys.platform == "win32":
                copied_text = _win32_set_clipboard_text(text)
            elif sys.platform == "darwin":
                subprocess.run(["pbcopy"], input=text.encode("utf-8"), capture_output=True, timeout=5)
                copied_text = True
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

class DreamcraftMcpGateway:
    """Isolated loopback Streamable HTTP MCP server + Cloudflared tunnel + live shared-session sync."""

    def __init__(
        self,
        *,
        db: StudioDB,
        config_store: ConfigStore,
        studio_bridge: StudioBridge,
        checkpoint_mgr: Any = None,
        broadcast: BroadcastFn | None = None,
    ) -> None:
        self.db = db
        self.config_store = config_store
        self.studio_bridge = studio_bridge
        self.checkpoint_mgr = checkpoint_mgr
        self._broadcast = broadcast

        self.tunnel = CloudflaredManager()
        self._secret: str = ensure_gateway_secret()
        self._server: uvicorn.Server | None = None
        self._server_task: asyncio.Task[Any] | None = None
        self._port: int = 47891
        self._running: bool = False
        self._started_at: float = 0.0
        self._last_error: str = ""
        self._active_session_id: str = ""

        # OAuth 2.1 in-memory registry (bounded, ephemeral per run + secret-url persistent)
        self._oauth_clients: dict[str, dict[str, Any]] = {}
        self._oauth_codes: dict[str, dict[str, Any]] = {}
        self._oauth_tokens: dict[str, dict[str, Any]] = {}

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

    def set_broadcast(self, fn: BroadcastFn) -> None:
        self._broadcast = fn

    def set_active_session(self, session_id: str) -> None:
        if session_id:
            self._active_session_id = session_id

    def _cfg(self) -> dict[str, Any]:
        raw = self.config_store.load().get("mcpGateway")
        return raw if isinstance(raw, dict) else {}

    def _effective_origin(self) -> str:
        t_st = self.tunnel.status()
        if t_st.get("running") and t_st.get("origin"):
            return str(t_st["origin"]).rstrip("/")
        return f"http://127.0.0.1:{self._port}"

    def _mcp_endpoint_url(self, origin: str = "") -> str:
        base = (origin or self._effective_origin()).rstrip("/")
        auth_mode = str(self._cfg().get("authMode") or "secret_url")
        if auth_mode == "oauth":
            return f"{base}/mcp"
        return f"{base}/mcp/{self._secret}"

    def status(self) -> dict[str, Any]:
        cfg = self._cfg()
        t_st = self.tunnel.status()
        auth_mode = str(cfg.get("authMode") or "secret_url")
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
        return {
            "running": self._running,
            "port": self._port,
            "authMode": auth_mode,
            "permissionMode": str(cfg.get("permissionMode") or "auto"),
            "tunnelMode": str(cfg.get("tunnelMode") or "quick"),
            "namedTunnelOrigin": str(cfg.get("namedTunnelOrigin") or ""),
            "hasNamedTunnelToken": bool(str(cfg.get("namedTunnelToken") or "").strip()),
            "autoWatchDownloads": bool(cfg.get("autoWatchDownloads", True)),
            "localEndpointUrl": self._mcp_endpoint_url(f"http://127.0.0.1:{self._port}"),
            "publicEndpointUrl": self._mcp_endpoint_url(t_st["origin"]) if t_st.get("running") and t_st.get("origin") else "",
            "activeEndpointUrl": self._mcp_endpoint_url(origin),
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
            u_cfg = uvicorn.Config(
                asgi,
                host="127.0.0.1",
                port=self._port,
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
                )
            else:
                await asyncio.to_thread(self.tunnel.start_quick, self._port)

        if bool(cfg.get("autoWatchDownloads", True)) and (self._downloads_task is None or self._downloads_task.done()):
            self._downloads_task = asyncio.create_task(self._watch_downloads_loop(), name="GAS-GeminiDownloadsWatch")

        st = self.status()
        await self._emit({"type": "mcp_gateway_status", "gateway": st})
        return st

    async def stop(self) -> dict[str, Any]:
        await self._flush_reflow_now()
        if self._downloads_task and not self._downloads_task.done():
            self._downloads_task.cancel()
            try:
                await self._downloads_task
            except (asyncio.CancelledError, Exception):
                pass
            self._downloads_task = None

        await asyncio.to_thread(self.tunnel.stop)

        # Resolve any waiting approvals as denied
        for req_id, fut in list(self._approval_futures.items()):
            if not fut.done():
                fut.set_result(False)
        self._approval_futures.clear()
        self._approvals.clear()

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
        rec = self._approvals.get(req_id)
        if not rec:
            raise KeyError(f"Approval request not found: {req_id}")
        rec["resolved"] = True
        rec["approved"] = bool(approved)
        fut = self._approval_futures.pop(req_id, None)
        if fut is not None and not fut.done():
            fut.set_result(bool(approved))
        st = self.status()
        await self._emit({"type": "mcp_gateway_status", "gateway": st})
        return {"ok": True, "id": req_id, "approved": bool(approved), "gateway": st}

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
        await self._emit({"type": "mcp_approval_request", "approval": item, "gateway": self.status()})
        try:
            return bool(await asyncio.wait_for(fut, timeout=timeout))
        except asyncio.TimeoutError:
            item["resolved"] = True
            item["approved"] = False
            self._approval_futures.pop(req_id, None)
            await self._emit({"type": "mcp_gateway_status", "gateway": self.status()})
            return False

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
        if self._downloads_task is None or self._downloads_task.done():
            try:
                self._downloads_task = asyncio.create_task(self._watch_downloads_loop(), name="GAS-GeminiDlWatch")
            except RuntimeError:
                pass

    async def _watch_downloads_loop(self) -> None:
        dl_dir = Path.home() / "Downloads"
        if not dl_dir.is_dir():
            return
        # Seed existing files so we ONLY auto-ingest images saved AFTER the gateway starts
        try:
            for fp in dl_dir.iterdir():
                if fp.is_file() and fp.suffix.lower() in _IMAGE_EXTS:
                    st = fp.stat()
                    self._seen_downloads.add((str(fp.resolve()), int(st.st_mtime)))
        except OSError:
            pass
        while True:
            await asyncio.sleep(2.5)
            try:
                if not bool(self._cfg().get("autoWatchDownloads", True)):
                    continue
                if not dl_dir.is_dir():
                    continue
                for fp in dl_dir.iterdir():
                    if not fp.is_file() or fp.suffix.lower() not in _IMAGE_EXTS:
                        continue
                    if not _GEMINI_DL_NAME_RE.search(fp.name):
                        continue
                    try:
                        st = fp.stat()
                    except OSError:
                        continue
                    key = (str(fp.resolve()), int(st.st_mtime))
                    if key in self._seen_downloads or st.st_size < 2048:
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
        if req_origin in allowed or req_origin.startswith("https://gemini.google.com"):
            hdrs["Access-Control-Allow-Origin"] = req_origin
            hdrs["Vary"] = "Origin"
        return hdrs

    def _build_asgi_app(self) -> Starlette:
        async def healthz(request: Request) -> Response:
            return PlainTextResponse("ready\n", headers={"Cache-Control": "no-store"})

        async def options_any(request: Request) -> Response:
            return Response(status_code=204, headers=self._cors_headers(request))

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
                    "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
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
            cid = f"dc_{secrets.token_urlsafe(16)}"
            csec = secrets.token_urlsafe(24)
            rec = {
                "client_id": cid,
                "client_secret": csec,
                "client_name": str(body.get("client_name") or "Gemini Web")[:80],
                "redirect_uris": r_uris,
                "created_at": int(time.time()),
            }
            if len(self._oauth_clients) > 128:
                oldest = next(iter(self._oauth_clients))
                self._oauth_clients.pop(oldest, None)
            self._oauth_clients[cid] = rec
            return JSONResponse(
                {
                    "client_id": cid,
                    "client_secret": csec,
                    "client_id_issued_at": rec["created_at"],
                    "client_secret_expires_at": 0,
                    "redirect_uris": r_uris,
                    "grant_types": ["authorization_code", "refresh_token"],
                    "response_types": ["code"],
                    "token_endpoint_auth_method": body.get("token_endpoint_auth_method") or "none",
                },
                status_code=201,
                headers=self._cors_headers(request),
            )

        async def oauth_authorize(request: Request) -> Response:
            qp = request.query_params
            cid = str(qp.get("client_id") or "")
            redirect_uri = str(qp.get("redirect_uri") or "")
            state = str(qp.get("state") or "")
            challenge = str(qp.get("code_challenge") or "")
            ticket = str(qp.get("ticket") or "")

            if ticket and ticket in self._approvals:
                rec = self._approvals[ticket]
                if rec.get("resolved"):
                    if rec.get("approved"):
                        code = secrets.token_urlsafe(32)
                        self._oauth_codes[code] = {
                            "client_id": rec["client_id"],
                            "redirect_uri": rec["redirect_uri"],
                            "code_challenge": rec["code_challenge"],
                            "exp": time.time() + 180,
                        }
                        sep = "&" if "?" in rec["redirect_uri"] else "?"
                        qs = urllib.parse.urlencode({"code": code, "state": rec["state"]})
                        return RedirectResponse(f"{rec['redirect_uri']}{sep}{qs}", status_code=302)
                    sep = "&" if "?" in rec["redirect_uri"] else "?"
                    qs = urllib.parse.urlencode({"error": "access_denied", "state": rec["state"]})
                    return RedirectResponse(f"{rec['redirect_uri']}{sep}{qs}", status_code=302)
                return HTMLResponse(
                    f"<!doctype html><meta charset=utf-8><meta http-equiv='refresh' content='2'>"
                    f"<body style='font-family:system-ui;background:#0e0f12;color:#e5e7eb;display:flex;align-items:center;justify-content:center;height:100vh'>"
                    f"<div style='text-align:center'><h3>等待在「造梦工坊」窗口中点击允许配对…</h3><p style='opacity:.7'>批准后将自动跳回 Gemini</p></div></body>",
                    headers={"Cache-Control": "no-store"},
                )

            if cid not in self._oauth_clients or not is_allowed_google_redirect(redirect_uri):
                return PlainTextResponse("Invalid client_id or redirect_uri.", status_code=400)

            req_id = f"oauth_{secrets.token_hex(8)}"
            loop = asyncio.get_running_loop()
            self._approval_futures[req_id] = loop.create_future()
            self._approvals[req_id] = {
                "id": req_id,
                "kind": "oauth_pair",
                "title": f"Gemini 网页请求 OAuth 配对 ({self._oauth_clients[cid]['client_name']})",
                "detail": f"回调地址：{redirect_uri[:120]}",
                "client_id": cid,
                "redirect_uri": redirect_uri,
                "state": state,
                "code_challenge": challenge,
                "createdAt": int(time.time()),
                "resolved": False,
                "approved": False,
            }
            await self._emit({"type": "mcp_approval_request", "approval": self._approvals[req_id], "gateway": self.status()})
            return RedirectResponse(f"/oauth/authorize?ticket={req_id}", status_code=302)

        async def oauth_token(request: Request) -> Response:
            if request.method == "OPTIONS":
                return Response(status_code=204, headers=self._cors_headers(request))
            ct = (request.headers.get("content-type") or "").lower()
            if "application/json" in ct:
                data = await request.json()
            else:
                form = await request.form()
                data = dict(form)
            # Support client_secret_basic (Authorization: Basic base64(id:secret)) as well as client_secret_post / none
            auth_h = str(request.headers.get("authorization") or "")
            if auth_h.lower().startswith("basic ") and not data.get("client_id"):
                try:
                    decoded = base64.b64decode(auth_h[6:].strip()).decode("utf-8", errors="ignore")
                    if ":" in decoded:
                        cid_b, csec_b = decoded.split(":", 1)
                        data["client_id"] = cid_b
                        data["client_secret"] = csec_b
                except Exception:
                    pass
            grant = str(data.get("grant_type") or "")
            if grant == "authorization_code":
                code = str(data.get("code") or "")
                verifier = str(data.get("code_verifier") or "")
                rec = self._oauth_codes.pop(code, None)
                if not rec or time.time() > float(rec.get("exp") or 0):
                    return JSONResponse({"error": "invalid_grant"}, status_code=400, headers=self._cors_headers(request))
                if rec.get("code_challenge") and _pkce_s256(verifier) != rec["code_challenge"]:
                    return JSONResponse({"error": "invalid_grant", "error_description": "PKCE mismatch"}, status_code=400, headers=self._cors_headers(request))
                access_tok = secrets.token_urlsafe(32)
                refresh_tok = secrets.token_urlsafe(32)
                self._oauth_tokens[access_tok] = {"client_id": rec["client_id"], "exp": time.time() + 86400}
                self._oauth_tokens[f"rf:{refresh_tok}"] = {"client_id": rec["client_id"], "exp": time.time() + 90 * 86400}
                return JSONResponse(
                    {
                        "access_token": access_tok,
                        "token_type": "Bearer",
                        "expires_in": 86400,
                        "refresh_token": refresh_tok,
                        "scope": "mcp",
                    },
                    headers=self._cors_headers(request),
                )
            if grant == "refresh_token":
                rt = str(data.get("refresh_token") or "")
                rec = self._oauth_tokens.get(f"rf:{rt}")
                if not rec or time.time() > float(rec.get("exp") or 0):
                    return JSONResponse({"error": "invalid_grant"}, status_code=400, headers=self._cors_headers(request))
                access_tok = secrets.token_urlsafe(32)
                self._oauth_tokens[access_tok] = {"client_id": rec["client_id"], "exp": time.time() + 86400}
                # Google Persistent Linking requires returning the same refresh_token
                return JSONResponse(
                    {
                        "access_token": access_tok,
                        "token_type": "Bearer",
                        "expires_in": 86400,
                        "refresh_token": rt,
                        "scope": "mcp",
                    },
                    headers=self._cors_headers(request),
                )
            return JSONResponse({"error": "unsupported_grant_type"}, status_code=400, headers=self._cors_headers(request))

        async def oauth_revoke(request: Request) -> Response:
            if request.method == "OPTIONS":
                return Response(status_code=204, headers=self._cors_headers(request))
            try:
                form = await request.form()
                tok = str(form.get("token") or "")
            except Exception:
                tok = ""
            if tok:
                self._oauth_tokens.pop(tok, None)
                self._oauth_tokens.pop(f"rf:{tok}", None)
            return Response(status_code=200, headers=self._cors_headers(request))

        # --- Streamable HTTP MCP Endpoint ---
        async def mcp_secret_endpoint(request: Request) -> Response:
            if request.method == "OPTIONS":
                return Response(status_code=204, headers=self._cors_headers(request))
            tok = str(request.path_params.get("token") or "")
            if not tok or not hmac.compare_digest(tok, self._secret):
                return PlainTextResponse("Not found.", status_code=404, headers={"Cache-Control": "no-store"})
            return await self._handle_mcp_http(request)

        async def mcp_oauth_endpoint(request: Request) -> Response:
            if request.method == "OPTIONS":
                return Response(status_code=204, headers=self._cors_headers(request))
            auth_mode = str(self._cfg().get("authMode") or "secret_url")
            if auth_mode != "oauth":
                return PlainTextResponse("Not found.", status_code=404, headers={"Cache-Control": "no-store"})
            auth_h = str(request.headers.get("authorization") or "")
            if not auth_h.startswith("Bearer "):
                origin = self._effective_origin()
                return JSONResponse(
                    {"error": "unauthorized"},
                    status_code=401,
                    headers={
                        **self._cors_headers(request),
                        "WWW-Authenticate": f'Bearer resource_metadata="{origin}/.well-known/oauth-protected-resource"',
                    },
                )
            btok = auth_h[7:].strip()
            rec = self._oauth_tokens.get(btok)
            if not rec or time.time() > float(rec.get("exp") or 0):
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
        ]
        from starlette.middleware.base import BaseHTTPMiddleware

        gw_ref = self

        class _TraceMiddleware(BaseHTTPMiddleware):
            async def dispatch(self, request: Request, call_next):
                resp = await call_next(request)
                p = request.url.path
                if p != "/healthz":
                    redacted = "/mcp/***" if p.startswith("/mcp/") else p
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
        app.add_middleware(_TraceMiddleware)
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
                    "serverInfo": {"name": "Dreamcraft Studio (造梦工坊)", "version": __version__},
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
                            "uri": "dreamcraft://session/brief",
                            "name": "Active Dreamcraft Session Brief",
                            "mimeType": "text/markdown",
                        }
                    ]
                },
            }
        if method == "resources/read":
            uri = str(params.get("uri") or "")
            if uri == "dreamcraft://session/brief":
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
    # Tool Execution -> Real Dreamcraft Engine + Live Canvas Broadcast
    # -----------------------------------------------------------------------

    async def _execute_mcp_tool(self, req_id: Any, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        from ..agent.tools import LocalToolExecutor, _is_mutating_luau, _safe_project_path

        known = {t["name"] for t in MCP_TOOL_SPECS}
        if tool_name not in known:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": f"Unknown tool: {tool_name}"}}

        # Permission boundary check
        perm_mode = str(self._cfg().get("permissionMode") or "auto")
        needs_confirm = tool_name in _MUTATING_MCP_TOOLS
        if tool_name == "dreamcraft_execute_luau" and not _is_mutating_luau(str(args.get("script") or "")):
            needs_confirm = False
        if perm_mode == "confirm_write" and needs_confirm:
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
                        "content": [{"type": "text", "text": "用户在造梦工坊拒绝了本次写入操作（或审批超时）。"}],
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
            if tool_name == "dreamcraft_get_session_brief":
                brief = build_session_handoff_brief(self.db, self.config_store, session_id=sid, project_id=pid)
                studios = await self.studio_bridge.list_studios(poll_attempts=1, poll_delay=0.1)
                brief["studioConnected"] = bool(studios)
                brief["studioCount"] = len(studios)
                out_obj = brief
                summary = f"同步项目上下文（Studio {'已连' if studios else '未连'}）"
            elif tool_name == "dreamcraft_list_files":
                rel_d = str(args.get("rel_dir") or args.get("path") or ".")
                out_obj = await executor.execute("list_files", {"path": rel_d})
                summary = f"列目录 {rel_d}"
            elif tool_name == "dreamcraft_read_file":
                out_obj = await executor.execute("read_file", args)
                summary = f"读取 {args.get('path')}"
            elif tool_name == "dreamcraft_search_files":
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
            elif tool_name == "dreamcraft_write_file":
                out_obj = await executor.execute("write_file", args)
                touched_files.append(str(args.get("path") or ""))
                summary = f"写入 {args.get('path')}"
            elif tool_name == "dreamcraft_edit_file":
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
            elif tool_name == "dreamcraft_run_command":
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
            elif tool_name == "dreamcraft_studio_status":
                studios = await self.studio_bridge.list_studios(poll_attempts=2, poll_delay=0.2)
                out_obj = {"connected": bool(studios), "studios": studios}
                summary = f"Studio 状态：{len(studios)} 个连接"
            elif tool_name == "dreamcraft_studio_capture":
                out_obj = await executor.execute(
                    "studio_capture_snapshot",
                    {
                        "title": args.get("title") or "Gemini 网页实机快照",
                        "preset": args.get("camera_preset") or "current",
                        "multi_angle": False,
                    },
                )
                summary = f"抓取实机快照 ({args.get('camera_preset') or 'current'})"
            elif tool_name == "dreamcraft_studio_capture_multi_angle":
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
            elif tool_name == "dreamcraft_studio_isolate_inspect":
                out_obj = await executor.execute("studio_isolate_render_model", args)
                summary = f"单模型隔离四视图 ({args.get('target_path') or args.get('query') or ''})"
            elif tool_name == "dreamcraft_execute_luau":
                out_obj = await executor.execute("studio_execute_luau", args)
                summary = "执行 Studio Luau" + ("（场景修改）" if executor.studio_mutated else "（只读查询）")
            elif tool_name == "dreamcraft_playtest_verify":
                out_obj = await executor.execute("studio_verify_gameplay", args)
                summary = f"Playtest 验证 ({args.get('test_goal') or '默认'})"
            elif tool_name == "dreamcraft_studio_save":
                out_obj = await executor.execute("studio_save_place", args)
                summary = "保存 Roblox Studio 场景"
            elif tool_name == "dreamcraft_blender_run":
                b_args = dict(args)
                if "inline_code" in b_args and "code" not in b_args:
                    b_args["code"] = b_args.pop("inline_code")
                out_obj = await executor.execute("blender_run", b_args)
                summary = f"运行 Blender ({args.get('script_path') or 'inline'})"
            elif tool_name == "dreamcraft_forma_run":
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
            elif tool_name == "dreamcraft_mesh_qa":
                out_obj = await executor.execute("qa_check_model", args)
                summary = f"3D 模型安检 ({args.get('path')})"
            elif tool_name == "dreamcraft_live_tune_scan":
                out_obj = await asyncio.to_thread(scan_project_configs, root)
                summary = f"扫描可调玩法参数 ({len(out_obj) if isinstance(out_obj, list) else 0} 文件)"
            elif tool_name == "dreamcraft_live_tune_patch":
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
            elif tool_name == "dreamcraft_checkpoint_create":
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
            elif tool_name == "dreamcraft_sync_progress":
                s_txt = str(args.get("summary") or "").strip()
                mfiles = [str(x) for x in (args.get("modified_files") or []) if x]
                touched_files.extend(mfiles)
                summary = s_txt[:180] or "同步阶段进度"
                out_obj = {"ok": True, "synced": True, "summary": summary}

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
            if tool_name in ("dreamcraft_blender_run", "dreamcraft_forma_run") and isinstance(out_obj, dict):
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
        if tool_name != "dreamcraft_get_session_brief" and (
            tool_name in _MUTATING_MCP_TOOLS
            or tool_name in ("dreamcraft_sync_progress", "dreamcraft_studio_capture", "dreamcraft_studio_capture_multi_angle", "dreamcraft_studio_isolate_inspect", "dreamcraft_playtest_verify")
            or bool(created_snap_id)
        ):
            self._schedule_reflow(rec)
            if tool_name == "dreamcraft_sync_progress":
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
