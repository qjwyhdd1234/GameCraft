"""Batch 4.0 W4 & W5: Isolated user preview server, ephemeral AI verify server, and honest headless browser verifier."""

from __future__ import annotations

import base64
from collections import deque
from dataclasses import dataclass, field
import functools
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


_TEMPORAL_KEYS: frozenset[str] = frozenset(
    {
        "tick",
        "ticks",
        "time",
        "now",
        "elapsed",
        "elapsedms",
        "frame",
        "frames",
        "dt",
        "dtms",
        "timestamp",
        "uptime",
    }
)


from urllib.parse import unquote, urlsplit


_LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
_PREVIEW_CSP = (
    "default-src 'self' data: blob:; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; "
    "frame-ancestors " + " ".join(f"http://{h}:*" for h in _LOOPBACK_HOSTS) + ";"
)

_PREVIEW_BRIDGE_JS = r"""(() => {
  if (window.__GC_PREVIEW_BRIDGE_INSTALLED__) return;
  window.__GC_PREVIEW_BRIDGE_INSTALLED__ = true;
  const meta = (window.__GC_PREVIEW_META__ && typeof window.__GC_PREVIEW_META__ === "object")
    ? window.__GC_PREVIEW_META__
    : {};
  const boundProjectId = String(meta.projectId || "");
  const boundArtifactId = String(meta.artifactId || "");
  const boundLifecycleGen = Number(meta.lifecycleGen || 0);
  const params = new URLSearchParams(window.location.search || "");
  const token = params.get("_g") || "";
  const heldKeys = new Map();
  const TEMPORAL = new Set(["tick","ticks","time","now","elapsed","elapsedms","frame","frames","dt","dtms","timestamp","uptime"]);
  let errorCount = 0;
  let rafCount = 0;
  let loadedSent = false;
  let inputSeq = 0;
  let lastInputAt = 0;
  let lastEmittedSeq = 0;
  let passiveKeys = new Set();
  let idleBaselineSnap = null;
  let idleMonitorId = null;
  let probeCanvas = null;
  let probeCtx = null;

  const post = (event, extra) => {
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage(
          Object.assign({ type: "gc_preview_event", token, event, ts: Date.now() }, extra || {}),
          "*"
        );
      }
    } catch (_) {}
  };

  const flattenState = (obj, prefix, out) => {
    if (!obj || typeof obj !== "object") return out;
    for (const k of Object.keys(obj)) {
      const full = prefix ? (prefix + "." + k) : k;
      const v = obj[k];
      if (v && typeof v === "object" && !Array.isArray(v)) {
        flattenState(v, full, out);
      } else {
        out[full] = v;
      }
    }
    return out;
  };

  const readNodeScalar = (el) => {
    if (!el) return "";
    const tag = String(el.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select" || tag === "progress" || tag === "meter" || tag === "output") {
      return String(el.value != null ? el.value : (el.textContent || "")).trim().slice(0, 120);
    }
    if (el.namespaceURI === "http://www.w3.org/2000/svg") {
      const attrs = ["cx","cy","x","y","r","width","height","d","points","transform"];
      const parts = [];
      for (const a of attrs) {
        const av = el.getAttribute(a);
        if (av !== null && av !== "") parts.push(a + "=" + av);
      }
      const txt = String(el.textContent || "").trim().slice(0, 80);
      if (txt) parts.push("text=" + txt);
      return parts.join(";").slice(0, 160);
    }
    return String(el.textContent || "").trim().slice(0, 120);
  };

  const sampleCanvasHash = () => {
    try {
      const c = document.querySelector("canvas");
      if (!c || c.hidden) return "";
      const cs = window.getComputedStyle ? window.getComputedStyle(c) : null;
      if (cs && (cs.display === "none" || cs.visibility === "hidden" || Number(cs.opacity) === 0)) return "";
      const w = Math.min(Number(c.width || 0), 160);
      const h = Math.min(Number(c.height || 0), 160);
      if (w <= 0 || h <= 0) return "";
      // Never reserve the game's context type while observing a delayed renderer.
      if (!probeCanvas) {
        probeCanvas = document.createElement("canvas");
      }
      if (probeCanvas.width !== w) probeCanvas.width = w;
      if (probeCanvas.height !== h) probeCanvas.height = h;
      if (!probeCtx) probeCtx = probeCanvas.getContext("2d");
      if (!probeCtx) return "";
      probeCtx.clearRect(0, 0, w, h);
      probeCtx.drawImage(c, 0, 0, w, h, 0, 0, w, h);
      const data = probeCtx.getImageData(0, 0, w, h).data;
      let hash = 2166136261 >>> 0;
      const step = Math.max(16, Math.floor(data.length / 256) * 4);
      for (let i = 0; i < data.length; i += step) {
        hash ^= data[i]; hash = Math.imul(hash, 16777619) >>> 0;
        hash ^= data[i + 1]; hash = Math.imul(hash, 16777619) >>> 0;
        hash ^= data[i + 2]; hash = Math.imul(hash, 16777619) >>> 0;
      }
      return String(hash);
    } catch (_) {
      return "";
    }
  };

  const captureSnapshot = () => {
    const dom = {};
    try {
      const nodes = document.querySelectorAll('[id], output, [role="status"], [aria-live], [data-state], input, progress, meter, svg circle, svg rect, svg path, svg polygon');
      let count = 0;
      for (const el of nodes) {
        if (count >= 48) break;
        const key = el.id ? ("#" + el.id) : (el.getAttribute("data-state") ? ('[data-state="' + el.getAttribute("data-state") + '"]') : (String(el.tagName || "").toLowerCase() + ":" + count));
        if (!(key in dom)) {
          dom[key] = readNodeScalar(el);
          count += 1;
        }
      }
    } catch (_) {}
    let state = {};
    try {
      if (typeof window.__GAMECRAFT_WEB_STATE__ === "function") {
        flattenState(window.__GAMECRAFT_WEB_STATE__(), "", state);
      }
    } catch (_) {}
    return { dom, state, canvas: sampleCanvasHash() };
  };

  const recordIdleDrift = (a, b) => {
    if (!a || !b) return;
    for (const k of new Set([...Object.keys(a.dom), ...Object.keys(b.dom)])) {
      if (a.dom[k] !== b.dom[k]) passiveKeys.add("dom:" + k);
    }
    for (const k of new Set([...Object.keys(a.state), ...Object.keys(b.state)])) {
      if (a.state[k] !== b.state[k]) passiveKeys.add("state:" + k);
    }
    if (a.canvas && b.canvas && a.canvas !== b.canvas) {
      passiveKeys.add("canvas:main");
    }
  };

  const findBoundEvidence = (before, after, seq, inputKind) => {
    if (!before || !after || errorCount > 0 || !boundProjectId || !boundArtifactId || boundLifecycleGen <= 0) return null;
    for (const k of Object.keys(after.dom)) {
      if (passiveKeys.has("dom:" + k)) continue;
      if (k in before.dom && before.dom[k] !== after.dom[k]) {
        const isSvg = String(after.dom[k] || "").includes("=");
        return {
          projectId: boundProjectId,
          artifactId: boundArtifactId,
          lifecycleGen: boundLifecycleGen,
          inputSeq: seq,
          inputKind,
          kind: isSvg ? "svg" : "dom",
          target: k,
          before: String(before.dom[k]).slice(0, 80),
          after: String(after.dom[k]).slice(0, 80),
        };
      }
    }
    for (const k of Object.keys(after.state)) {
      const leaf = k.split(".").pop().toLowerCase();
      if (TEMPORAL.has(leaf) || passiveKeys.has("state:" + k)) continue;
      if (k in before.state && before.state[k] !== after.state[k]) {
        return {
          projectId: boundProjectId,
          artifactId: boundArtifactId,
          lifecycleGen: boundLifecycleGen,
          inputSeq: seq,
          inputKind,
          kind: "state_hook",
          target: k,
          before: String(before.state[k]).slice(0, 80),
          after: String(after.state[k]).slice(0, 80),
        };
      }
    }
    if (before.canvas && after.canvas && before.canvas !== after.canvas && !passiveKeys.has("canvas:main")) {
      return {
        projectId: boundProjectId,
        artifactId: boundArtifactId,
        lifecycleGen: boundLifecycleGen,
        inputSeq: seq,
        inputKind,
        kind: "canvas",
        target: "canvas:main",
        before: before.canvas,
        after: after.canvas,
      };
    }
    return null;
  };

  const scheduleInputObservation = (seq, inputKind, beforeSnap) => {
    if (errorCount > 0) return;
    let emittedForSeq = false;
    const check = () => {
      if (emittedForSeq || errorCount > 0 || seq < lastEmittedSeq) return;
      const afterSnap = captureSnapshot();
      const evd = findBoundEvidence(beforeSnap, afterSnap, seq, inputKind);
      if (evd) {
        emittedForSeq = true;
        lastEmittedSeq = seq;
        post("app_changed", { evidence: evd });
      }
    };
    window.setTimeout(check, 20);
    window.setTimeout(check, 70);
    window.setTimeout(check, 180);
  };

  const sampleIdleDrift = (currentSnap) => {
    const snap = currentSnap || captureSnapshot();
    if (idleBaselineSnap) {
      recordIdleDrift(idleBaselineSnap, snap);
    }
    idleBaselineSnap = snap;
    return snap;
  };

  const releaseAllKeys = () => {
    try {
      if (document.pointerLockElement && document.exitPointerLock) {
        document.exitPointerLock();
      }
    } catch (_) {}
    const entries = Array.from(heldKeys.values());
    heldKeys.clear();
    for (const info of entries) {
      try {
        window.dispatchEvent(
          new KeyboardEvent("keyup", {
            key: info.key,
            code: info.code,
            keyCode: info.keyCode,
            which: info.keyCode,
            bubbles: true,
            cancelable: true,
          })
        );
      } catch (_) {}
    }
  };

  window.addEventListener(
    "error",
    (ev) => {
      errorCount += 1;
      const target = ev && ev.target;
      if (target && target !== window && target.tagName) {
        const src = target.src || target.href || "";
        post("resource_error", {
          tag: String(target.tagName || ""),
          src: String(src),
          message: `Failed to load <${String(target.tagName).toLowerCase()}> ${src}`.trim(),
        });
        return;
      }
      post("runtime_error", {
        message: String((ev && ev.message) || "Uncaught runtime error"),
        filename: String((ev && ev.filename) || ""),
        lineno: Number((ev && ev.lineno) || 0),
      });
    },
    true
  );

  window.addEventListener("unhandledrejection", (ev) => {
    errorCount += 1;
    const reason = ev && ev.reason;
    post("runtime_error", {
      message: String((reason && (reason.message || reason)) || "Unhandled promise rejection"),
    });
  });

  const noteUntrustedEvent = () => {
    lastInputAt = Date.now();
    window.setTimeout(() => {
      idleBaselineSnap = captureSnapshot();
    }, 30);
  };

  window.addEventListener(
    "keydown",
    (ev) => {
      if (!ev.isTrusted) {
        noteUntrustedEvent();
        return;
      }
      if (ev.key === "Escape") {
        ev.preventDefault();
        ev.stopPropagation();
        releaseAllKeys();
        try { window.blur(); } catch (_) {}
        post("escape_pressed", {});
        return;
      }
      heldKeys.set(ev.code || ev.key, {
        key: ev.key,
        code: ev.code || "",
        keyCode: ev.keyCode || 0,
      });
      const now = Date.now();
      const beforeSnap = captureSnapshot();
      if (idleBaselineSnap && (inputSeq === 0 || (now - lastInputAt) >= 300)) {
        recordIdleDrift(idleBaselineSnap, beforeSnap);
      }
      idleBaselineSnap = beforeSnap;
      lastInputAt = now;
      inputSeq += 1;
      const seq = inputSeq;
      post("key_down", { code: ev.code || "", inputSeq: seq });
      scheduleInputObservation(seq, "key_down", beforeSnap);
    },
    true
  );

  window.addEventListener(
    "keyup",
    (ev) => {
      heldKeys.delete(ev.code || ev.key);
      if (!ev.isTrusted || ev.key === "Escape") return;
      const now = Date.now();
      const beforeSnap = captureSnapshot();
      if (idleBaselineSnap && (now - lastInputAt) >= 300) {
        recordIdleDrift(idleBaselineSnap, beforeSnap);
      }
      idleBaselineSnap = beforeSnap;
      lastInputAt = now;
      inputSeq += 1;
      const seq = inputSeq;
      post("key_up", { code: ev.code || "", inputSeq: seq });
      scheduleInputObservation(seq, "key_up", beforeSnap);
    },
    true
  );

  window.addEventListener("blur", () => {
    releaseAllKeys();
    post("iframe_blur", {});
  });

  window.addEventListener("pointerdown", (ev) => {
    if (!ev.isTrusted) {
      noteUntrustedEvent();
      return;
    }
    const now = Date.now();
    const beforeSnap = captureSnapshot();
    if (idleBaselineSnap && (inputSeq === 0 || (now - lastInputAt) >= 300)) {
      recordIdleDrift(idleBaselineSnap, beforeSnap);
    }
    idleBaselineSnap = beforeSnap;
    lastInputAt = now;
    inputSeq += 1;
    const seq = inputSeq;
    post("pointer_down", { inputSeq: seq });
    scheduleInputObservation(seq, "pointer_down", beforeSnap);
  }, true);

  window.addEventListener("message", (ev) => {
    const data = ev && ev.data;
    if (!data || data.type !== "gc_preview_cmd") return;
    if (token && data.token && data.token !== token) return;
    if (data.cmd === "release_keys") {
      releaseAllKeys();
    } else if (data.cmd === "focus") {
      try {
        window.focus();
        const c = document.querySelector("canvas");
        if (c && typeof c.focus === "function") c.focus();
      } catch (_) {}
    }
  });

  const emitLoaded = () => {
    if (loadedSent) return;
    loadedSent = true;
    idleBaselineSnap = captureSnapshot();
    if (!idleMonitorId) {
      idleMonitorId = window.setInterval(() => {
        if (errorCount > 0) return;
        const now = Date.now();
        if (inputSeq === 0 || (now - lastInputAt) >= 350) {
          sampleIdleDrift(null);
        }
      }, 250);
    }
    const canvas = document.querySelector("canvas");
    post("loaded", {
      errorCount,
      hasCanvas: Boolean(canvas),
      canvasWidth: canvas ? Number(canvas.width || 0) : 0,
      canvasHeight: canvas ? Number(canvas.height || 0) : 0,
      title: String(document.title || ""),
    });
    const probeRaf = () => {
      rafCount += 1;
      if (rafCount === 2) {
        post("raf_ready", { errorCount, hasCanvas: Boolean(document.querySelector("canvas")) });
        return;
      }
      if (rafCount < 2) window.requestAnimationFrame(probeRaf);
    };
    window.requestAnimationFrame(probeRaf);
  };

  if (document.readyState === "complete") {
    window.setTimeout(emitLoaded, 20);
  } else {
    window.addEventListener("load", () => window.setTimeout(emitLoaded, 20), { once: true });
  }
})();
""".encode("utf-8")


class _QuietPreviewHandler(http.server.SimpleHTTPRequestHandler):
    log_sink: deque[dict[str, Any]] | None = None
    inject_preview_bridge: bool = False
    bridge_meta: dict[str, Any] | None = None

    def _bridge_payload(self) -> bytes:
        meta_obj = self.bridge_meta if isinstance(self.bridge_meta, dict) else {}
        prefix = f"window.__GC_PREVIEW_META__={json.dumps(meta_obj, ensure_ascii=False)};\n".encode("utf-8")
        return prefix + _PREVIEW_BRIDGE_JS

    def _is_forbidden_path(self) -> bool:
        raw_path = urlsplit(self.path).path
        if raw_path == "/__gc_preview_bridge.js":
            return False
        decoded = unquote(raw_path).replace("\\", "/")
        parts = [p for p in decoded.split("/") if p]
        for seg in parts:
            if seg == ".." or seg.startswith("."):
                return True
        try:
            root = Path(self.directory).resolve()
            rel = "/".join(parts)
            target = (root / rel).resolve() if rel else root
            if target != root and root not in target.parents:
                return True
        except Exception:
            return True
        return False

    def do_HEAD(self) -> None:
        if self._is_forbidden_path():
            self.send_error(403, "Forbidden")
            return
        if urlsplit(self.path).path == "/__gc_preview_bridge.js" and self.inject_preview_bridge:
            bridge_bytes = self._bridge_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(bridge_bytes)))
            self.end_headers()
            return
        super().do_HEAD()

    def do_GET(self) -> None:
        if self._is_forbidden_path():
            self.send_error(403, "Forbidden")
            return
        req_path = urlsplit(self.path).path
        if req_path == "/__gc_preview_bridge.js" and self.inject_preview_bridge:
            bridge_bytes = self._bridge_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(bridge_bytes)))
            self.end_headers()
            self.wfile.write(bridge_bytes)
            return
        if req_path == "/favicon.ico":
            fav = Path(self.directory) / "favicon.ico"
            if not fav.is_file():
                self.send_response(204)
                self.end_headers()
                return
        if self.inject_preview_bridge and req_path in ("/", "/index.html"):
            idx = Path(self.directory) / "index.html"
            if idx.is_file():
                html_text = idx.read_text(encoding="utf-8", errors="replace")
                tag = '<script src="/__gc_preview_bridge.js"></script>'
                if "<head>" in html_text:
                    html_text = html_text.replace("<head>", f"<head>\n  {tag}", 1)
                elif "<HEAD>" in html_text:
                    html_text = html_text.replace("<HEAD>", f"<HEAD>\n  {tag}", 1)
                else:
                    html_text = tag + "\n" + html_text
                payload = html_text.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
        super().do_GET()

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("X-GameCraft-Preview", "1")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", _PREVIEW_CSP)
        # Allow ES Module script/asset loads ONLY from opaque-origin sandboxed iframes (Origin: null)
        # on this isolated static-only snapshot port; never wildcard '*' and never with credentials.
        origin = (self.headers.get("Origin") or "").strip()
        if origin == "null":
            self.send_header("Access-Control-Allow-Origin", "null")
            self.send_header("Vary", "Origin")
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
    source_revision: str = ""
    artifact_digest: str = ""
    started_at: float = field(default_factory=time.time)
    logs: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=200))

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/index.html"


@dataclass
class _ProjectWebState:
    input_owner: str = "none"
    input_epoch: int = 0
    build_seq: int = 0
    control_epoch: int = 0
    latest_artifact_id: str = ""
    latest_source_revision: str = ""
    latest_artifact_digest: str = ""
    last_build_error: str = ""
    last_export_zip_path: str = ""
    external_window_proc: subprocess.Popen | None = None
    external_window_profile: str = ""


def start_ephemeral_preview(serve_dir: str | Path) -> tuple[str, http.server.ThreadingHTTPServer]:
    """Spin up an isolated, ephemeral loopback HTTP server solely for AI background verification.

    Never touches or stops the user's running preview session in WebPreviewManager.
    """
    root = Path(serve_dir).resolve()
    handler_cls = type(
        f"VerifyHandler_{uuid.uuid4().hex[:6]}",
        (_QuietPreviewHandler,),
        {"log_sink": None, "inject_preview_bridge": False},
    )
    bound_handler = functools.partial(handler_cls, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), bound_handler)
    server.daemon_threads = True
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    return f"http://127.0.0.1:{port}/index.html", server


class WebPreviewManager:
    """Manages isolated per-project loopback HTTP user-play preview servers, input takeover, and build ordering."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, _PreviewSession] = {}
        self._generations: dict[str, int] = {}
        self._states: dict[str, _ProjectWebState] = {}

    def _state(self, pid: str) -> _ProjectWebState:
        st = self._states.get(pid)
        if st is None:
            st = _ProjectWebState()
            self._states[pid] = st
        return st

    def _is_ext_window_alive(self, st: _ProjectWebState) -> bool:
        proc = st.external_window_proc
        if proc is None:
            return False
        if proc.poll() is not None:
            st.external_window_proc = None
            if st.external_window_profile:
                shutil.rmtree(st.external_window_profile, ignore_errors=True)
                st.external_window_profile = ""
            return False
        return True

    def next_build_seq(self, *, project_id: str) -> int:
        pid = str(project_id or "").strip()
        with self._lock:
            st = self._state(pid)
            st.build_seq += 1
            return st.build_seq

    def begin_start_intent(self, *, project_id: str) -> tuple[int, int]:
        """Capture a (build_seq, control_epoch) pair before an async build/start operation."""
        pid = str(project_id or "").strip()
        with self._lock:
            st = self._state(pid)
            st.build_seq += 1
            return st.build_seq, st.control_epoch

    def invalidate_project(self, *, project_id: str, stop_running: bool = True) -> int:
        """Invalidate all in-flight start/build intents for a project and optionally stop its preview & release input (e.g., on project switch)."""
        pid = str(project_id or "").strip()
        if not pid:
            return 0
        with self._lock:
            st = self._state(pid)
            st.control_epoch += 1
            st.build_seq += 1
            if stop_running:
                self._stop_server_only(pid)
                self.close_isolated_window(project_id=pid)
                if st.input_owner != "none":
                    st.input_owner = "none"
                    st.input_epoch += 1
                self._generations[pid] = self._generations.get(pid, 0) + 1
            return st.control_epoch

    def record_build(
        self,
        *,
        project_id: str,
        build_result: dict[str, Any],
        build_seq: int | None = None,
    ) -> bool:
        """Record a build result. Rejects out-of-order older builds and preserves last working build on error."""
        pid = str(project_id or "").strip()
        with self._lock:
            st = self._state(pid)
            if build_seq is not None and build_seq < st.build_seq:
                return False
            if build_seq is not None and build_seq > st.build_seq:
                st.build_seq = build_seq
            if build_result.get("ok"):
                st.latest_artifact_id = str(build_result.get("artifactId") or st.latest_artifact_id)
                st.latest_source_revision = str(build_result.get("sourceRevision") or st.latest_source_revision)
                st.latest_artifact_digest = str(build_result.get("artifactDigest") or st.latest_artifact_digest)
                st.last_build_error = ""
            else:
                st.last_build_error = str(build_result.get("error") or "Web build failed")
            return True

    def record_export(self, *, project_id: str, zip_path: str) -> None:
        pid = str(project_id or "").strip()
        with self._lock:
            st = self._state(pid)
            st.last_export_zip_path = str(zip_path or "")

    def takeover(self, *, project_id: str, owner: str = "user") -> dict[str, Any]:
        pid = str(project_id or "").strip()
        norm_owner = str(owner or "none").strip().lower()
        if norm_owner not in ("user", "ai", "none"):
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": f"Unsupported input owner: {owner}"}
        with self._lock:
            st = self._state(pid)
            st.input_owner = norm_owner
            st.input_epoch += 1
            return {
                "ok": True,
                "projectId": pid,
                "inputOwner": st.input_owner,
                "inputEpoch": st.input_epoch,
            }

    def release_input(self, *, project_id: str, expected_epoch: int | None = None) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        with self._lock:
            st = self._state(pid)
            if expected_epoch is not None and st.input_epoch != expected_epoch:
                return {
                    "ok": True,
                    "projectId": pid,
                    "released": False,
                    "inputOwner": st.input_owner,
                    "inputEpoch": st.input_epoch,
                }
            if st.input_owner != "none":
                st.input_owner = "none"
                st.input_epoch += 1
            return {
                "ok": True,
                "projectId": pid,
                "released": True,
                "inputOwner": st.input_owner,
                "inputEpoch": st.input_epoch,
            }

    def start(
        self,
        *,
        project_id: str,
        serve_dir: str | Path,
        artifact_id: str = "",
        source_revision: str = "",
        artifact_digest: str = "",
        build_seq: int | None = None,
        expected_control_epoch: int | None = None,
    ) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        if not pid:
            return {"ok": False, "code": "SCOPE_CHANGED", "stage": "web.preview", "error": "project_id is required."}
        root = Path(serve_dir).resolve()
        if not root.is_dir():
            return {"ok": False, "code": "TARGET_UNAVAILABLE", "stage": "web.preview", "error": f"Serve directory not found: {root}"}
        with self._lock:
            st = self._state(pid)
            if expected_control_epoch is not None and expected_control_epoch != st.control_epoch:
                return {
                    "ok": False,
                    "code": "CANCELLED_BY_STOP",
                    "stage": "web.preview",
                    "error": f"Start invalidated by stop/switch (expected control_epoch {expected_control_epoch}, current {st.control_epoch}).",
                }
            if build_seq is not None and build_seq < st.build_seq:
                return {
                    "ok": False,
                    "code": "STALE_REVISION",
                    "stage": "web.preview",
                    "error": f"Ignoring stale build_seq {build_seq} (current {st.build_seq}).",
                }
            if build_seq is not None and build_seq > st.build_seq:
                st.build_seq = build_seq
            eff_rev = str(source_revision or "")
            eff_dig = str(artifact_digest or "")
            manifest_path = root / ".build_manifest.json"
            if (not eff_rev or not eff_dig) and manifest_path.is_file():
                try:
                    mf = json.loads(manifest_path.read_text(encoding="utf-8"))
                    eff_rev = eff_rev or str(mf.get("sourceRevision") or "")
                    eff_dig = eff_dig or str(mf.get("artifactDigest") or "")
                except Exception:
                    pass
            self._stop_server_only(pid)
            # Every new preview start/reload invalidates previous input leases (P0-02).
            st.input_owner = "none"
            st.input_epoch += 1
            next_gen = self._generations.get(pid, 0) + 1
            logs: deque[dict[str, Any]] = deque(maxlen=200)
            handler_cls = type(
                f"PreviewHandler_{uuid.uuid4().hex[:6]}",
                (_QuietPreviewHandler,),
                {
                    "log_sink": logs,
                    "inject_preview_bridge": True,
                    "bridge_meta": {
                        "projectId": pid,
                        "artifactId": str(artifact_id or ""),
                        "lifecycleGen": next_gen,
                    },
                },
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
                source_revision=eff_rev,
                artifact_digest=eff_dig,
                logs=logs,
            )
            self._sessions[pid] = sess
            self._generations[pid] = next_gen
            if artifact_id:
                st.latest_artifact_id = str(artifact_id)
            if eff_rev:
                st.latest_source_revision = eff_rev
            if eff_dig:
                st.latest_artifact_digest = eff_dig
            return {
                "ok": True,
                "projectId": pid,
                "artifactId": sess.artifact_id,
                "sourceRevision": sess.source_revision,
                "artifactDigest": sess.artifact_digest,
                "url": sess.url,
                "port": port,
                "serveDir": str(root),
                "running": True,
                "lifecycleGen": self._generations[pid],
                "inputOwner": st.input_owner,
                "inputEpoch": st.input_epoch,
                "buildSeq": st.build_seq,
                "controlEpoch": st.control_epoch,
            }

    def _stop_server_only(self, pid: str) -> bool:
        sess = self._sessions.pop(pid, None)
        if sess is None:
            return False
        try:
            sess.server.shutdown()
            sess.server.server_close()
        except Exception:
            pass
        return True

    def close_isolated_window(self, *, project_id: str) -> bool:
        pid = str(project_id or "").strip()
        with self._lock:
            st = self._states.get(pid)
            if st is None:
                return False
            closed = False
            proc = st.external_window_proc
            st.external_window_proc = None
            if proc is not None:
                closed = True
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            if st.external_window_profile:
                shutil.rmtree(st.external_window_profile, ignore_errors=True)
                st.external_window_profile = ""
            return closed

    def open_isolated_window(self, *, project_id: str) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        with self._lock:
            sess = self._sessions.get(pid)
            if sess is None or not sess.thread.is_alive():
                return {
                    "ok": False,
                    "code": "TARGET_UNAVAILABLE",
                    "error": "No running Web preview session to open in an isolated window.",
                }
            browser_bin = _find_chromium_binary()
            if not browser_bin:
                return {
                    "ok": False,
                    "code": "MISSING_DEPENDENCY",
                    "error": "No local Chrome/Edge browser found for isolated window preview.",
                }
            self.close_isolated_window(project_id=pid)
            tmp_profile = tempfile.mkdtemp(prefix=f"gc_web_win_{pid[:8]}_")
            try:
                proc = subprocess.Popen(
                    [
                        browser_bin,
                        f"--app={sess.url}",
                        f"--user-data-dir={tmp_profile}",
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--no-proxy-server",
                        "--window-size=1024,720",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception as exc:
                shutil.rmtree(tmp_profile, ignore_errors=True)
                return {"ok": False, "code": "PROBE_FAILED", "error": f"Failed to launch isolated window: {exc}"}
            st = self._state(pid)
            st.external_window_proc = proc
            st.external_window_profile = tmp_profile
            return {
                "ok": True,
                "projectId": pid,
                "url": sess.url,
                "browserBinary": Path(browser_bin).name,
                "pid": proc.pid,
            }

    def stop(self, *, project_id: str) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        with self._lock:
            st = self._state(pid)
            # Explicit stop ALWAYS advances control_epoch & build_seq so any in-flight start is invalidated (P0-03).
            st.control_epoch += 1
            st.build_seq += 1
            stopped_srv = self._stop_server_only(pid)
            closed_win = self.close_isolated_window(project_id=pid)
            if st.input_owner != "none":
                st.input_owner = "none"
                st.input_epoch += 1
            self._generations[pid] = self._generations.get(pid, 0) + 1
            return {
                "ok": True,
                "projectId": pid,
                "running": False,
                "stopped": bool(stopped_srv),
                "closedExternalWindow": bool(closed_win),
                "lifecycleGen": self._generations.get(pid, 0),
                "inputOwner": st.input_owner,
                "inputEpoch": st.input_epoch,
                "controlEpoch": st.control_epoch,
                "buildSeq": st.build_seq,
            }

    def status(self, *, project_id: str) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        with self._lock:
            st = self._state(pid)
            sess = self._sessions.get(pid)
            ext_open = self._is_ext_window_alive(st)
            if sess is None:
                return {
                    "ok": True,
                    "projectId": pid,
                    "running": False,
                    "url": "",
                    "port": 0,
                    "artifactId": "",
                    "sourceRevision": "",
                    "artifactDigest": "",
                    "serveDir": "",
                    "lifecycleGen": self._generations.get(pid, 0),
                    "uptimeSeconds": 0.0,
                    "inputOwner": st.input_owner,
                    "inputEpoch": st.input_epoch,
                    "buildSeq": st.build_seq,
                    "controlEpoch": st.control_epoch,
                    "latestArtifactId": st.latest_artifact_id,
                    "latestSourceRevision": st.latest_source_revision,
                    "lastBuildError": st.last_build_error,
                    "lastExportZipPath": st.last_export_zip_path,
                    "externalWindowOpen": ext_open,
                }
            return {
                "ok": True,
                "projectId": pid,
                "running": bool(sess.thread.is_alive()),
                "url": sess.url,
                "port": sess.port,
                "artifactId": sess.artifact_id,
                "sourceRevision": sess.source_revision,
                "artifactDigest": sess.artifact_digest,
                "serveDir": str(sess.root_dir),
                "lifecycleGen": self._generations.get(pid, 0),
                "uptimeSeconds": round(max(0.0, time.time() - sess.started_at), 2),
                "inputOwner": st.input_owner,
                "inputEpoch": st.input_epoch,
                "buildSeq": st.build_seq,
                "controlEpoch": st.control_epoch,
                "latestArtifactId": st.latest_artifact_id,
                "latestSourceRevision": st.latest_source_revision,
                "lastBuildError": st.last_build_error,
                "lastExportZipPath": st.last_export_zip_path,
                "externalWindowOpen": ext_open,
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
            all_pids = set(self._sessions.keys()) | set(self._states.keys())
            for pid in list(all_pids):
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

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        header = bytearray([0x80 | (opcode & 0x0F)])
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

    def _send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def _recv_frame(self) -> str | None:
        fragments: list[bytes] = []
        while True:
            hdr = self._recv_exact(2)
            fin = bool(hdr[0] & 0x80)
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
                try:
                    self._send_frame(0xA, payload)
                except Exception:
                    pass
                if not fragments:
                    return ""
                continue
            if opcode == 0xA:
                if not fragments:
                    return ""
                continue
            fragments.append(payload)
            if fin:
                return b"".join(fragments).decode("utf-8", errors="replace")

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 10.0) -> dict[str, Any]:
        self._msg_id += 1
        req_id = self._msg_id
        self._send_text(json.dumps({"id": req_id, "method": method, "params": params or {}}))
        old_to = self.sock.gettimeout()
        deadline = time.time() + max(0.5, float(timeout))
        try:
            while True:
                rem = deadline - time.time()
                if rem <= 0:
                    raise TimeoutError(f"CDP call timed out: {method}")
                self.sock.settimeout(min(rem, 5.0))
                try:
                    raw = self._recv_frame()
                except socket.timeout:
                    if time.time() >= deadline:
                        raise TimeoutError(f"CDP call timed out: {method}")
                    continue
                if raw is None:
                    raise RuntimeError("CDP connection closed")
                if not raw:
                    continue
                msg = json.loads(raw)
                if msg.get("id") == req_id:
                    return msg
                if "method" in msg:
                    self.events.append(msg)
        finally:
            try:
                self.sock.settimeout(old_to)
            except Exception:
                pass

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


def _flatten_state(obj: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, dict):
                out.update(_flatten_state(v, key))
            else:
                out[key] = v
    return out


def _detect_input_driven_delta(idle_before: Any, idle_after: Any, after_input: Any) -> tuple[bool, list[str]]:
    """Return (changed, changed_keys) excluding temporal fields and fields that already drifted during idle."""
    if not isinstance(idle_before, dict) or not isinstance(idle_after, dict) or not isinstance(after_input, dict):
        return False, []
    f0 = _flatten_state(idle_before)
    f1 = _flatten_state(idle_after)
    f2 = _flatten_state(after_input)

    passive_drifting_keys = {k for k in set(f0) | set(f1) if f0.get(k) != f1.get(k)}
    changed_keys: list[str] = []
    for k in sorted(set(f1) | set(f2)):
        leaf = k.rsplit(".", 1)[-1].lower()
        if leaf in _TEMPORAL_KEYS or k in passive_drifting_keys:
            continue
        if f1.get(k) != f2.get(k):
            changed_keys.append(k)
    return bool(changed_keys), changed_keys


def _parse_numeric(val: Any) -> float | None:
    if type(val) in (int, float):
        return float(val)
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            return None
    return None


def _normalize_cdp_key(raw_key: str) -> tuple[str, str, int]:
    """Normalize a caller keyboard key into (KeyboardEvent.key, KeyboardEvent.code, windowsVirtualKeyCode)."""
    key = str(raw_key)
    if key in ("Space", "Spacebar", " "):
        return " ", "Space", 32
    special_vk = {
        "ArrowLeft": 37,
        "ArrowUp": 38,
        "ArrowRight": 39,
        "ArrowDown": 40,
        "Enter": 13,
        "Escape": 27,
        "Tab": 9,
        "Backspace": 8,
    }
    if key in special_vk:
        return key, key, special_vk[key]
    if len(key) == 1 and key.isascii():
        if key.isalpha():
            up = key.upper()
            return key, f"Key{up}", ord(up)
        if key.isdigit():
            return key, f"Digit{key}", ord(key)
    return key, key, 0


def _detect_dom_input_delta(
    dom_s0: Any,
    dom_s1: Any,
    dom_immediate: Any,
    dom_held: Any,
    dom_after: Any = None,
) -> tuple[list[str], list[str]]:
    """Return (possible_keys, immediate_keys) for non-drifting DOM/SVG values across hold and release."""
    if not isinstance(dom_s0, dict) or not isinstance(dom_s1, dict) or not isinstance(dom_held, dict):
        return [], []
    imm = dom_immediate if isinstance(dom_immediate, dict) else {}
    aft = dom_after if isinstance(dom_after, dict) else {}
    passive_drifting = {k for k in set(dom_s0) | set(dom_s1) if dom_s0.get(k) != dom_s1.get(k)}
    possible: list[str] = []
    immediate_keys: list[str] = []
    for k in sorted(set(dom_s1) | set(dom_held) | set(imm) | set(aft)):
        if k in passive_drifting:
            continue
        changed_held = dom_s1.get(k) != dom_held.get(k)
        changed_after = bool(aft) and dom_s1.get(k) != aft.get(k)
        if changed_held or changed_after:
            possible.append(k)
        if dom_s1.get(k) != imm.get(k):
            immediate_keys.append(k)
    return possible, immediate_keys


def _valid_expect(expect: Any) -> bool:
    if expect is None:
        return True
    if not isinstance(expect, dict):
        return False
    op = expect.get("op")
    if op not in ("increase", "decrease", "change"):
        return False
    keys = set(expect.keys())
    if keys == {"path", "op"}:
        return isinstance(expect["path"], str) and 0 < len(expect["path"]) <= 128
    if keys == {"selector", "op"}:
        return isinstance(expect["selector"], str) and 0 < len(expect["selector"]) <= 160
    if keys == {"selector", "op", "attr"}:
        return (
            isinstance(expect["selector"], str)
            and 0 < len(expect["selector"]) <= 160
            and isinstance(expect["attr"], str)
            and 0 < len(expect["attr"]) <= 64
        )
    return False


def verify_web_preview(
    *,
    url: str,
    evidence_dir: str | Path | None = None,
    timeout_seconds: float = 15.0,
    input_key: str = "ArrowRight",
    hold_ms: int = 260,
    expect: dict[str, str] | None = None,
    observe_selector: str | None = None,
) -> dict[str, Any]:
    """Run honest real headless Chromium/Edge verification against a local Web preview URL.

    Supports universal Web games (DOM, SVG, Canvas, WebGL) without forcing Canvas or
    window.__GAMECRAFT_WEB_STATE__. Runs a conditional no-input causal control and shifted-time
    confirmation whenever observed changes are delayed or ambiguous (excluding slow passive timers).

    Verification tiers:
    - none: JS or console runtime errors occurred
    - browser_loaded: page loaded with zero JS/console errors
    - render_verified: non-blank visible canvas rendered, but no qualifying input-driven change observed
    - interaction_verified: real input causes non-temporal, non-passive-drifting state or DOM/SVG progression
    """
    if (
        not isinstance(input_key, str)
        or not 1 <= len(input_key) <= 32
        or type(hold_ms) is not int
        or not 50 <= hold_ms <= 1500
        or not _valid_expect(expect)
        or (observe_selector is not None and (not isinstance(observe_selector, str) or len(observe_selector) > 160))
    ):
        return {
            "ok": False,
            "code": "INVALID_ARGUMENT",
            "verifiedLevel": "none",
            "error": "Expected valid inputKey, holdMs 50..1500, and optional expect {path|selector, op}.",
        }
    browser_bin = _find_chromium_binary()
    if not browser_bin:
        return {
            "ok": False,
            "code": "MISSING_DEPENDENCY",
            "stage": "web.verify",
            "verifiedLevel": "none",
            "error": "No local Chromium/Edge executable found for real browser verification.",
        }

    requested_key = str(input_key)
    norm_key, key_code, key_vk = _normalize_cdp_key(requested_key)
    target_selector = ""
    target_attr = ""
    if isinstance(expect, dict) and expect.get("selector"):
        target_selector = str(expect["selector"]).strip()
        target_attr = str(expect.get("attr") or "").strip()
    elif observe_selector:
        target_selector = str(observe_selector).strip()

    debug_port = _pick_free_port()
    tmp_profile = tempfile.mkdtemp(prefix="gc_web_verify_")
    phase = "launch"
    proc = subprocess.Popen(
        [
            browser_bin,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--no-proxy-server",
            "--disable-background-networking",
            "--disable-extensions",
            "--disable-sync",
            "--disable-component-update",
            "--mute-audio",
            f"--remote-debugging-port={debug_port}",
            f"--user-data-dir={tmp_profile}",
            "--window-size=800,600",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    cdp: _MinimalCDPClient | None = None
    no_proxy_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        phase = "discover"
        ws_url = ""
        deadline = time.time() + min(10.0, timeout_seconds)
        while time.time() < deadline:
            if proc.poll() is not None:
                stderr_tail = ""
                try:
                    raw_err = proc.stderr.read(600) if proc.stderr else b""
                    stderr_tail = raw_err.decode("utf-8", errors="replace").strip()
                except Exception:
                    pass
                return {
                    "ok": False,
                    "code": "PROBE_FAILED",
                    "stage": "web.verify",
                    "phase": phase,
                    "verifiedLevel": "none",
                    "browserBinary": Path(browser_bin).name,
                    "url": url,
                    "jsErrors": [],
                    "consoleErrors": [],
                    "error": f"Headless browser exited early (code={proc.returncode}) at phase '{phase}': {stderr_tail[:240]}",
                }
            try:
                with no_proxy_opener.open(f"http://{_LOOPBACK_HOSTS[0]}:{debug_port}/json", timeout=1.0) as resp:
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
                "phase": phase,
                "verifiedLevel": "none",
                "browserBinary": Path(browser_bin).name,
                "url": url,
                "jsErrors": [],
                "consoleErrors": [],
                "error": "Headless browser failed to expose CDP page target.",
            }

        phase = "connect"
        call_to = max(8.0, min(20.0, float(timeout_seconds)))
        cdp = _MinimalCDPClient(ws_url, timeout=call_to)
        cdp.call("Page.enable", timeout=call_to)
        cdp.call("Runtime.enable", timeout=call_to)
        cdp.call("Log.enable", timeout=call_to)
        phase = "navigate"
        cdp.call("Page.navigate", {"url": url}, timeout=call_to)
        phase = "evaluate"
        cdp.drain_events(0.7)

        selector_json = json.dumps(target_selector)
        attr_json = json.dumps(target_attr)
        sample_expr = f"""(() => {{
          const targetSel = {selector_json};
          const targetAttr = {attr_json};
          const dom = {{}};
          const geom = {{}};
          let selectorError = false;
          let targetExists = null;
          const SVG_ATTRS = ['cx','cy','x','y','x1','y1','x2','y2','r','rx','ry','width','height','d','points','transform','fill','stroke','opacity','visibility','class'];
          const readGeom = (el) => {{
            try {{
              const r = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
              const cs = window.getComputedStyle ? window.getComputedStyle(el) : null;
              const vis = !el.hidden && (!cs || (cs.display !== 'none' && cs.visibility !== 'hidden' && Number(cs.opacity || 1) > 0));
              const tr = (el.getAttribute && el.getAttribute('transform')) || (cs && cs.transform && cs.transform !== 'none' ? cs.transform : '');
              const rx = r ? Math.round(r.x * 10) / 10 : 0;
              const ry = r ? Math.round(r.y * 10) / 10 : 0;
              const rw = r ? Math.round(r.width * 10) / 10 : 0;
              const rh = r ? Math.round(r.height * 10) / 10 : 0;
              return `rect=${{rx}},${{ry}},${{rw}},${{rh}};vis=${{vis ? 1 : 0}}${{tr ? ';tr=' + String(tr).slice(0, 64) : ''}}`;
            }} catch (_) {{
              return '';
            }}
          }};
          const readEl = (el, explicitAttr) => {{
            if (!el) return null;
            if (explicitAttr) {{
              const av = el.getAttribute ? el.getAttribute(explicitAttr) : null;
              if (av !== null) return String(av).slice(0, 240);
              if (explicitAttr in el) return String(el[explicitAttr] ?? '').slice(0, 240);
              return '';
            }}
            const tag = (el.tagName || '').toLowerCase();
            if (tag === 'input' || tag === 'textarea' || tag === 'select' || tag === 'progress' || tag === 'meter' || tag === 'output') {{
              return String(el.value ?? el.textContent ?? '').trim().slice(0, 240);
            }}
            const isSvg = el.namespaceURI === 'http://www.w3.org/2000/svg';
            const txt = (el.textContent || '').trim();
            if (isSvg) {{
              const parts = [];
              for (const a of SVG_ATTRS) {{
                const av = el.getAttribute ? el.getAttribute(a) : null;
                if (av !== null && av !== '') parts.push(a + '=' + String(av).slice(0, 64));
              }}
              if (txt) parts.push('text=' + txt.slice(0, 80));
              if (parts.length > 0) return parts.join(';').slice(0, 240);
              return readGeom(el);
            }}
            if (txt) return txt.length > 240 ? txt.slice(0, 240) : txt;
            const g = readGeom(el);
            return g || '';
          }};
          if (targetSel) {{
            try {{
              const el = document.querySelector(targetSel);
              targetExists = Boolean(el);
              if (el) {{
                dom[targetSel] = readEl(el, targetAttr);
                geom[targetSel] = readGeom(el);
              }}
            }} catch (_) {{
              selectorError = true;
              targetExists = false;
            }}
          }}
          const nodes = document.querySelectorAll('[id], output, [role="status"], [aria-live], [data-state], input, progress, meter, button[id], svg [id], svg circle, svg rect, svg path, svg polygon');
          let count = 0;
          for (const el of nodes) {{
            if (count >= 64) break;
            const key = el.id ? ('#' + el.id) : (el.getAttribute('data-state') ? ('[data-state="' + el.getAttribute('data-state') + '"]') : (el.tagName.toLowerCase() + ':' + count));
            if (!(key in dom)) {{
              dom[key] = readEl(el, '');
              if (el.namespaceURI === 'http://www.w3.org/2000/svg' || el.id) {{
                geom[key] = readGeom(el);
              }}
              count += 1;
            }}
          }}
          const bodyText = ((document.body && document.body.innerText) || '').trim();
          if (bodyText && Object.keys(dom).length === 0) {{
            dom['body'] = bodyText.length > 240 ? bodyText.slice(0, 240) : bodyText;
          }}
          const state = typeof window.__GAMECRAFT_WEB_STATE__ === 'function' ? window.__GAMECRAFT_WEB_STATE__() : null;
          return {{ state, dom, geom, selectorError, targetExists }};
        }})()"""

        # Sample 1: initial canvas + DOM + idle state baseline
        init_eval = cdp.call(
            "Runtime.evaluate",
            {
                "expression": f"""(() => {{
                  const canvases = Array.from(document.querySelectorAll('canvas'));
                  const hasCanvas = canvases.length > 0;
                  const hasSvg = Boolean(document.querySelector('svg'));
                  let hasVisibleCanvas = false;
                  let canvasOk = false;
                  let nonBlank = false;
                  let width = 0, height = 0;
                  for (const c of canvases) {{
                    const cs = window.getComputedStyle ? window.getComputedStyle(c) : null;
                    const rect = c.getBoundingClientRect ? c.getBoundingClientRect() : {{ width: 0, height: 0 }};
                    const vis = !c.hidden && (!cs || (cs.display !== 'none' && cs.visibility !== 'hidden' && Number(cs.opacity || 1) > 0));
                    const cw = c.width || 0;
                    const ch = c.height || 0;
                    if (vis && ((rect.width > 0 && rect.height > 0) || (cw > 0 && ch > 0))) {{
                      hasVisibleCanvas = true;
                    }}
                    if (cw > 0 && ch > 0 && width === 0) {{
                      width = cw;
                      height = ch;
                      canvasOk = true;
                    }}
                    if (vis && cw > 0 && ch > 0) {{
                      width = cw;
                      height = ch;
                      canvasOk = true;
                      try {{
                        // Sample on an unmounted canvas so the game still owns its context.
                        const probe = document.createElement('canvas');
                        probe.width = Math.min(cw, 200);
                        probe.height = Math.min(ch, 200);
                        const ctx = probe.getContext('2d');
                        if (ctx) {{
                          ctx.drawImage(c, 0, 0, probe.width, probe.height, 0, 0, probe.width, probe.height);
                          const data = ctx.getImageData(0, 0, probe.width, probe.height).data;
                          const first = [data[0], data[1], data[2], data[3]];
                          for (let i = 4; i < data.length; i += 16) {{
                            if (data[i] !== first[0] || data[i+1] !== first[1] || data[i+2] !== first[2] || data[i+3] !== first[3]) {{
                              nonBlank = true;
                              break;
                            }}
                          }}
                        }}
                      }} catch (e) {{}}
                    }}
                  }}
                  const snap = {sample_expr};
                  const bodyElCount = document.body ? document.body.querySelectorAll('*').length : 0;
                  return {{
                    hasCanvas,
                    hasVisibleCanvas,
                    hasSvg,
                    canvasOk,
                    nonBlank,
                    width,
                    height,
                    bodyElCount,
                    state: snap.state,
                    dom: snap.dom,
                    geom: snap.geom,
                    selectorError: snap.selectorError,
                    targetExists: snap.targetExists,
                    title: document.title,
                  }};
                }})()""",
                "returnByValue": True,
            },
        )
        before_val = ((init_eval.get("result") or {}).get("result") or {}).get("value") or {}
        idle_s0 = before_val.get("state")
        dom_s0 = before_val.get("dom") or {}
        geom_s0 = before_val.get("geom") or {}
        selector_error = bool(before_val.get("selectorError"))
        target_exists = before_val.get("targetExists")

        def sample_full() -> tuple[Any, dict[str, Any], dict[str, Any]]:
            msg = cdp.call("Runtime.evaluate", {"expression": sample_expr, "returnByValue": True})
            val = (msg.get("result") or {}).get("result", {}).get("value") or {}
            return (
                val.get("state"),
                (val.get("dom") if isinstance(val.get("dom"), dict) else {}),
                (val.get("geom") if isinstance(val.get("geom"), dict) else {}),
            )

        # Sample 2: idle drift check (no input sent; 1.25s covers 100ms..1.9s passive timers reliably)
        cdp.drain_events(1.25)
        idle_s1, dom_s1, geom_s1 = sample_full()
        init_f0, init_f1 = _flatten_state(idle_s0), _flatten_state(idle_s1)
        initial_passive_state = {
            k for k in (set(init_f0) | set(init_f1))
            if init_f0.get(k) != init_f1.get(k)
        }
        initial_passive_dom = {
            k for k in (set(dom_s0) | set(dom_s1))
            if dom_s0.get(k) != dom_s1.get(k)
        } | {
            k for k in (set(geom_s0) | set(geom_s1))
            if geom_s0.get(k) != geom_s1.get(k)
        }

        # Hold across multiple animation frames. Do not focus/click an arbitrary element.
        params = {"key": norm_key, "code": key_code, "windowsVirtualKeyCode": key_vk}
        try:
            down = cdp.call("Input.dispatchKeyEvent", dict(params, type="keyDown"))
            immediate, dom_immediate, geom_immediate = sample_full()
            cdp.drain_events(hold_ms / 1000.0)
            held, dom_held, geom_held = sample_full()
        finally:
            up = cdp.call("Input.dispatchKeyEvent", dict(params, type="keyUp"))
        cdp.drain_events(0.15)
        after_state, dom_after, geom_after = sample_full()

        def _evaluate_probe(
            s0: Any,
            s1: Any,
            imm_s: Any,
            h_s: Any,
            a_s: Any,
            d0: dict[str, Any],
            d1: dict[str, Any],
            imm_d: dict[str, Any],
            h_d: dict[str, Any],
            a_d: dict[str, Any],
            g0: dict[str, Any],
            g1: dict[str, Any],
            imm_g: dict[str, Any],
            h_g: dict[str, Any],
            a_g: dict[str, Any],
            *,
            passive_state_keys: set[str] | None = None,
            passive_dom_keys: set[str] | None = None,
        ) -> dict[str, Any]:
            ps_excl = set(passive_state_keys or ())
            pd_excl = set(passive_dom_keys or ())
            _, st_held_keys = _detect_input_driven_delta(s0, s1, h_s)
            _, st_after_keys = _detect_input_driven_delta(s0, s1, a_s)
            _, st_imm_keys = _detect_input_driven_delta(s0, s1, imm_s)
            st_possible = sorted((set(st_held_keys) | set(st_after_keys)) - ps_excl)
            st_imm = sorted(set(st_imm_keys) - ps_excl)

            dm_possible_raw, dm_imm_raw = _detect_dom_input_delta(d0, d1, imm_d, h_d, a_d)
            gm_possible_raw, gm_imm_raw = _detect_dom_input_delta(g0, g1, imm_g, h_g, a_g)
            dm_possible = sorted(set(dm_possible_raw) - pd_excl)
            dm_imm = sorted(set(dm_imm_raw) - pd_excl)
            gm_possible = sorted(set(gm_possible_raw) - pd_excl)
            gm_imm = sorted(set(gm_imm_raw) - pd_excl)

            base_f = _flatten_state(s1)
            imm_f = _flatten_state(imm_s)
            held_f = _flatten_state(h_s)
            end_f = _flatten_state(a_s)

            st_sync = sorted(set(st_possible) & set(st_imm))
            st_delayed = sorted(set(st_possible) - set(st_imm))
            dm_sync = sorted(set(dm_possible) & set(dm_imm))
            dm_delayed = sorted(set(dm_possible) - set(dm_imm))

            obs_target: dict[str, Any] | None = None
            sync_proven = False
            needs_causal_control = False
            st_matched_keys: list[str] = []
            dm_matched_keys: list[str] = []

            if expect is not None:
                op = expect["op"]
                if "path" in expect:
                    field = expect["path"]
                    before_v, imm_v, during_v, after_v = base_f.get(field), imm_f.get(field), held_f.get(field), end_f.get(field)
                    in_scope = field in base_f and field not in ps_excl
                    # Allow held or post-release progression; mark delayed if immediate did not move
                    eff_v = during_v if during_v != before_v else after_v
                    numeric = type(before_v) in (int, float) and type(eff_v) in (int, float)
                    imm_numeric = type(before_v) in (int, float) and type(imm_v) in (int, float)
                    if op == "change":
                        matched = in_scope and field in st_possible and (eff_v != before_v)
                        sync_proven = matched and (field in st_imm)
                    elif op == "increase":
                        matched = in_scope and field in st_possible and numeric and eff_v > before_v
                        sync_proven = matched and imm_numeric and imm_v > before_v
                    else:
                        matched = in_scope and field in st_possible and numeric and eff_v < before_v
                        sync_proven = matched and imm_numeric and imm_v < before_v
                    needs_causal_control = bool(matched and not sync_proven)
                    st_matched_keys = [field] if matched else []
                    obs_target = {
                        "kind": "state",
                        "target": field,
                        "op": op,
                        "before": before_v,
                        "during": during_v,
                        "after": after_v,
                        "matched": bool(matched),
                    }
                elif "selector" in expect:
                    sel = expect["selector"]
                    before_v, imm_v, during_v, after_v = d1.get(sel), imm_d.get(sel), h_d.get(sel), a_d.get(sel)
                    g_before, g_imm, g_during, g_after = g1.get(sel), imm_g.get(sel), h_g.get(sel), a_g.get(sel)
                    in_scope = (not selector_error) and (sel in d1) and (sel not in pd_excl)
                    eff_v = during_v if during_v != before_v else after_v
                    b_num, i_num, e_num = _parse_numeric(before_v), _parse_numeric(imm_v), _parse_numeric(eff_v)
                    geom_changed = in_scope and sel in gm_possible and (g_during != g_before or g_after != g_before)
                    geom_imm = in_scope and sel in gm_imm and (g_imm != g_before)
                    if op == "change":
                        val_changed = in_scope and sel in dm_possible and (eff_v != before_v)
                        matched = bool(val_changed or geom_changed)
                        sync_proven = bool((val_changed and sel in dm_imm) or geom_imm)
                    elif op == "increase":
                        matched = bool(in_scope and sel in dm_possible and b_num is not None and e_num is not None and e_num > b_num)
                        sync_proven = bool(matched and i_num is not None and i_num > b_num)
                    else:
                        matched = bool(in_scope and sel in dm_possible and b_num is not None and e_num is not None and e_num < b_num)
                        sync_proven = bool(matched and i_num is not None and i_num < b_num)
                    needs_causal_control = bool(matched and not sync_proven)
                    dm_matched_keys = [sel] if matched else []
                    obs_target = {
                        "kind": "dom",
                        "target": sel,
                        "op": op,
                        "before": before_v,
                        "during": during_v,
                        "after": after_v,
                        "matched": bool(matched),
                        **({"attr": target_attr} if target_attr else {}),
                        **({"error": "INVALID_SELECTOR"} if selector_error else ({} if target_exists is not False else {"error": "TARGET_NOT_FOUND"})),
                    }
            else:
                if st_sync or dm_sync:
                    st_matched_keys = list(st_sync)
                    dm_matched_keys = list(dm_sync)
                    sync_proven = True
                    needs_causal_control = False
                elif st_delayed or dm_delayed:
                    # Delayed or on-release change (e.g. setTimeout 45ms or onkeyup) — MUST pass causal no-input control!
                    st_matched_keys = list(st_delayed)
                    dm_matched_keys = list(dm_delayed)
                    sync_proven = False
                    needs_causal_control = True

            return {
                "stateKeys": st_matched_keys,
                "domKeys": dm_matched_keys,
                "observedTarget": obs_target,
                "syncProven": sync_proven,
                "needsCausalControl": needs_causal_control,
                "endFields": end_f,
            }

        eval_res = _evaluate_probe(
            idle_s0, idle_s1, immediate, held, after_state,
            dom_s0, dom_s1, dom_immediate, dom_held, dom_after,
            geom_s0, geom_s1, geom_immediate, geom_held, geom_after,
        )

        initial_excluded_keys = sorted(
            [k for k in initial_passive_state if (expect is None or expect.get("path") == k)]
            + [f"dom:{k}" for k in initial_passive_dom if (expect is None or expect.get("selector") == k)]
        )
        causal_control: dict[str, Any] = {
            "ran": bool(initial_excluded_keys),
            "controlStable": (len(initial_excluded_keys) == 0),
            "shiftedProbeConfirmed": (False if initial_excluded_keys else None),
            "excludedPassiveKeys": list(initial_excluded_keys),
        }

        if eval_res["needsCausalControl"]:
            # Conditional no-input control + shifted-time second probe in the SAME browser instance.
            # Excludes slow passive timers (e.g. 1.1s setInterval) while confirming real delayed/on-release handlers.
            phase = "causal_control"
            causal_control["ran"] = True
            control_wait = max(hold_ms / 1000.0 + 0.5, 1.35)
            cdp.call("Page.navigate", {"url": "about:blank"}, timeout=call_to)
            cdp.drain_events(0.1)
            cdp.call("Page.navigate", {"url": url}, timeout=call_to)
            cdp.drain_events(0.7)
            c_s0, c_d0, c_g0 = sample_full()
            cdp.drain_events(0.25)
            c_s1, c_d1, c_g1 = sample_full()
            cdp.drain_events(control_wait)
            c_end_s, c_end_d, c_end_g = sample_full()

            cf0, cf1, cfe = _flatten_state(c_s0), _flatten_state(c_s1), _flatten_state(c_end_s)
            drifted_state = {
                k for k in (set(cf0) | set(cf1) | set(cfe))
                if cf0.get(k) != cf1.get(k) or cf1.get(k) != cfe.get(k) or cf0.get(k) != cfe.get(k)
            }
            drifted_dom = {
                k for k in (set(c_d0) | set(c_d1) | set(c_end_d))
                if c_d0.get(k) != c_d1.get(k) or c_d1.get(k) != c_end_d.get(k) or c_d0.get(k) != c_end_d.get(k)
            } | {
                k for k in (set(c_g0) | set(c_g1) | set(c_end_g))
                if c_g0.get(k) != c_g1.get(k) or c_g1.get(k) != c_end_g.get(k) or c_g0.get(k) != c_end_g.get(k)
            }

            excluded = sorted(
                [k for k in eval_res["stateKeys"] if k in drifted_state]
                + [f"dom:{k}" for k in eval_res["domKeys"] if k in drifted_dom]
            )
            causal_control["excludedPassiveKeys"] = excluded
            causal_control["controlStable"] = len(excluded) == 0

            # Re-evaluate primary probe excluding control-drifted keys
            eval_res = _evaluate_probe(
                idle_s0, idle_s1, immediate, held, after_state,
                dom_s0, dom_s1, dom_immediate, dom_held, dom_after,
                geom_s0, geom_s1, geom_immediate, geom_held, geom_after,
                passive_state_keys=drifted_state,
                passive_dom_keys=drifted_dom,
            )

            # If any candidate survived no-input control, confirm it at the shifted trigger timestamp!
            if eval_res["stateKeys"] or eval_res["domKeys"]:
                try:
                    cdp.call("Input.dispatchKeyEvent", dict(params, type="keyDown"))
                    sh_imm_s, sh_imm_d, sh_imm_g = sample_full()
                    cdp.drain_events(hold_ms / 1000.0)
                    sh_held_s, sh_held_d, sh_held_g = sample_full()
                finally:
                    cdp.call("Input.dispatchKeyEvent", dict(params, type="keyUp"))
                cdp.drain_events(0.15)
                sh_after_s, sh_after_d, sh_after_g = sample_full()

                sh_eval = _evaluate_probe(
                    c_s1, c_end_s, sh_imm_s, sh_held_s, sh_after_s,
                    c_d1, c_end_d, sh_imm_d, sh_held_d, sh_after_d,
                    c_g1, c_end_g, sh_imm_g, sh_held_g, sh_after_g,
                    passive_state_keys=drifted_state,
                    passive_dom_keys=drifted_dom,
                )
                confirmed_st = sorted(set(eval_res["stateKeys"]) & set(sh_eval["stateKeys"]))
                confirmed_dm = sorted(set(eval_res["domKeys"]) & set(sh_eval["domKeys"]))
                causal_control["shiftedProbeConfirmed"] = bool(confirmed_st or confirmed_dm)
                eval_res["stateKeys"] = confirmed_st
                eval_res["domKeys"] = confirmed_dm
                if isinstance(eval_res["observedTarget"], dict) and not (confirmed_st or confirmed_dm):
                    eval_res["observedTarget"] = {**eval_res["observedTarget"], "matched": False}
            else:
                causal_control["shiftedProbeConfirmed"] = False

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

        errors_clean = len(js_errors) == 0 and len(console_errors) == 0
        has_canvas = bool(before_val.get("hasCanvas"))
        has_visible_canvas = bool(before_val.get("hasVisibleCanvas", has_canvas))
        canvas_ok = bool(before_val.get("canvasOk"))
        canvas_non_blank = bool(before_val.get("nonBlank"))
        dispatch_ok = "error" not in down and "error" not in up

        state_changed_keys = list(eval_res["stateKeys"])
        dom_changed_keys = list(eval_res["domKeys"])
        observed_target = eval_res["observedTarget"]
        end_fields = eval_res["endFields"]

        state_input_changed = bool(state_changed_keys and end_fields and dispatch_ok)
        dom_input_changed = bool(dom_changed_keys and dispatch_ok)
        canvas_ready = bool(canvas_ok and canvas_non_blank)
        # Never let an unrelated hidden/blank canvas veto a real, causally verified DOM/SVG observation.
        qualifying_state = bool(state_input_changed and (canvas_ready or not has_visible_canvas))
        qualifying_dom = bool(dom_input_changed)
        input_state_changed = bool(qualifying_state or qualifying_dom)

        changed_keys = list(state_changed_keys) + [f"dom:{k}" for k in dom_changed_keys]
        if qualifying_state and qualifying_dom:
            evidence_source = "state_hook+dom"
        elif qualifying_state:
            evidence_source = "state_hook"
        elif qualifying_dom:
            evidence_source = "dom"
        else:
            evidence_source = "none"

        if not errors_clean:
            verified_level = "none"
        elif input_state_changed:
            verified_level = "interaction_verified"
        elif canvas_ready:
            verified_level = "render_verified"
        else:
            verified_level = "browser_loaded"

        passed = bool(errors_clean and verified_level == "interaction_verified")
        passive_excluded = bool(causal_control["excludedPassiveKeys"])

        return {
            "ok": passed,
            "code": "" if passed else ("PASSIVE_DRIFT_EXCLUDED" if passive_excluded else "PROBE_FAILED"),
            "stage": "web.verify",
            "verifiedLevel": verified_level,
            "evidenceSource": evidence_source,
            "browserBinary": Path(browser_bin).name,
            "url": url,
            "hasCanvas": has_canvas,
            "hasVisibleCanvas": has_visible_canvas,
            "hasSvg": bool(before_val.get("hasSvg")),
            "canvasOk": canvas_ok,
            "canvasNonBlank": canvas_non_blank,
            "canvasSize": [int(before_val.get("width") or 0), int(before_val.get("height") or 0)],
            "beforeState": idle_s1,
            "requestedInputKey": requested_key,
            "inputKey": norm_key,
            "dispatchedInput": {"key": norm_key, "code": key_code, "windowsVirtualKeyCode": key_vk},
            "holdMs": hold_ms,
            "heldState": held,
            "expect": expect,
            "observedTarget": observed_target,
            "afterState": after_state,
            "beforeDom": dom_s1,
            "heldDom": dom_held,
            "afterDom": dom_after,
            "domChangedKeys": dom_changed_keys,
            "inputStateChanged": input_state_changed,
            "changedKeys": changed_keys,
            "causalControl": causal_control,
            "verificationAccounting": {
                "inputDispatched": bool(dispatch_ok),
                "requestedInputKey": requested_key,
                "dispatchedKey": {"key": norm_key, "code": key_code, "virtualKeyCode": key_vk},
                "observedChange": bool(input_state_changed),
                "observedTargetMatched": (bool(observed_target.get("matched")) if isinstance(observed_target, dict) else None),
                "causalControlRan": bool(causal_control["ran"]),
                "causalConfirmed": bool(input_state_changed and (not causal_control["ran"] or causal_control["shiftedProbeConfirmed"])),
                "userGoalVerdict": "requires_model_judgment",
            },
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
                        else (
                            f"Observed change in {', '.join(causal_control['excludedPassiveKeys'])} also occurred without input (passive timer/drift excluded)."
                            if passive_excluded
                            else (
                                "No qualifying input response observed in state or DOM/SVG. Inspect beforeState/heldState/beforeDom/heldDom or supply expect {path|selector, op}."
                                if (canvas_ready or not has_visible_canvas)
                                else "Canvas missing or blank in real browser."
                            )
                        )
                    )
                )
            ),
        }
    except (TimeoutError, socket.timeout, OSError, RuntimeError, EOFError) as exc:
        return {
            "ok": False,
            "code": "PROBE_TIMEOUT" if isinstance(exc, (TimeoutError, socket.timeout)) else "PROBE_FAILED",
            "stage": "web.verify",
            "phase": phase,
            "verifiedLevel": "none",
            "browserBinary": Path(browser_bin).name,
            "url": url,
            "jsErrors": [],
            "consoleErrors": [],
            "error": f"Headless browser verification failed at phase '{phase}': {exc}",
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
                proc.wait(timeout=2)
            except Exception:
                pass
        try:
            if proc.stderr is not None:
                proc.stderr.close()
        except Exception:
            pass
        shutil.rmtree(tmp_profile, ignore_errors=True)
