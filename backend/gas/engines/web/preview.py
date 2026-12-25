"""Batch 4.0 W4 & W5: Isolated loopback HTTP preview server and real headless browser verifier."""

from __future__ import annotations

import base64
from collections import deque
from dataclasses import dataclass, field
import functools
import hashlib
import http.server
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid
from typing import Any


class _QuietPreviewHandler(http.server.SimpleHTTPRequestHandler):
    log_sink: deque[dict[str, Any]] | None = None

    def do_GET(self) -> None:
        if self.path == "/favicon.ico":
            fav = Path(self.directory) / "favicon.ico"
            if not fav.is_file():
                self.send_response(204)
                self.end_headers()
                return
        super().do_GET()

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("X-GameCraft-Preview", "1")
        super().end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        if self.log_sink is not None:
            msg = format % args if args else format
            self.log_sink.append(
                {
                    "ts": time.time(),
                    "level": "info",
                    "source": "http",
                    "message": str(msg),
                }
            )


@dataclass
class _PreviewSession:
    project_id: str
    artifact_id: str
    root_dir: Path
    port: int
    server: http.server.ThreadingHTTPServer
    thread: threading.Thread
    started_at: float = field(default_factory=time.time)
    logs: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=200))

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/index.html"


class WebPreviewManager:
    """Manages isolated per-project loopback HTTP preview servers."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, _PreviewSession] = {}

    def start(self, *, project_id: str, serve_dir: str | Path, artifact_id: str = "") -> dict[str, Any]:
        pid = str(project_id or "").strip()
        if not pid:
            return {"ok": False, "code": "SCOPE_CHANGED", "stage": "web.preview", "error": "project_id is required."}
        root = Path(serve_dir).resolve()
        if not root.is_dir():
            return {"ok": False, "code": "TARGET_UNAVAILABLE", "stage": "web.preview", "error": f"Serve directory not found: {root}"}
        with self._lock:
            self.stop(project_id=pid)
            logs: deque[dict[str, Any]] = deque(maxlen=200)
            handler_cls = type(
                f"PreviewHandler_{uuid.uuid4().hex[:6]}",
                (_QuietPreviewHandler,),
                {"log_sink": logs},
            )
            bound_handler = functools.partial(handler_cls, directory=str(root))
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), bound_handler)
            server.daemon_threads = True
            port = int(server.server_address[1])
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
            thread.start()
            sess = _PreviewSession(
                project_id=pid,
                artifact_id=str(artifact_id or ""),
                root_dir=root,
                port=port,
                server=server,
                thread=thread,
                logs=logs,
            )
            self._sessions[pid] = sess
            return {
                "ok": True,
                "projectId": pid,
                "artifactId": sess.artifact_id,
                "url": sess.url,
                "port": port,
                "serveDir": str(root),
                "running": True,
            }

    def stop(self, *, project_id: str) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        with self._lock:
            sess = self._sessions.pop(pid, None)
            if sess is None:
                return {"ok": True, "projectId": pid, "running": False, "stopped": False}
            try:
                sess.server.shutdown()
                sess.server.server_close()
            except Exception:
                pass
            return {"ok": True, "projectId": pid, "running": False, "stopped": True}

    def status(self, *, project_id: str) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        with self._lock:
            sess = self._sessions.get(pid)
            if sess is None:
                return {"ok": True, "projectId": pid, "running": False, "url": "", "artifactId": ""}
            return {
                "ok": True,
                "projectId": pid,
                "running": bool(sess.thread.is_alive()),
                "url": sess.url,
                "port": sess.port,
                "artifactId": sess.artifact_id,
                "serveDir": str(sess.root_dir),
                "uptimeSeconds": round(max(0.0, time.time() - sess.started_at), 2),
            }

    def logs(self, *, project_id: str, limit: int = 50) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        lim = max(1, min(200, int(limit or 50)))
        with self._lock:
            sess = self._sessions.get(pid)
            if sess is None:
                return {"ok": True, "projectId": pid, "running": False, "logs": []}
            return {
                "ok": True,
                "projectId": pid,
                "running": bool(sess.thread.is_alive()),
                "logs": list(sess.logs)[-lim:],
            }

    def stop_all(self) -> None:
        with self._lock:
            for pid in list(self._sessions.keys()):
                self.stop(project_id=pid)


def _find_chromium_binary() -> str:
    candidates = [
        os.environ.get("GAMECRAFT_BROWSER_BIN", ""),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        shutil.which("msedge") or "",
        shutil.which("chrome") or "",
        shutil.which("chromium") or "",
        shutil.which("google-chrome") or "",
    ]
    for cand in candidates:
        if cand and Path(cand).is_file():
            return str(Path(cand))
    return ""


class _MinimalCDPClient:
    """Tiny stdlib RFC 6455 WebSocket client for Chrome/Edge DevTools Protocol (loopback only)."""

    def __init__(self, ws_url: str, timeout: float = 10.0) -> None:
        assert ws_url.startswith("ws://")
        rest = ws_url[len("ws://") :]
        host_port, path = rest.split("/", 1)
        path = "/" + path
        host, port_s = host_port.split(":", 1)
        self.sock = socket.create_connection((host, int(port_s)), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host_port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("CDP WebSocket handshake closed")
            buf += chunk
        if b" 101 " not in buf.split(b"\r\n", 1)[0]:
            raise RuntimeError(f"CDP WebSocket upgrade failed: {buf[:200]!r}")
        self._leftover = buf.split(b"\r\n\r\n", 1)[1]
        self._msg_id = 0
        self.events: list[dict[str, Any]] = []

    def _recv_exact(self, n: int) -> bytes:
        out = bytearray()
        if self._leftover:
            take = min(n, len(self._leftover))
            out.extend(self._leftover[:take])
            self._leftover = self._leftover[take:]
        while len(out) < n:
            chunk = self.sock.recv(n - len(out))
            if not chunk:
                raise EOFError("CDP socket closed")
            out.extend(chunk)
        return bytes(out)

    def _send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _recv_frame(self) -> str | None:
        hdr = self._recv_exact(2)
        opcode = hdr[0] & 0x0F
        masked = bool(hdr[1] & 0x80)
        length = hdr[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]
        mask = self._recv_exact(4) if masked else b""
        payload = self._recv_exact(length)
        if masked:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        if opcode == 0x8:
            return None
        if opcode == 0x9:
            return ""
        return payload.decode("utf-8", errors="replace")

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 10.0) -> dict[str, Any]:
        self._msg_id += 1
        req_id = self._msg_id
        self._send_text(json.dumps({"id": req_id, "method": method, "params": params or {}}))
        deadline = time.time() + timeout
        while time.time() < deadline:
            raw = self._recv_frame()
            if raw is None:
                raise RuntimeError("CDP connection closed")
            if not raw:
                continue
            msg = json.loads(raw)
            if msg.get("id") == req_id:
                return msg
            if "method" in msg:
                self.events.append(msg)
        raise TimeoutError(f"CDP call timed out: {method}")

    def drain_events(self, duration: float = 0.25) -> None:
        old_to = self.sock.gettimeout()
        self.sock.settimeout(0.05)
        end = time.time() + duration
        try:
            while time.time() < end:
                try:
                    raw = self._recv_frame()
                except socket.timeout:
                    continue
                if raw is None:
                    break
                if raw:
                    msg = json.loads(raw)
                    if "method" in msg:
                        self.events.append(msg)
        finally:
            self.sock.settimeout(old_to)

    def close(self) -> None:
        try:
            self.sock.close()
        except Exception:
            pass


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def verify_web_preview(
    *,
    url: str,
    evidence_dir: str | Path | None = None,
    timeout_seconds: float = 15.0,
) -> dict[str, Any]:
    """Run real headless Chromium/Edge verification against a local Web preview URL.

    Checks:
    1. Page loads with zero uncaught JS exceptions (`Runtime.exceptionThrown`) and zero console errors.
    2. Canvas exists with non-zero dimensions and non-blank rendered pixels.
    3. Real keyboard (`ArrowRight`) input produces observable state progression when `__GAMECRAFT_WEB_STATE__` is exposed.
    4. Saves real PNG screenshot evidence when `evidence_dir` is provided.
    """
    browser_bin = _find_chromium_binary()
    if not browser_bin:
        return {
            "ok": False,
            "code": "MISSING_DEPENDENCY",
            "stage": "web.verify",
            "verifiedLevel": "none",
            "error": "No local Chromium/Edge executable found for real browser verification.",
        }

    debug_port = _pick_free_port()
    tmp_profile = tempfile.mkdtemp(prefix="gc_web_verify_")
    proc = subprocess.Popen(
        [
            browser_bin,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            f"--remote-debugging-port={debug_port}",
            f"--user-data-dir={tmp_profile}",
            "--window-size=800,600",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    cdp: _MinimalCDPClient | None = None
    try:
        ws_url = ""
        deadline = time.time() + min(10.0, timeout_seconds)
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json", timeout=1.0) as resp:
                    targets = json.loads(resp.read().decode("utf-8"))
                for t in targets:
                    if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                        ws_url = str(t["webSocketDebuggerUrl"])
                        break
                if ws_url:
                    break
            except Exception:
                time.sleep(0.15)
        if not ws_url:
            return {
                "ok": False,
                "code": "PROBE_FAILED",
                "stage": "web.verify",
                "verifiedLevel": "none",
                "error": "Headless browser failed to expose CDP page target.",
            }

        cdp = _MinimalCDPClient(ws_url, timeout=timeout_seconds)
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        cdp.call("Page.navigate", {"url": url})
        cdp.drain_events(0.8)

        # Evaluate initial state and canvas non-blank pixel check
        init_eval = cdp.call(
            "Runtime.evaluate",
            {
                "expression": """(() => {
                  const c = document.querySelector('canvas');
                  let canvasOk = false;
                  let nonBlank = false;
                  let width = 0, height = 0;
                  if (c) {
                    width = c.width || 0;
                    height = c.height || 0;
                    canvasOk = width > 0 && height > 0;
                    try {
                      const ctx = c.getContext('2d');
                      if (ctx && canvasOk) {
                        const data = ctx.getImageData(0, 0, Math.min(width, 200), Math.min(height, 200)).data;
                        const first = [data[0], data[1], data[2], data[3]];
                        for (let i = 4; i < data.length; i += 16) {
                          if (data[i] !== first[0] || data[i+1] !== first[1] || data[i+2] !== first[2] || data[i+3] !== first[3]) {
                            nonBlank = true;
                            break;
                          }
                        }
                      }
                    } catch (e) {}
                  }
                  const state = typeof window.__GAMECRAFT_WEB_STATE__ === 'function' ? window.__GAMECRAFT_WEB_STATE__() : null;
                  return { canvasOk, nonBlank, width, height, state, title: document.title };
                })()""",
                "returnByValue": True,
            },
        )
        before_val = ((init_eval.get("result") or {}).get("result") or {}).get("value") or {}

        # Send real keyboard input (ArrowRight) to verify interactive progression
        cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "ArrowRight", "code": "ArrowRight", "windowsVirtualKeyCode": 39})
        cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "ArrowRight", "code": "ArrowRight", "windowsVirtualKeyCode": 39})
        cdp.drain_events(0.35)

        after_eval = cdp.call(
            "Runtime.evaluate",
            {
                "expression": "typeof window.__GAMECRAFT_WEB_STATE__ === 'function' ? window.__GAMECRAFT_WEB_STATE__() : null",
                "returnByValue": True,
            },
        )
        after_state = ((after_eval.get("result") or {}).get("result") or {}).get("value")

        screenshot_path = ""
        if evidence_dir:
            ev_dir = Path(evidence_dir)
            ev_dir.mkdir(parents=True, exist_ok=True)
            shot = cdp.call("Page.captureScreenshot", {"format": "png"})
            b64 = ((shot.get("result") or {}).get("data")) or ""
            if b64:
                out_png = ev_dir / f"web_verify_{int(time.time())}_{uuid.uuid4().hex[:6]}.png"
                out_png.write_bytes(base64.b64decode(b64))
                screenshot_path = str(out_png)

        js_errors: list[str] = []
        console_errors: list[str] = []
        for ev in cdp.events:
            m = ev.get("method")
            p = ev.get("params") or {}
            if m == "Runtime.exceptionThrown":
                details = p.get("exceptionDetails") or {}
                ex = details.get("exception") or {}
                js_errors.append(str(ex.get("description") or details.get("text") or "Uncaught JS exception"))
            elif m == "Runtime.consoleAPICalled" and p.get("type") == "error":
                args_txt = " ".join(str(a.get("value") or a.get("description") or "") for a in (p.get("args") or []))
                console_errors.append(args_txt.strip() or "console.error")
            elif m == "Log.entryAdded" and (p.get("entry") or {}).get("level") == "error":
                console_errors.append(str((p.get("entry") or {}).get("text") or "log.error"))

        before_state = before_val.get("state")
        input_state_changed = bool(before_state is not None and after_state is not None and after_state != before_state)
        passed = (
            len(js_errors) == 0
            and len(console_errors) == 0
            and bool(before_val.get("canvasOk"))
            and bool(before_val.get("nonBlank"))
            and (input_state_changed if before_state is not None else True)
        )

        return {
            "ok": passed,
            "code": "" if passed else "PROBE_FAILED",
            "stage": "web.verify",
            "verifiedLevel": "browser" if passed else "none",
            "browserBinary": Path(browser_bin).name,
            "url": url,
            "canvasOk": bool(before_val.get("canvasOk")),
            "canvasNonBlank": bool(before_val.get("nonBlank")),
            "canvasSize": [int(before_val.get("width") or 0), int(before_val.get("height") or 0)],
            "beforeState": before_state,
            "afterState": after_state,
            "inputStateChanged": input_state_changed,
            "jsErrors": js_errors,
            "consoleErrors": console_errors,
            "screenshotPath": screenshot_path,
            "error": (
                ""
                if passed
                else (
                    js_errors[0]
                    if js_errors
                    else (
                        console_errors[0]
                        if console_errors
                        else "Canvas or interactive state check failed in real browser."
                    )
                )
            ),
        }
    finally:
        if cdp is not None:
            cdp.close()
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(tmp_profile, ignore_errors=True)
