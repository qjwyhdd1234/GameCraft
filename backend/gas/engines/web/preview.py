"""Batch 4.0 W4 & W5: Isolated user preview server, ephemeral AI verify server, and honest headless browser verifier."""

from __future__ import annotations

import base64
from collections import deque
from dataclasses import dataclass, field
import functools
import http.server
import json
import math
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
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


from urllib.parse import parse_qs, unquote, urlsplit
from ..workspace_exec.runner import WindowsProcessJob
from .verification import (
    DEFAULT_LEASE_MANAGER,
    WebVerificationLease,
    WebVerificationLeaseManager,
    active_verification_leases,
    cleanup_profile_dir,
    terminate_process_tree as _terminate_process_tree,
)

_DEFAULT_MAX_ASSET_BYTES = int(os.environ.get("GAMECRAFT_WEB_MAX_ASSET_BYTES") or (16 * 1024 * 1024))
_STREAM_CHUNK_BYTES = 65536
_PREVIEW_METRICS_LOCK = threading.Lock()
_ACTIVE_PREVIEW_REQUESTS = 0
_ACTIVE_PREVIEW_SERVERS = 0


def active_preview_requests() -> int:
    with _PREVIEW_METRICS_LOCK:
        return _ACTIVE_PREVIEW_REQUESTS


def active_preview_servers() -> int:
    with _PREVIEW_METRICS_LOCK:
        return _ACTIVE_PREVIEW_SERVERS


class _BoundedPreviewHTTPServer(http.server.ThreadingHTTPServer):
    """Loopback ThreadingHTTPServer with bounded in-flight requests, disconnect safety, and byte accounting."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        RequestHandlerClass: Any,
        *,
        max_asset_bytes: int | None = None,
        max_concurrent_requests: int = 32,
    ) -> None:
        self.max_asset_bytes = max(1024, int(max_asset_bytes or _DEFAULT_MAX_ASSET_BYTES))
        self.max_concurrent_requests = max(2, int(max_concurrent_requests or 32))
        self.bytes_served = 0
        self._inflight_lock = threading.Lock()
        self._inflight_cond = threading.Condition(self._inflight_lock)
        self._inflight_count = 0
        self._gc_thread: threading.Thread | None = None
        super().__init__(server_address, RequestHandlerClass)
        global _ACTIVE_PREVIEW_SERVERS
        with _PREVIEW_METRICS_LOCK:
            _ACTIVE_PREVIEW_SERVERS += 1
        self._server_closed_counted = False

    def add_bytes_served(self, count: int) -> None:
        if count > 0:
            with self._inflight_lock:
                self.bytes_served += int(count)

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        global _ACTIVE_PREVIEW_REQUESTS
        with self._inflight_cond:
            if self._inflight_count >= self.max_concurrent_requests:
                try:
                    request.sendall(
                        b"HTTP/1.1 503 Service Unavailable\r\n"
                        b"Content-Type: application/json\r\n"
                        b"Connection: close\r\n\r\n"
                        b'{"ok":false,"code":"WEB_PREVIEW_OVERLOADED","error":"Too many concurrent preview requests."}'
                    )
                except OSError:
                    pass
                self.shutdown_request(request)
                return
            self._inflight_count += 1
        with _PREVIEW_METRICS_LOCK:
            _ACTIVE_PREVIEW_REQUESTS += 1
        try:
            super().process_request_thread(request, client_address)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            with _PREVIEW_METRICS_LOCK:
                _ACTIVE_PREVIEW_REQUESTS = max(0, _ACTIVE_PREVIEW_REQUESTS - 1)
            with self._inflight_cond:
                self._inflight_count = max(0, self._inflight_count - 1)
                self._inflight_cond.notify_all()

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError)):
            return
        super().handle_error(request, client_address)

    def wait_inflight(self, timeout: float = 2.0) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._inflight_cond:
            while self._inflight_count > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._inflight_cond.wait(timeout=min(remaining, 0.1))
            return True

    def server_close(self) -> None:
        global _ACTIVE_PREVIEW_SERVERS
        try:
            super().server_close()
        finally:
            if not getattr(self, "_server_closed_counted", False):
                self._server_closed_counted = True
                with _PREVIEW_METRICS_LOCK:
                    _ACTIVE_PREVIEW_SERVERS = max(0, _ACTIVE_PREVIEW_SERVERS - 1)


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
  const boundArtifactDigest = String(meta.artifactDigest || "");
  const boundLifecycleGen = Number(meta.lifecycleGen || 0);
  const boundInstanceKind = String(meta.instanceKind || "user_preview");
  const params = new URLSearchParams(window.location.search || "");
  const token = params.get("_g") || "";
  const heldKeys = new Map();
  const aiHeldKeys = new Map();
  const aiHeldPointers = new Map();
  const aiHeldTouches = new Map();
  let bridgeFrameSeq = 0;
  let userTakenOver = false;
  let pollStopped = false;
  let pollTimerId = null;
  let clientId = "cli_" + Math.random().toString(36).slice(2, 10) + "_" + Date.now().toString(36);
  let activePressTimers = new Set();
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
        bridgeFrameSeq += 1;
        window.parent.postMessage(
          Object.assign(
            {
              type: "gc_preview_event",
              token,
              event,
              ts: Date.now(),
              instanceKind: boundInstanceKind,
              projectId: boundProjectId,
              artifactId: boundArtifactId,
              artifactDigest: boundArtifactDigest,
              previewGeneration: boundLifecycleGen,
              frameId: `frm_${boundLifecycleGen}_${bridgeFrameSeq}`,
            },
            extra || {}
          ),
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
        releaseAiKeys();
        try { window.blur(); } catch (_) {}
        postTakeover(true, "escape_pressed");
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
    releaseAiKeys();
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

  const releaseAiKeys = () => {
    for (const tid of activePressTimers) {
      window.clearTimeout(tid);
    }
    activePressTimers.clear();
    const entries = Array.from(aiHeldKeys.values());
    aiHeldKeys.clear();
    const target = getInputTarget();
    for (const info of entries) {
      const kName = info.code || info.key;
      if (heldKeys.has(kName) || heldKeys.has(info.key)) continue;
      try {
        target.dispatchEvent(
          new KeyboardEvent("keyup", {
            key: info.key,
            code: info.code,
            keyCode: info.keyCode || 0,
            which: info.keyCode || 0,
            bubbles: true,
            cancelable: true,
          })
        );
      } catch (_) {}
    }
    aiHeldPointers.clear();
    aiHeldTouches.clear();
  };

  const getInputTarget = () => {
    const ae = document.activeElement;
    if (ae && ae !== document.body && ae !== document.documentElement) return ae;
    const c = document.querySelector("canvas");
    if (c) return c;
    return document.body || window;
  };

  const getViewportInfo = () => {
    const c = document.querySelector("canvas");
    const rect = c && c.getBoundingClientRect ? c.getBoundingClientRect() : null;
    const w = Math.max(0, Number(window.innerWidth || (document.documentElement && document.documentElement.clientWidth) || (rect && rect.width) || 0));
    const h = Math.max(0, Number(window.innerHeight || (document.documentElement && document.documentElement.clientHeight) || (rect && rect.height) || 0));
    return {
      width: w,
      height: h,
      dpr: Number(window.devicePixelRatio || 1),
      scale: 1,
      scrollX: Number(window.scrollX || 0),
      scrollY: Number(window.scrollY || 0),
      orientation: w >= h ? "landscape" : "portrait",
    };
  };

  const isFrameVisible = () => {
    if (document.visibilityState === "hidden") return false;
    const vp = getViewportInfo();
    return vp.width > 0 && vp.height > 0;
  };

  const bridgeFetch = (path, opts) => {
    try {
      return window.fetch(path, Object.assign({ credentials: "omit", cache: "no-store" }, opts || {}));
    } catch (_) {
      return Promise.reject(new Error("fetch_unavailable"));
    }
  };

  const postTakeover = (takenOver, reason) => {
    userTakenOver = Boolean(takenOver);
    if (userTakenOver) releaseAiKeys();
    bridgeFetch("/__gamecraft_bridge/takeover", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        clientId,
        takenOver: Boolean(takenOver),
        reason: String(reason || ""),
        generation: boundLifecycleGen,
        artifactDigest: boundArtifactDigest,
      }),
    }).catch(() => {});
  };

  const snapDiffers = (a, b) => {
    if (!a || !b) return false;
    if (a.canvas && b.canvas && a.canvas !== b.canvas) return true;
    const aDom = a.dom || {};
    const bDom = b.dom || {};
    for (const k of new Set([...Object.keys(aDom), ...Object.keys(bDom)])) {
      if (aDom[k] !== bDom[k]) return true;
    }
    const aSt = a.state || {};
    const bSt = b.state || {};
    for (const k of new Set([...Object.keys(aSt), ...Object.keys(bSt)])) {
      const leaf = k.split(".").pop().toLowerCase();
      if (TEMPORAL.has(leaf)) continue;
      if (aSt[k] !== bSt[k]) return true;
    }
    return false;
  };

  const sendAck = (payload) => {
    return bridgeFetch("/__gamecraft_bridge/ack", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(
        Object.assign(
          {
            clientId,
            generation: boundLifecycleGen,
            artifactDigest: boundArtifactDigest,
            viewport: getViewportInfo(),
            visible: isFrameVisible(),
            focusOwner: userTakenOver ? "user" : "ai",
          },
          payload || {}
        )
      ),
    }).catch(() => {});
  };

  const dispatchBridgeInput = (cmd) => {
    const seq = Number(cmd.seq || 0);
    const ev = cmd.event || {};
    const kind = String(ev.kind || "").toLowerCase();
    if (userTakenOver) {
      sendAck({ seq, dispatched: false, stateChanged: false, error: "INPUT_TAKEN_OVER" });
      return;
    }
    const beforeSnap = captureSnapshot();
    const target = getInputTarget();
    let dispatched = false;
    let errText = "";

    const finish = () => {
      window.setTimeout(() => {
        const afterSnap = captureSnapshot();
        const changed = snapDiffers(beforeSnap, afterSnap);
        sendAck({
          seq,
          dispatched,
          stateChanged: changed,
          stateSummary: afterSnap.state || {},
          domSummary: afterSnap.dom || {},
          canvasDigest: afterSnap.canvas || "",
          error: errText,
        });
        emitBridgeStatus({ lastClientAckSeq: seq, appStateChanged: changed });
      }, 25);
    };

    try {
      if (kind === "key_down" || kind === "key_up" || kind === "key_press") {
        const k = String(ev.key || "");
        const code = String(ev.code || k);
        const vk = Number(ev.vk || 0);
        const info = { key: k, code, keyCode: vk };
        const keyInit = { key: k, code, keyCode: vk, which: vk, bubbles: true, cancelable: true };
        if (kind === "key_down") {
          aiHeldKeys.set(code || k, info);
          target.dispatchEvent(new KeyboardEvent("keydown", keyInit));
          dispatched = true;
          finish();
        } else if (kind === "key_up") {
          aiHeldKeys.delete(code || k);
          target.dispatchEvent(new KeyboardEvent("keyup", keyInit));
          dispatched = true;
          finish();
        } else {
          const holdMs = Math.max(0, Math.min(1500, Number(ev.holdMs || 40)));
          aiHeldKeys.set(code || k, info);
          target.dispatchEvent(new KeyboardEvent("keydown", keyInit));
          dispatched = true;
          const tid = window.setTimeout(() => {
            activePressTimers.delete(tid);
            if (aiHeldKeys.has(code || k)) {
              aiHeldKeys.delete(code || k);
              if (!heldKeys.has(code || k) && !heldKeys.has(k)) {
                try {
                  target.dispatchEvent(new KeyboardEvent("keyup", keyInit));
                } catch (_) {}
              }
            }
            finish();
          }, holdMs);
          activePressTimers.add(tid);
        }
        return;
      }
      if (kind === "click" || kind === "pointer_down" || kind === "pointer_move" || kind === "pointer_up" || kind === "touch") {
        const cx = Number((cmd.mappedPoint && cmd.mappedPoint.localX) ?? ev.x ?? 0);
        const cy = Number((cmd.mappedPoint && cmd.mappedPoint.localY) ?? ev.y ?? 0);
        const ptrInit = { clientX: cx, clientY: cy, bubbles: true, cancelable: true, button: Number(ev.button || 0) };
        const ptrTarget = (document.elementFromPoint && document.elementFromPoint(cx, cy)) || target;
        if (kind === "click") {
          ptrTarget.dispatchEvent(new MouseEvent("pointerdown", ptrInit));
          ptrTarget.dispatchEvent(new MouseEvent("mousedown", ptrInit));
          ptrTarget.dispatchEvent(new MouseEvent("pointerup", ptrInit));
          ptrTarget.dispatchEvent(new MouseEvent("mouseup", ptrInit));
          ptrTarget.dispatchEvent(new MouseEvent("click", ptrInit));
        } else if (kind === "pointer_down" || kind === "touch") {
          aiHeldPointers.set(Number(ev.pointerId || 1), { x: cx, y: cy });
          ptrTarget.dispatchEvent(new MouseEvent("pointerdown", ptrInit));
          ptrTarget.dispatchEvent(new MouseEvent("mousedown", ptrInit));
          if (kind === "touch") {
            ptrTarget.dispatchEvent(new MouseEvent("pointerup", ptrInit));
            ptrTarget.dispatchEvent(new MouseEvent("mouseup", ptrInit));
            aiHeldPointers.delete(Number(ev.pointerId || 1));
          }
        } else if (kind === "pointer_move") {
          ptrTarget.dispatchEvent(new MouseEvent("pointermove", ptrInit));
          ptrTarget.dispatchEvent(new MouseEvent("mousemove", ptrInit));
        } else if (kind === "pointer_up") {
          aiHeldPointers.delete(Number(ev.pointerId || 1));
          ptrTarget.dispatchEvent(new MouseEvent("pointerup", ptrInit));
          ptrTarget.dispatchEvent(new MouseEvent("mouseup", ptrInit));
        }
        dispatched = true;
        finish();
        return;
      }
      if (kind === "scroll" || kind === "wheel") {
        target.dispatchEvent(new WheelEvent("wheel", { deltaX: Number(ev.deltaX || 0), deltaY: Number(ev.deltaY || 0), bubbles: true, cancelable: true }));
        dispatched = true;
        finish();
        return;
      }
      errText = "unsupported_input_kind";
      finish();
    } catch (exc) {
      errText = String((exc && exc.message) || exc || "dispatch_failed");
      releaseAiKeys();
      finish();
    }
  };

  const pollBridge = () => {
    if (pollStopped || !boundProjectId) return;
    const qs = `?clientId=${encodeURIComponent(clientId)}&generation=${encodeURIComponent(String(boundLifecycleGen))}`;
    bridgeFetch("/__gamecraft_bridge/poll" + qs, { method: "GET" })
      .then((resp) => {
        if (resp.status === 409 || resp.status === 404) {
          pollStopped = true;
          return null;
        }
        return resp.json();
      })
      .then((data) => {
        if (!data || pollStopped) return;
        if (typeof data.userTakenOver === "boolean") {
          userTakenOver = data.userTakenOver;
        }
        if (data.releaseAiInputs) {
          releaseAiKeys();
        }
        const cmds = Array.isArray(data.commands) ? data.commands : [];
        for (const cmd of cmds) {
          if (!cmd || typeof cmd !== "object") continue;
          if (cmd.kind === "release_ai_inputs") {
            releaseAiKeys();
          } else if (cmd.kind === "input") {
            dispatchBridgeInput(cmd);
          }
        }
        if (!pollStopped) {
          pollTimerId = window.setTimeout(pollBridge, 30);
        }
      })
      .catch(() => {
        if (!pollStopped) {
          pollTimerId = window.setTimeout(pollBridge, 250);
        }
      });
  };

  const registerBridgeClient = () => {
    if (!boundProjectId || pollStopped) return;
    const snap = captureSnapshot();
    bridgeFrameSeq += 1;
    bridgeFetch("/__gamecraft_bridge/register", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        clientId,
        projectId: boundProjectId,
        instanceKind: boundInstanceKind,
        artifactDigest: boundArtifactDigest,
        previewGeneration: boundLifecycleGen,
        viewport: getViewportInfo(),
        visible: isFrameVisible(),
        focused: typeof document.hasFocus === "function" ? document.hasFocus() : true,
        pageUrl: String(window.location.href || ""),
        frameId: `frm_${boundLifecycleGen}_${bridgeFrameSeq}`,
        canvasDigest: snap.canvas || "",
        stateSummary: snap.state || {},
      }),
    })
      .then((resp) => (resp.ok ? resp.json() : null))
      .then((data) => {
        if (data && data.ok) {
          userTakenOver = Boolean(data.userTakenOver);
          emitBridgeStatus({ clientId });
          if (!pollTimerId) pollBridge();
        } else {
          window.setTimeout(registerBridgeClient, 300);
        }
      })
      .catch(() => {});
  };

  window.addEventListener("beforeunload", () => {
    pollStopped = true;
    if (pollTimerId) window.clearTimeout(pollTimerId);
    releaseAiKeys();
  });

  const emitBridgeStatus = (extra) => {
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage(
          Object.assign(
            {
              type: "gamecraft:preview_bridge_status",
              projectId: boundProjectId,
              artifactDigest: boundArtifactDigest,
              previewGeneration: boundLifecycleGen,
              pageConnected: true,
              frameVisible: isFrameVisible(),
              focusOwner: userTakenOver ? "user" : "ai",
              userTakenOver,
              viewport: getViewportInfo(),
            },
            extra || {}
          ),
          "*"
        );
      }
    } catch (_) {}
  };

  window.addEventListener("message", (ev) => {
    const data = ev && ev.data;
    if (!data || typeof data !== "object") return;
    if (data.type === "gamecraft:takeover") {
      postTakeover(Boolean(data.takenOver), data.reason || "host_takeover");
      emitBridgeStatus();
      return;
    }
    if (data.type !== "gc_preview_cmd") return;
    if (token && data.token && data.token !== token) return;
    if (data.cmd === "release_keys") {
      releaseAllKeys();
    } else if (data.cmd === "release_ai_keys") {
      releaseAiKeys();
    } else if (data.cmd === "set_takeover") {
      postTakeover(Boolean(data.takenOver), data.reason || "host_cmd");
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
    registerBridgeClient();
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
    bridge_controller: Any = None
    _BRIDGE_SCRIPTS = ("/__gc_preview_bridge.js", "/__gamecraft_bridge.js")
    _BRIDGE_API_PREFIX = "/__gamecraft_bridge/"

    def _bridge_payload(self) -> bytes:
        meta_obj = self.bridge_meta if isinstance(self.bridge_meta, dict) else {}
        prefix = f"window.__GC_PREVIEW_META__={json.dumps(meta_obj, ensure_ascii=False)};\n".encode("utf-8")
        return prefix + _PREVIEW_BRIDGE_JS

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length < 0 or length > 128 * 1024:
            return None
        if length == 0:
            return {}
        try:
            raw = self.rfile.read(length)
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None

    def _is_forbidden_path(self) -> bool:
        raw_path = urlsplit(self.path).path
        if raw_path in self._BRIDGE_SCRIPTS or raw_path.startswith(self._BRIDGE_API_PREFIX):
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

    def do_OPTIONS(self) -> None:
        req_path = urlsplit(self.path).path
        if not (self.inject_preview_bridge and req_path.startswith(self._BRIDGE_API_PREFIX)):
            self.send_error(405, "Method Not Allowed")
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:
        req_path = urlsplit(self.path).path
        if not (self.inject_preview_bridge and self.bridge_controller is not None and req_path.startswith(self._BRIDGE_API_PREFIX)):
            self.send_error(404, "Not Found")
            return
        body = self._read_json_body()
        if body is None:
            self._send_json(400, {"ok": False, "code": "INVALID_ARGUMENT", "error": "Invalid JSON body."})
            return
        meta = self.bridge_meta if isinstance(self.bridge_meta, dict) else {}
        pid = str(meta.get("projectId") or "")
        gen = int(meta.get("lifecycleGen") or 0)
        digest = str(meta.get("artifactDigest") or "")
        if req_path == "/__gamecraft_bridge/register":
            code, resp = self.bridge_controller._bridge_register(project_id=pid, session_gen=gen, session_digest=digest, payload=body)
            self._send_json(code, resp)
            return
        if req_path == "/__gamecraft_bridge/ack":
            code, resp = self.bridge_controller._bridge_ack(project_id=pid, session_gen=gen, session_digest=digest, payload=body)
            self._send_json(code, resp)
            return
        if req_path == "/__gamecraft_bridge/takeover":
            code, resp = self.bridge_controller._bridge_takeover(project_id=pid, session_gen=gen, payload=body)
            self._send_json(code, resp)
            return
        self._send_json(404, {"ok": False, "error": "Unknown bridge endpoint."})

    def _max_asset_bytes(self) -> int:
        return int(getattr(self.server, "max_asset_bytes", _DEFAULT_MAX_ASSET_BYTES))

    def _resolve_static_file(self) -> Path | None:
        req_path = unquote(urlsplit(self.path).path).lstrip("/")
        target = (Path(self.directory) / req_path).resolve()
        if target.is_dir():
            idx = target / "index.html"
            if idx.is_file():
                return idx
            return None
        return target if target.is_file() else None

    def _reject_if_oversized(self, target: Path | None) -> bool:
        if target is None:
            return False
        try:
            size = int(target.stat().st_size)
        except OSError:
            return False
        limit = self._max_asset_bytes()
        if size > limit:
            self._send_json(
                413,
                {
                    "ok": False,
                    "code": "WEB_ASSET_TOO_LARGE",
                    "maxBytes": limit,
                    "actualBytes": size,
                    "error": f"Static asset exceeds limit ({size} > {limit} bytes).",
                },
            )
            return True
        return False

    def copyfile(self, source: Any, outputfile: Any) -> None:
        limit = self._max_asset_bytes()
        copied = 0
        try:
            while True:
                chunk = source.read(_STREAM_CHUNK_BYTES)
                if not chunk:
                    break
                copied += len(chunk)
                if copied > limit:
                    break
                outputfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            adder = getattr(self.server, "add_bytes_served", None)
            if callable(adder):
                adder(copied)

    def do_HEAD(self) -> None:
        if self._is_forbidden_path():
            self.send_error(403, "Forbidden")
            return
        if urlsplit(self.path).path in self._BRIDGE_SCRIPTS and self.inject_preview_bridge:
            bridge_bytes = self._bridge_payload()
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(bridge_bytes)))
            self.end_headers()
            return
        if self._reject_if_oversized(self._resolve_static_file()):
            return
        try:
            super().do_HEAD()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def do_GET(self) -> None:
        if self._is_forbidden_path():
            self.send_error(403, "Forbidden")
            return
        parsed = urlsplit(self.path)
        req_path = parsed.path
        if req_path in self._BRIDGE_SCRIPTS and self.inject_preview_bridge:
            bridge_bytes = self._bridge_payload()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript; charset=utf-8")
                self.send_header("Content-Length", str(len(bridge_bytes)))
                self.end_headers()
                self.wfile.write(bridge_bytes)
                adder = getattr(self.server, "add_bytes_served", None)
                if callable(adder):
                    adder(len(bridge_bytes))
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            return
        if req_path == "/__gamecraft_bridge/poll" and self.inject_preview_bridge and self.bridge_controller is not None:
            qs = parse_qs(parsed.query)
            client_id = str((qs.get("clientId") or [""])[0])
            try:
                cli_gen = int((qs.get("generation") or ["0"])[0])
            except ValueError:
                cli_gen = -1
            meta = self.bridge_meta if isinstance(self.bridge_meta, dict) else {}
            pid = str(meta.get("projectId") or "")
            gen = int(meta.get("lifecycleGen") or 0)
            digest = str(meta.get("artifactDigest") or "")
            code, resp = self.bridge_controller._bridge_poll(
                project_id=pid,
                session_gen=gen,
                session_digest=digest,
                client_id=client_id,
                client_gen=cli_gen,
            )
            self._send_json(code, resp)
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
                if self._reject_if_oversized(idx):
                    return
                html_text = idx.read_text(encoding="utf-8", errors="replace")
                tag = '<script src="/__gamecraft_bridge.js"></script>\n  <script src="/__gc_preview_bridge.js"></script>'
                if "<head>" in html_text:
                    html_text = html_text.replace("<head>", f"<head>\n  {tag}", 1)
                elif "<HEAD>" in html_text:
                    html_text = html_text.replace("<HEAD>", f"<HEAD>\n  {tag}", 1)
                else:
                    html_text = tag + "\n" + html_text
                payload = html_text.encode("utf-8")
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    adder = getattr(self.server, "add_bytes_served", None)
                    if callable(adder):
                        adder(len(payload))
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                return
        if self._reject_if_oversized(self._resolve_static_file()):
            return
        try:
            super().do_GET()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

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
    build_request_id: str = ""
    preview_session_id: str = field(default_factory=lambda: f"psess_{uuid.uuid4().hex[:10]}")
    instance_kind: str = "user_preview"
    started_at: float = field(default_factory=time.time)
    logs: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=200))

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/index.html"


@dataclass
class _ProjectWebState:
    input_owner: str = "none"
    input_epoch: int = 0
    input_seq: int = 0
    build_seq: int = 0
    control_epoch: int = 0
    latest_artifact_id: str = ""
    latest_source_revision: str = ""
    latest_artifact_digest: str = ""
    latest_build_request_id: str = ""
    last_build_error: str = ""
    last_build_failed: bool = False
    last_failed_source_revision: str = ""
    last_export_zip_path: str = ""
    build_history: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=20))
    frame_seq: int = 0
    latest_frame_id: str = ""
    latest_frame: dict[str, Any] = field(default_factory=dict)
    latest_verify: dict[str, Any] = field(default_factory=dict)
    viewport: dict[str, Any] = field(
        default_factory=lambda: {
            "width": 800,
            "height": 600,
            "dpr": 1.0,
            "scale": 1.0,
            "scrollX": 0.0,
            "scrollY": 0.0,
            "iframeOffsetX": 0.0,
            "iframeOffsetY": 0.0,
            "orientation": "landscape",
        }
    )
    window_focused: bool = True
    window_occluded: bool = False
    active_window: bool = True
    ai_held_keys: dict[str, dict[str, Any]] = field(default_factory=dict)
    ai_held_pointers: dict[int, dict[str, Any]] = field(default_factory=dict)
    ai_held_touches: dict[int, dict[str, Any]] = field(default_factory=dict)
    user_held_keys: set[str] = field(default_factory=set)
    user_taken_over: bool = False
    takeover_reason: str = ""
    clients: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending_commands: deque[dict[str, Any]] = field(default_factory=deque)
    pending_acks: dict[int, dict[str, Any]] = field(default_factory=dict)
    last_client_ack_seq: int = 0
    release_ai_pending: bool = False
    external_window_proc: subprocess.Popen | None = None
    external_window_job: WindowsProcessJob | None = None
    external_window_profile: str = ""


def _browser_process_group_options() -> dict[str, Any]:
    # The tree terminator must never signal GameCraft's own process group.
    if sys.platform == "win32":
        return {"creationflags": (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )}
    return {"start_new_session": True}


def _cleanup_isolated_window(st: _ProjectWebState) -> bool:
    """Release resources in order. Retain failed steps for the next stop/reopen."""
    try:
        if st.external_window_job is not None:
            # A launcher can exit before its renderers. Keep the job until
            # stop, then wait on the original process or use the group fallback.
            st.external_window_job.close()
            st.external_window_job = None
        if st.external_window_proc is not None:
            stopped, _ = _terminate_process_tree(st.external_window_proc)
            if not stopped:
                return False
            st.external_window_proc = None
        if st.external_window_profile:
            removed, _ = cleanup_profile_dir(st.external_window_profile)
            if not removed:
                return False
            st.external_window_profile = ""
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return False
    return True


_BRIDGE_CLIENT_STALE_SECONDS = 5.0


_ALLOWED_INPUT_KINDS: frozenset[str] = frozenset(
    {
        "key_down",
        "key_up",
        "key_press",
        "click",
        "pointer_down",
        "pointer_move",
        "pointer_up",
        "touch",
        "scroll",
        "wheel",
    }
)
_FORBIDDEN_INPUT_KEYS: frozenset[str] = frozenset(
    {"script", "js", "code_eval", "eval", "expression", "url", "href", "command", "shell"}
)
_SELF_REPORT_KEYS: frozenset[str] = frozenset(
    {"pass", "passed", "verdict", "testpass", "testpassed", "testresult", "selfreport", "result", "verified"}
)
_SELF_REPORT_PASS_VALUES: frozenset[str] = frozenset(
    {"pass", "passed", "true", "ok", "success", "verified", "win"}
)


def map_client_point_to_logical(
    *,
    x: float,
    y: float,
    content_rect: dict[str, Any] | None = None,
    logical_size: dict[str, Any] | None = None,
    viewport: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Convert client coordinates into target logical coordinates with DPR/zoom/scroll/iframe/letterbox guards."""
    try:
        fx = float(x)
        fy = float(y)
    except (TypeError, ValueError):
        return {"ok": False, "code": "INVALID_ARGUMENT", "reason": "invalid_coordinates", "error": "x and y must be finite numbers."}
    if not (math.isfinite(fx) and math.isfinite(fy)):
        return {"ok": False, "code": "INVALID_ARGUMENT", "reason": "non_finite_coordinates", "error": "Coordinates must be finite."}

    vp = viewport if isinstance(viewport, dict) else {}
    try:
        dpr = float(vp.get("dpr", 1.0) or 1.0)
        scale = float(vp.get("scale", vp.get("zoom", 1.0)) or 1.0)
        scroll_x = float(vp.get("scrollX", 0.0) or 0.0)
        scroll_y = float(vp.get("scrollY", 0.0) or 0.0)
        iframe_ox = float(vp.get("iframeOffsetX", 0.0) or 0.0)
        iframe_oy = float(vp.get("iframeOffsetY", 0.0) or 0.0)
    except (TypeError, ValueError):
        return {"ok": False, "code": "INVALID_ARGUMENT", "reason": "invalid_viewport", "error": "Invalid viewport transform numbers."}
    if dpr <= 0 or scale <= 0 or not all(math.isfinite(v) for v in (dpr, scale, scroll_x, scroll_y, iframe_ox, iframe_oy)):
        return {"ok": False, "code": "INVALID_ARGUMENT", "reason": "invalid_viewport_scale", "error": "Viewport dpr/scale must be positive finite numbers."}

    rect = content_rect if isinstance(content_rect, dict) else {}
    rx = float(rect.get("x", 0.0) or 0.0)
    ry = float(rect.get("y", 0.0) or 0.0)
    rw = float(rect.get("width", vp.get("width", 800.0)) or 0.0)
    rh = float(rect.get("height", vp.get("height", 600.0)) or 0.0)
    if rw <= 0 or rh <= 0 or not all(math.isfinite(v) for v in (rx, ry, rw, rh)):
        return {"ok": False, "code": "INPUT_TAKEN_OVER", "reason": "empty_content_rect", "error": "Target content rectangle is empty or invalid."}

    # Convert into iframe-local CSS coordinates taking scroll and zoom scale into account.
    local_x = (fx - iframe_ox + scroll_x) / scale
    local_y = (fy - iframe_oy + scroll_y) / scale

    # Check outer content bounds first (outside viewport / container).
    if local_x < rx or local_x > (rx + rw) or local_y < ry or local_y > (ry + rh):
        return {
            "ok": False,
            "code": "INPUT_TAKEN_OVER",
            "reason": "outside_content_rect",
            "error": f"Point ({fx}, {fy}) is outside target content rect.",
            "localX": round(local_x, 3),
            "localY": round(local_y, 3),
        }

    # If explicit letterbox inner render rect is provided, reject clicks inside the black bars.
    lb = vp.get("letterbox")
    eff_x, eff_y, eff_w, eff_h = rx, ry, rw, rh
    if isinstance(lb, dict) and {"x", "y", "width", "height"} <= set(lb.keys()):
        lb_x = float(lb.get("x", 0.0) or 0.0)
        lb_y = float(lb.get("y", 0.0) or 0.0)
        lb_w = float(lb.get("width", 0.0) or 0.0)
        lb_h = float(lb.get("height", 0.0) or 0.0)
        if lb_w <= 0 or lb_h <= 0:
            return {"ok": False, "code": "INPUT_TAKEN_OVER", "reason": "letterbox", "error": "Letterbox inner render rect is empty."}
        if local_x < lb_x or local_x > (lb_x + lb_w) or local_y < lb_y or local_y > (lb_y + lb_h):
            return {
                "ok": False,
                "code": "INPUT_TAKEN_OVER",
                "reason": "letterbox",
                "error": f"Point ({fx}, {fy}) falls inside letterbox margin and was rejected.",
                "localX": round(local_x, 3),
                "localY": round(local_y, 3),
            }
        eff_x, eff_y, eff_w, eff_h = lb_x, lb_y, lb_w, lb_h

    log_cfg = logical_size if isinstance(logical_size, dict) else {}
    lw = float(log_cfg.get("width", eff_w) or eff_w)
    lh = float(log_cfg.get("height", eff_h) or eff_h)
    if lw <= 0 or lh <= 0:
        return {"ok": False, "code": "INVALID_ARGUMENT", "reason": "invalid_logical_size", "error": "Logical size must be positive."}

    nx = (local_x - eff_x) / eff_w
    ny = (local_y - eff_y) / eff_h
    logical_x = nx * lw
    logical_y = ny * lh
    orientation = str(vp.get("orientation") or ("landscape" if rw >= rh else "portrait"))

    return {
        "ok": True,
        "clientX": fx,
        "clientY": fy,
        "localX": round(local_x, 3),
        "localY": round(local_y, 3),
        "normalizedX": round(nx, 6),
        "normalizedY": round(ny, 6),
        "logicalX": round(logical_x, 3),
        "logicalY": round(logical_y, 3),
        "devicePixelX": round(logical_x * dpr, 3),
        "devicePixelY": round(logical_y * dpr, 3),
        "dpr": dpr,
        "scale": scale,
        "orientation": orientation,
    }


def _is_self_report_value(val: Any) -> bool:
    if isinstance(val, bool):
        return val is True
    if isinstance(val, str):
        return val.strip().lower() in _SELF_REPORT_PASS_VALUES
    return False


def evaluate_verify_verdict(
    *,
    errors_clean: bool,
    input_dispatched: bool,
    state_changed_keys: list[str] | None = None,
    dom_changed_keys: list[str] | None = None,
    after_state: dict[str, Any] | None = None,
    after_dom: dict[str, Any] | None = None,
    expect: dict[str, Any] | None = None,
    observed_target: dict[str, Any] | None = None,
    before_frame_id: str = "",
    after_frame_id: str = "",
    expected_artifact_digest: str = "",
    actual_artifact_digest: str = "",
    expected_preview_generation: int | None = None,
    actual_preview_generation: int | None = None,
    passive_excluded: bool = False,
    canvas_ready: bool = False,
) -> dict[str, Any]:
    """Strict host-side verification verdict guard (T47).

    Rejects:
    - stale frame / mismatched artifact digest or preview generation
    - missing input dispatch
    - runtime/console/404 errors
    - forged self-reported PASS constants without real game state/DOM delta
    - silent identical frames (no observed change)
    - unmet explicit expect target (e.g. opposite direction)
    """
    st_keys = [str(k) for k in (state_changed_keys or [])]
    dm_keys = [str(k) for k in (dom_changed_keys or [])]
    flat_after = _flatten_state(after_state) if isinstance(after_state, dict) else {}
    dom_after = after_dom if isinstance(after_dom, dict) else {}

    if expected_artifact_digest and actual_artifact_digest and expected_artifact_digest != actual_artifact_digest:
        return {"ok": False, "code": "STALE_REVISION", "reason": "artifact_digest_mismatch", "verifiedLevel": "none"}
    if (
        expected_preview_generation is not None
        and actual_preview_generation is not None
        and int(expected_preview_generation) != int(actual_preview_generation)
    ):
        return {"ok": False, "code": "STALE_FRAME", "reason": "preview_generation_mismatch", "verifiedLevel": "none"}
    if before_frame_id and after_frame_id and before_frame_id == after_frame_id:
        return {"ok": False, "code": "STALE_FRAME", "reason": "stale_frame_reused", "verifiedLevel": "none"}
    if not errors_clean:
        return {"ok": False, "code": "PROBE_FAILED", "reason": "runtime_errors", "verifiedLevel": "none"}
    if not input_dispatched:
        return {
            "ok": False,
            "code": "UNVERIFIED",
            "reason": "input_not_dispatched",
            "verifiedLevel": "render_verified" if canvas_ready else "browser_loaded",
        }

    # Check if every claimed change is solely a self-reported PASS/result flag.
    real_state_keys = [
        k for k in st_keys
        if not (k.rsplit(".", 1)[-1].lower() in _SELF_REPORT_KEYS and _is_self_report_value(flat_after.get(k)))
    ]
    real_dom_keys = [
        k for k in dm_keys
        if not (k.lstrip("#.").lower() in _SELF_REPORT_KEYS and _is_self_report_value(dom_after.get(k)))
    ]
    had_any_key = bool(st_keys or dm_keys)
    self_report_only = had_any_key and not (real_state_keys or real_dom_keys)

    if self_report_only:
        return {
            "ok": False,
            "code": "UNVERIFIED",
            "reason": "self_reported_pass_rejected",
            "verifiedLevel": "render_verified" if canvas_ready else "browser_loaded",
        }

    # Detect static self-reported PASS constants when no real change occurred.
    static_self_report = False
    if not real_state_keys and not real_dom_keys:
        for k, v in flat_after.items():
            if k.rsplit(".", 1)[-1].lower() in _SELF_REPORT_KEYS and _is_self_report_value(v):
                static_self_report = True
                break
        if not static_self_report:
            for k, v in dom_after.items():
                if k.lstrip("#.").lower() in _SELF_REPORT_KEYS and _is_self_report_value(v):
                    static_self_report = True
                    break
    if static_self_report:
        return {
            "ok": False,
            "code": "UNVERIFIED",
            "reason": "self_reported_pass_constant",
            "verifiedLevel": "render_verified" if canvas_ready else "browser_loaded",
        }

    if isinstance(expect, dict) and isinstance(observed_target, dict) and not observed_target.get("matched"):
        return {
            "ok": False,
            "code": "PASSIVE_DRIFT_EXCLUDED" if passive_excluded else "PROBE_FAILED",
            "reason": "expect_not_matched",
            "verifiedLevel": "render_verified" if canvas_ready else "browser_loaded",
        }

    if not (real_state_keys or real_dom_keys):
        return {
            "ok": False,
            "code": "PASSIVE_DRIFT_EXCLUDED" if passive_excluded else "PROBE_FAILED",
            "reason": "passive_drift_excluded" if passive_excluded else "no_observed_change",
            "verifiedLevel": "render_verified" if canvas_ready else "browser_loaded",
        }

    return {"ok": True, "code": "", "reason": "", "verifiedLevel": "interaction_verified"}


def start_ephemeral_preview(
    serve_dir: str | Path,
    *,
    max_asset_bytes: int | None = None,
    max_concurrent_requests: int = 32,
) -> tuple[str, _BoundedPreviewHTTPServer]:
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
    server = _BoundedPreviewHTTPServer(
        ("127.0.0.1", 0),
        bound_handler,
        max_asset_bytes=max_asset_bytes,
        max_concurrent_requests=max_concurrent_requests,
    )
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    server._gc_thread = thread
    thread.start()
    return f"http://127.0.0.1:{port}/index.html", server


def stop_ephemeral_preview(server: Any, *, inflight_timeout: float = 2.0) -> dict[str, Any]:
    """Deterministically shut down an ephemeral preview server and wait for active requests."""
    if server is None:
        return {"ok": True, "bytesServed": 0, "inflightDrained": True}
    drained = True
    try:
        server.shutdown()
    except Exception:
        pass
    waiter = getattr(server, "wait_inflight", None)
    if callable(waiter):
        try:
            drained = bool(waiter(timeout=inflight_timeout))
        except Exception:
            drained = False
    try:
        server.server_close()
    except Exception:
        pass
    thr = getattr(server, "_gc_thread", None)
    if isinstance(thr, threading.Thread) and thr.is_alive():
        thr.join(timeout=1.5)
    return {
        "ok": True,
        "bytesServed": int(getattr(server, "bytes_served", 0)),
        "inflightDrained": drained,
    }


class WebPreviewManager:
    """Manages isolated per-project loopback HTTP user-play preview servers, input takeover, and build ordering."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._poll_cond = threading.Condition(self._lock)
        self._sessions: dict[str, _PreviewSession] = {}
        self._generations: dict[str, int] = {}
        self._states: dict[str, _ProjectWebState] = {}

    def _active_client_locked(self, st: _ProjectWebState, sess: _PreviewSession | None, gen: int,
                              *, prune: bool = True) -> dict[str, Any] | None:
        if sess is None or not sess.thread.is_alive():
            return None
        now = time.time()
        best: dict[str, Any] | None = None
        for cid, info in list(st.clients.items()):
            if now - float(info.get("lastSeenAt") or 0.0) > _BRIDGE_CLIENT_STALE_SECONDS:
                if prune:
                    st.clients.pop(cid, None)
                continue
            if int(info.get("generation") or 0) != gen:
                continue
            exp_dig = str(sess.artifact_digest or "")
            cli_dig = str(info.get("artifactDigest") or "")
            if exp_dig and cli_dig and cli_dig != exp_dig:
                continue
            if best is None or float(info.get("lastSeenAt") or 0.0) > float(best.get("lastSeenAt") or 0.0):
                best = info
        return best

    def _fail_pending_acks_locked(self, st: _ProjectWebState, error_code: str, error_msg: str) -> None:
        for seq, waiter in list(st.pending_acks.items()):
            if waiter.get("ack") is None:
                waiter["ack"] = {
                    "seq": seq,
                    "dispatched": False,
                    "stateChanged": False,
                    "error": error_msg,
                    "errorCode": error_code,
                }
            waiter["event"].set()
        st.pending_acks.clear()
        st.pending_commands.clear()

    def _bridge_register(
        self,
        *,
        project_id: str,
        session_gen: int,
        session_digest: str,
        payload: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        pid = str(project_id or "").strip()
        cli_id = str(payload.get("clientId") or "").strip()
        if not pid or not cli_id:
            return 400, {"ok": False, "code": "INVALID_ARGUMENT", "error": "clientId and projectId are required."}
        cli_gen = int(payload.get("previewGeneration") or 0)
        cli_dig = str(payload.get("artifactDigest") or "")
        with self._lock:
            st = self._state(pid)
            sess = self._sessions.get(pid)
            cur_gen = self._generations.get(pid, 0)
            if sess is None or cur_gen != session_gen or cli_gen != cur_gen:
                return 409, {"ok": False, "code": "STALE_FRAME", "error": "Preview generation mismatch."}
            if session_digest and cli_dig and cli_dig != session_digest:
                return 409, {"ok": False, "code": "STALE_REVISION", "error": "Artifact digest mismatch."}
            vp_in = payload.get("viewport")
            if isinstance(vp_in, dict):
                st.viewport = {**st.viewport, **vp_in}
            now = time.time()
            frame_id = str(payload.get("frameId") or "").strip()
            if not frame_id or frame_id == st.latest_frame_id:
                st.frame_seq += 1
                frame_id = f"frm_{cur_gen}_{st.frame_seq}"
            else:
                parts = frame_id.rsplit("_", 1)
                if len(parts) == 2 and parts[1].isdigit():
                    st.frame_seq = max(st.frame_seq, int(parts[1]))
            visible = bool(payload.get("visible", True))
            focused = bool(payload.get("focused", True))
            state_summary = payload.get("stateSummary") if isinstance(payload.get("stateSummary"), dict) else {}
            st.clients[cli_id] = {
                "clientId": cli_id,
                "projectId": pid,
                "instanceKind": str(payload.get("instanceKind") or "user_preview"),
                "generation": cur_gen,
                "artifactDigest": cli_dig or session_digest,
                "viewport": dict(st.viewport),
                "visible": visible,
                "focused": focused,
                "pageUrl": str(payload.get("pageUrl") or ""),
                "frameId": frame_id,
                "canvasDigest": str(payload.get("canvasDigest") or ""),
                "stateSummary": state_summary,
                "lastSeenAt": now,
            }
            st.latest_frame_id = frame_id
            st.latest_frame = {
                "instanceKind": "user_preview",
                "projectId": pid,
                "artifactId": sess.artifact_id,
                "artifactDigest": sess.artifact_digest,
                "sourceRevision": sess.source_revision,
                "previewSessionId": sess.preview_session_id,
                "previewGeneration": cur_gen,
                "frameId": frame_id,
                "evidenceId": "",
                "viewport": dict(st.viewport),
                "renderRect": {
                    "x": 0,
                    "y": 0,
                    "width": st.viewport.get("width", 0),
                    "height": st.viewport.get("height", 0),
                },
                "visibleLayers": ["preview_surface"] if visible else [],
                "focusOwner": st.input_owner,
                "imageAttached": False,
                "visualReadClaimAllowed": False,
                "domSummary": {},
                "stateSummary": state_summary,
                "capturedAt": now,
            }
            return 200, {
                "ok": True,
                "clientId": cli_id,
                "projectId": pid,
                "previewGeneration": cur_gen,
                "artifactDigest": sess.artifact_digest,
                "userTakenOver": st.user_taken_over,
                "focusOwner": st.input_owner,
                "serverTime": now,
            }

    def _bridge_poll(
        self,
        *,
        project_id: str,
        session_gen: int,
        session_digest: str,
        client_id: str,
        client_gen: int,
    ) -> tuple[int, dict[str, Any]]:
        pid = str(project_id or "").strip()
        cli_id = str(client_id or "").strip()
        with self._poll_cond:
            st = self._state(pid)
            sess = self._sessions.get(pid)
            cur_gen = self._generations.get(pid, 0)
            if sess is None or cur_gen != session_gen or client_gen != cur_gen:
                return 409, {"ok": False, "code": "STALE_FRAME", "error": "Preview generation ended."}
            if cli_id and cli_id in st.clients:
                st.clients[cli_id]["lastSeenAt"] = time.time()
            if not st.pending_commands and not st.release_ai_pending:
                self._poll_cond.wait(timeout=0.35)
                sess = self._sessions.get(pid)
                cur_gen = self._generations.get(pid, 0)
                if sess is None or cur_gen != session_gen:
                    return 409, {"ok": False, "code": "STALE_FRAME", "error": "Preview generation ended."}
            if cli_id and cli_id in st.clients:
                st.clients[cli_id]["lastSeenAt"] = time.time()
            cmds: list[dict[str, Any]] = []
            while st.pending_commands:
                nxt = st.pending_commands[0]
                target_cid = str(nxt.get("targetClientId") or "")
                if target_cid and cli_id and target_cid != cli_id:
                    break
                cmds.append(st.pending_commands.popleft())
            rel_flag = bool(st.release_ai_pending)
            st.release_ai_pending = False
            return 200, {
                "ok": True,
                "userTakenOver": st.user_taken_over,
                "focusOwner": st.input_owner,
                "releaseAiInputs": rel_flag,
                "commands": cmds,
            }

    def _bridge_ack(
        self,
        *,
        project_id: str,
        session_gen: int,
        session_digest: str,
        payload: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        pid = str(project_id or "").strip()
        cli_id = str(payload.get("clientId") or "").strip()
        seq = int(payload.get("seq") or 0)
        cli_gen = int(payload.get("generation") or 0)
        cli_dig = str(payload.get("artifactDigest") or "")
        with self._lock:
            st = self._state(pid)
            sess = self._sessions.get(pid)
            cur_gen = self._generations.get(pid, 0)
            if sess is None or cur_gen != session_gen or cli_gen != cur_gen:
                return 409, {"ok": False, "code": "STALE_FRAME", "error": "Preview generation mismatch."}
            if session_digest and cli_dig and cli_dig != session_digest:
                return 409, {"ok": False, "code": "STALE_REVISION", "error": "Artifact digest mismatch."}
            if cli_id in st.clients:
                info = st.clients[cli_id]
                info["lastSeenAt"] = time.time()
                if isinstance(payload.get("visible"), bool):
                    info["visible"] = payload["visible"]
                if isinstance(payload.get("viewport"), dict):
                    info["viewport"] = {**info.get("viewport", {}), **payload["viewport"]}
                    st.viewport = {**st.viewport, **payload["viewport"]}
                if isinstance(payload.get("stateSummary"), dict):
                    info["stateSummary"] = payload["stateSummary"]
            if seq > st.last_client_ack_seq:
                st.last_client_ack_seq = seq
            waiter = st.pending_acks.get(seq)
            if waiter is not None:
                exp_cid = str(waiter.get("cmd", {}).get("targetClientId") or "")
                if exp_cid and cli_id and exp_cid != cli_id:
                    return 409, {"ok": False, "code": "SCOPE_CHANGED", "error": "ACK clientId mismatch."}
                waiter["ack"] = dict(payload)
                waiter["event"].set()
            return 200, {"ok": True, "acked": True, "seq": seq}

    def _bridge_takeover(
        self,
        *,
        project_id: str,
        session_gen: int,
        payload: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        pid = str(project_id or "").strip()
        with self._lock:
            cur_gen = self._generations.get(pid, 0)
            if cur_gen != session_gen:
                return 409, {"ok": False, "code": "STALE_FRAME", "error": "Preview generation mismatch."}
        taken_over = bool(payload.get("takenOver", True))
        reason = str(payload.get("reason") or "bridge_takeover")
        res = self.set_user_takeover(project_id=pid, taken_over=taken_over, reason=reason)
        return (200 if res.get("ok") else 400), res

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
            _cleanup_isolated_window(st)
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
                self._release_ai_inputs_locked(st, reason="project_invalidated")
                self._fail_pending_acks_locked(st, "SCOPE_CHANGED", "Project invalidated.")
                st.clients.clear()
                st.user_taken_over = False
                st.release_ai_pending = True
                if st.input_owner != "none":
                    st.input_owner = "none"
                    st.input_epoch += 1
                self._generations[pid] = self._generations.get(pid, 0) + 1
                self._poll_cond.notify_all()
            return st.control_epoch

    def _release_ai_inputs_locked(
        self,
        st: _ProjectWebState,
        *,
        reason: str,
        op_id: str | None = None,
    ) -> dict[str, Any]:
        released_keys: list[str] = []
        for k, info in list(st.ai_held_keys.items()):
            if op_id is not None and info.get("opId") != op_id:
                continue
            st.ai_held_keys.pop(k, None)
            # Never emit release for a key currently held by the user!
            if k not in st.user_held_keys:
                released_keys.append(k)
        released_pointers = list(st.ai_held_pointers.keys())
        released_touches = list(st.ai_held_touches.keys())
        st.ai_held_pointers.clear()
        st.ai_held_touches.clear()
        return {
            "reason": reason,
            "releasedKeys": sorted(released_keys),
            "releasedPointers": sorted(released_pointers),
            "releasedTouches": sorted(released_touches),
            "preservedUserKeys": sorted(st.user_held_keys),
        }

    def record_user_key_state(self, *, project_id: str, key: str, pressed: bool) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        norm_key = str(key or "").strip()
        with self._lock:
            st = self._state(pid)
            if norm_key:
                if pressed:
                    st.user_held_keys.add(norm_key)
                else:
                    st.user_held_keys.discard(norm_key)
            return {"ok": True, "projectId": pid, "userHeldKeys": sorted(st.user_held_keys)}

    def release_ai_inputs(
        self,
        *,
        project_id: str,
        reason: str = "manual_release",
        op_id: str | None = None,
    ) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        with self._lock:
            st = self._state(pid)
            report = self._release_ai_inputs_locked(st, reason=reason, op_id=op_id)
            return {"ok": True, "projectId": pid, **report}

    def set_window_focus(
        self,
        *,
        project_id: str,
        focused: bool | None = None,
        occluded: bool | None = None,
        active_window: bool | None = None,
    ) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        with self._lock:
            st = self._state(pid)
            if focused is not None:
                st.window_focused = bool(focused)
            if occluded is not None:
                st.window_occluded = bool(occluded)
            if active_window is not None:
                st.active_window = bool(active_window)
            released = None
            if not st.window_focused or st.window_occluded or not st.active_window:
                released = self._release_ai_inputs_locked(st, reason="focus_lost")
            return {
                "ok": True,
                "projectId": pid,
                "windowFocused": st.window_focused,
                "windowOccluded": st.window_occluded,
                "activeWindow": st.active_window,
                "releasedAiInputs": released,
            }

    def record_build(
        self,
        *,
        project_id: str,
        build_result: dict[str, Any],
        build_seq: int | None = None,
    ) -> bool:
        """Record a build result. Rejects out-of-order older builds (keeping them in history only) and preserves last working build on error."""
        pid = str(project_id or "").strip()
        with self._lock:
            st = self._state(pid)
            breq_id = str(build_result.get("buildRequestId") or "")
            hist_entry = {
                "buildSeq": build_seq,
                "buildRequestId": breq_id,
                "artifactId": str(build_result.get("artifactId") or ""),
                "artifactDigest": str(build_result.get("artifactDigest") or ""),
                "sourceRevision": str(build_result.get("sourceRevision") or ""),
                "ok": bool(build_result.get("ok")),
                "error": str(build_result.get("error") or ""),
                "superseded": False,
                "ts": time.time(),
            }
            if build_seq is not None and build_seq < st.build_seq:
                hist_entry["superseded"] = True
                st.build_history.append(hist_entry)
                return False
            st.build_history.append(hist_entry)
            if build_seq is not None and build_seq > st.build_seq:
                st.build_seq = build_seq
            if build_result.get("ok"):
                st.latest_artifact_id = str(build_result.get("artifactId") or st.latest_artifact_id)
                st.latest_source_revision = str(build_result.get("sourceRevision") or st.latest_source_revision)
                st.latest_artifact_digest = str(build_result.get("artifactDigest") or st.latest_artifact_digest)
                st.latest_build_request_id = breq_id or st.latest_build_request_id
                st.last_build_error = ""
                st.last_build_failed = False
                st.last_failed_source_revision = ""
            else:
                st.last_build_error = str(build_result.get("error") or "Web build failed")
                st.last_build_failed = True
                st.last_failed_source_revision = str(build_result.get("sourceRevision") or "")
            return True

    def record_export(self, *, project_id: str, zip_path: str) -> None:
        pid = str(project_id or "").strip()
        with self._lock:
            st = self._state(pid)
            st.last_export_zip_path = str(zip_path or "")

    def set_user_takeover(
        self,
        *,
        project_id: str,
        taken_over: bool,
        reason: str = "",
    ) -> dict[str, Any]:
        """Explicit user takeover toggle for app.py and bridge routes (P1-02)."""
        pid = str(project_id or "").strip()
        with self._poll_cond:
            st = self._state(pid)
            released_ai = None
            if taken_over:
                st.user_taken_over = True
                st.takeover_reason = str(reason or "user_takeover")
                st.input_owner = "user"
                st.input_epoch += 1
                released_ai = self._release_ai_inputs_locked(st, reason=st.takeover_reason)
                st.release_ai_pending = True
                self._fail_pending_acks_locked(st, "INPUT_TAKEN_OVER", "User took over preview control.")
                st.pending_commands.append({"kind": "release_ai_inputs", "reason": st.takeover_reason})
            else:
                st.user_taken_over = False
                st.takeover_reason = ""
                if st.input_owner == "user":
                    st.input_owner = "none"
                    st.input_epoch += 1
            self._poll_cond.notify_all()
            return {
                "ok": True,
                "projectId": pid,
                "userTakenOver": st.user_taken_over,
                "reason": st.takeover_reason,
                "inputOwner": st.input_owner,
                "focusOwner": st.input_owner,
                "inputEpoch": st.input_epoch,
                "releasedAiInputs": released_ai,
            }

    def takeover(self, *, project_id: str, owner: str = "user") -> dict[str, Any]:
        pid = str(project_id or "").strip()
        norm_owner = str(owner or "none").strip().lower()
        if norm_owner not in ("user", "ai", "none"):
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": f"Unsupported input owner: {owner}"}
        with self._poll_cond:
            st = self._state(pid)
            released_ai = None
            if norm_owner == "user":
                st.user_taken_over = True
                st.takeover_reason = "takeover_user"
                st.release_ai_pending = True
                self._fail_pending_acks_locked(st, "INPUT_TAKEN_OVER", "User took over preview control.")
                st.pending_commands.append({"kind": "release_ai_inputs", "reason": "takeover_user"})
            else:
                st.user_taken_over = False
                st.takeover_reason = ""
            if norm_owner != "ai" and (st.ai_held_keys or st.ai_held_pointers or st.ai_held_touches):
                released_ai = self._release_ai_inputs_locked(st, reason=f"takeover_{norm_owner}")
            st.input_owner = norm_owner
            st.input_epoch += 1
            self._poll_cond.notify_all()
            return {
                "ok": True,
                "projectId": pid,
                "userTakenOver": st.user_taken_over,
                "inputOwner": st.input_owner,
                "focusOwner": st.input_owner,
                "inputEpoch": st.input_epoch,
                "releasedAiInputs": released_ai,
            }

    def release_input(self, *, project_id: str, expected_epoch: int | None = None) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        with self._poll_cond:
            st = self._state(pid)
            if expected_epoch is not None and st.input_epoch != expected_epoch:
                return {
                    "ok": True,
                    "projectId": pid,
                    "released": False,
                    "userTakenOver": st.user_taken_over,
                    "inputOwner": st.input_owner,
                    "focusOwner": st.input_owner,
                    "inputEpoch": st.input_epoch,
                }
            released_ai = self._release_ai_inputs_locked(st, reason="release_input")
            st.release_ai_pending = True
            st.user_taken_over = False
            st.takeover_reason = ""
            if st.input_owner != "none":
                st.input_owner = "none"
                st.input_epoch += 1
            self._poll_cond.notify_all()
            return {
                "ok": True,
                "projectId": pid,
                "released": True,
                "userTakenOver": st.user_taken_over,
                "inputOwner": st.input_owner,
                "focusOwner": st.input_owner,
                "inputEpoch": st.input_epoch,
                "releasedAiInputs": released_ai,
            }

    def record_frame(
        self,
        *,
        project_id: str,
        viewport: dict[str, Any] | None = None,
        render_rect: dict[str, Any] | None = None,
        visible_layers: list[str] | None = None,
        evidence_id: str = "",
        image_attached: bool = False,
        dom_summary: dict[str, Any] | None = None,
        state_summary: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        with self._lock:
            st = self._state(pid)
            sess = self._sessions.get(pid)
            gen = self._generations.get(pid, 0)
            st.frame_seq += 1
            frame_id = f"frm_{gen}_{st.frame_seq}"
            if isinstance(viewport, dict):
                st.viewport = {**st.viewport, **viewport}
            rr = dict(render_rect) if isinstance(render_rect, dict) else {
                "x": 0,
                "y": 0,
                "width": st.viewport.get("width", 800),
                "height": st.viewport.get("height", 600),
            }
            frame = {
                "instanceKind": "user_preview",
                "projectId": pid,
                "artifactId": sess.artifact_id if sess else "",
                "artifactDigest": sess.artifact_digest if sess else "",
                "sourceRevision": sess.source_revision if sess else "",
                "previewSessionId": sess.preview_session_id if sess else "",
                "previewGeneration": gen,
                "frameId": frame_id,
                "evidenceId": str(evidence_id or ""),
                "viewport": dict(st.viewport),
                "renderRect": rr,
                "visibleLayers": list(visible_layers or (["canvas"] if sess else [])),
                "focusOwner": st.input_owner,
                "imageAttached": bool(image_attached),
                "visualReadClaimAllowed": bool(image_attached),
                "domSummary": dict(dom_summary or {}),
                "stateSummary": dict(state_summary or {}),
                "capturedAt": time.time(),
            }
            st.latest_frame_id = frame_id
            st.latest_frame = frame
            return dict(frame)

    def observe_frame(
        self,
        *,
        project_id: str,
        expected_project_id: str = "",
        expected_artifact_digest: str = "",
        expected_preview_generation: int | None = None,
        instance_kind: str = "user_preview",
        include_state: bool = True,
    ) -> dict[str, Any]:
        """Read-only frame observation (D-02 / P1-02). Never takes input focus or fabricates visibility without a connected client."""
        pid = str(project_id or "").strip()
        if instance_kind != "user_preview":
            # Verification owns a separate, short-lived browser and evidence record.
            # Never substitute the live user's preview for that isolated instance.
            return {
                "ok": False, "code": "TARGET_UNAVAILABLE", "errorCode": "TARGET_UNAVAILABLE",
                "stage": "web.observe_frame", "instanceKind": instance_kind, "projectId": pid,
                "pageConnected": False, "frameVisible": False, "imageAttached": False,
                "visualReadClaimAllowed": False, "gameplayVerified": False,
                "error": "没有可观察的对应实例。隔离验证截图请通过 web.verify 的证据读取。",
            }
        if expected_project_id and expected_project_id != pid:
            return {
                "ok": False,
                "code": "SCOPE_CHANGED",
                "errorCode": "SCOPE_CHANGED",
                "stage": "web.observe_frame",
                "instanceKind": instance_kind,
                "projectId": pid,
                "serverRunning": False,
                "pageConnected": False,
                "frameVisible": False,
                "inputQueued": False,
                "clientAcked": False,
                "appStateChanged": False,
                "gameplayVerified": False,
                "imageAttached": False,
                "visualReadClaimAllowed": False,
                "data": {"reason": "project_switched"},
                "error": f"Project scope changed (expected {expected_project_id}, active {pid}).",
            }
        with self._lock:
            st = self._state(pid)
            sess = self._sessions.get(pid)
            gen = self._generations.get(pid, 0)
            if sess is None or not sess.thread.is_alive():
                return {
                    "ok": False,
                    "code": "TARGET_UNAVAILABLE",
                    "errorCode": "TARGET_UNAVAILABLE",
                    "stage": "web.observe_frame",
                    "instanceKind": instance_kind,
                    "projectId": pid,
                    "previewGeneration": gen,
                    "focusOwner": st.input_owner,
                    "userTakenOver": st.user_taken_over,
                    "lastClientAckSeq": st.last_client_ack_seq,
                    "serverRunning": False,
                    "pageConnected": False,
                    "frameVisible": False,
                    "inputQueued": False,
                    "clientAcked": False,
                    "appStateChanged": False,
                    "gameplayVerified": False,
                    "imageAttached": False,
                    "visualReadClaimAllowed": False,
                    "data": {"reason": "preview_not_running"},
                    "error": "No running Web preview session to observe.",
                }
            if expected_artifact_digest and sess.artifact_digest and expected_artifact_digest != sess.artifact_digest:
                return {
                    "ok": False,
                    "code": "STALE_REVISION",
                    "errorCode": "STALE_REVISION",
                    "stage": "web.observe_frame",
                    "instanceKind": instance_kind,
                    "projectId": pid,
                    "artifactDigest": sess.artifact_digest,
                    "previewGeneration": gen,
                    "serverRunning": True,
                    "pageConnected": False,
                    "frameVisible": False,
                    "inputQueued": False,
                    "clientAcked": False,
                    "appStateChanged": False,
                    "gameplayVerified": False,
                    "imageAttached": False,
                    "visualReadClaimAllowed": False,
                    "data": {"reason": "artifact_digest_mismatch"},
                    "error": "Observed artifact digest does not match current preview.",
                }
            if expected_preview_generation is not None and int(expected_preview_generation) != gen:
                return {
                    "ok": False,
                    "code": "STALE_FRAME",
                    "errorCode": "STALE_FRAME",
                    "stage": "web.observe_frame",
                    "instanceKind": instance_kind,
                    "projectId": pid,
                    "artifactDigest": sess.artifact_digest,
                    "previewGeneration": gen,
                    "serverRunning": True,
                    "pageConnected": False,
                    "frameVisible": False,
                    "inputQueued": False,
                    "clientAcked": False,
                    "appStateChanged": False,
                    "gameplayVerified": False,
                    "imageAttached": False,
                    "visualReadClaimAllowed": False,
                    "data": {"reason": "preview_generation_mismatch"},
                    "error": "Preview generation does not match active preview.",
                }
            client = self._active_client_locked(st, sess, gen)
            if client is None:
                return {
                    "ok": False,
                    "code": "NO_PREVIEW_CLIENT",
                    "errorCode": "NO_PREVIEW_CLIENT",
                    "stage": "web.observe_frame",
                    "instanceKind": "user_preview",
                    "projectId": pid,
                    "artifactId": sess.artifact_id,
                    "artifactDigest": sess.artifact_digest,
                    "sourceRevision": sess.source_revision,
                    "previewSessionId": sess.preview_session_id,
                    "previewGeneration": gen,
                    "frameId": "",
                    "viewport": dict(st.viewport),
                    "focusOwner": st.input_owner,
                    "inputOwner": st.input_owner,
                    "userTakenOver": st.user_taken_over,
                    "lastClientAckSeq": st.last_client_ack_seq,
                    "serverRunning": True,
                    "serviceStarted": True,
                    "pageConnected": False,
                    "frameVisible": False,
                    "inputQueued": False,
                    "clientAcked": False,
                    "appStateChanged": False,
                    "gameplayVerified": False,
                    "imageAttached": False,
                    "visualReadClaimAllowed": False,
                    "degradedMode": "text_only",
                    "unverifiedItems": ["no_preview_client_connected", "visual_pixels_not_attached"],
                    "logs": list(sess.logs)[-20:],
                    "data": {"reason": "no_preview_client"},
                    "error": "Preview HTTP server is running, but no visible preview client page is connected.",
                }
            frame_visible = bool(client.get("visible"))
            out = dict(st.latest_frame) if st.latest_frame else {}
            out.update(
                {
                    "ok": True,
                    "instanceKind": "user_preview",
                    "projectId": pid,
                    "artifactId": sess.artifact_id,
                    "artifactDigest": sess.artifact_digest,
                    "sourceRevision": sess.source_revision,
                    "previewSessionId": sess.preview_session_id,
                    "previewGeneration": gen,
                    "frameId": str(st.latest_frame_id or client.get("frameId") or ""),
                    "clientId": str(client.get("clientId") or ""),
                    "viewport": dict(client.get("viewport") or st.viewport),
                    "focusOwner": st.input_owner,
                    "inputOwner": st.input_owner,
                    "userTakenOver": st.user_taken_over,
                    "lastClientAckSeq": st.last_client_ack_seq,
                    "serverRunning": True,
                    "serviceStarted": True,
                    "pageConnected": True,
                    "frameVisible": frame_visible,
                    "inputQueued": False,
                    "clientAcked": False,
                    "appStateChanged": False,
                    "gameplayVerified": False,
                }
            )
            if not include_state:
                out.pop("stateSummary", None)
            if not out.get("imageAttached"):
                out["visualReadClaimAllowed"] = False
                out["degradedMode"] = "text_only"
                out["unverifiedItems"] = ["visual_pixels_not_attached"]
            out["logs"] = list(sess.logs)[-20:]
            return out

    def cancel_input(self, *, project_id: str, op_id: str = "", reason: str = "input_cancelled") -> dict[str, Any]:
        """Cancel pending input wait(s) for a project/opId and wake waiter threads immediately."""
        pid = str(project_id or "").strip()
        with self._poll_cond:
            st = self._state(pid)
            cancelled_seqs: list[int] = []
            for seq, waiter in list(st.pending_acks.items()):
                cmd_op = str(waiter.get("cmd", {}).get("opId") or "")
                if op_id and cmd_op != op_id:
                    continue
                if waiter.get("ack") is None:
                    waiter["ack"] = {
                        "seq": seq,
                        "dispatched": False,
                        "stateChanged": False,
                        "error": "Input cancelled before client ACK.",
                        "errorCode": "CANCELLED",
                    }
                waiter["event"].set()
                cancelled_seqs.append(seq)
            if op_id:
                st.pending_commands = deque(c for c in st.pending_commands if str(c.get("opId") or "") != op_id)
            else:
                st.pending_commands.clear()
            rel = self._release_ai_inputs_locked(st, reason=reason, op_id=op_id or None)
            st.release_ai_pending = True
            self._poll_cond.notify_all()
            return {"ok": True, "projectId": pid, "cancelledSeqs": sorted(cancelled_seqs), "releasedAiInputs": rel}

    def dispatch_input(
        self,
        *,
        project_id: str,
        event: dict[str, Any],
        expected_project_id: str = "",
        expected_artifact_digest: str = "",
        expected_preview_generation: int | None = None,
        frame_id: str = "",
        content_rect: dict[str, Any] | None = None,
        logical_size: dict[str, Any] | None = None,
        viewport: dict[str, Any] | None = None,
        window_focused: bool | None = None,
        occluded: bool | None = None,
        active_window: bool | None = None,
        cancel: bool = False,
        escape: bool = False,
        op_id: str = "",
        simulate_error: str = "",
        ack_timeout_seconds: float = 2.5,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Controlled structured input delivery to a connected local preview client with real ACK (D-02 / P1-02)."""
        pid = str(project_id or "").strip()
        eff_op_id = str(op_id or f"in_{uuid.uuid4().hex[:8]}")

        def _reject(
            code: str,
            reason: str,
            msg: str,
            *,
            release: bool = False,
            input_queued: bool = False,
            error_code: str = "",
            extra: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            with self._poll_cond:
                st_r = self._state(pid)
                sess_r = self._sessions.get(pid)
                gen_r = self._generations.get(pid, 0)
                srv_running = bool(sess_r is not None and sess_r.thread.is_alive())
                cli_r = self._active_client_locked(st_r, sess_r, gen_r) if srv_running else None
                rel = self._release_ai_inputs_locked(st_r, reason=reason, op_id=eff_op_id if not release else None) if release else None
                if release:
                    st_r.release_ai_pending = True
                    self._poll_cond.notify_all()
                ec = error_code or code
                res_obj: dict[str, Any] = {
                    "ok": False,
                    "code": code,
                    "errorCode": ec,
                    "stage": "web.input",
                    "error": msg,
                    "instanceKind": "user_preview",
                    "projectId": pid,
                    "artifactDigest": sess_r.artifact_digest if sess_r else "",
                    "previewGeneration": gen_r,
                    "frameId": st_r.latest_frame_id,
                    "viewport": dict(st_r.viewport),
                    "focusOwner": st_r.input_owner,
                    "userTakenOver": st_r.user_taken_over,
                    "lastClientAckSeq": st_r.last_client_ack_seq,
                    "serverRunning": srv_running,
                    "pageConnected": cli_r is not None,
                    "frameVisible": bool(cli_r and cli_r.get("visible")),
                    "inputQueued": bool(input_queued),
                    "inputDispatched": False,
                    "clientAcked": False,
                    "appStateChanged": False,
                    "targetChanged": False,
                    "gameplayVerified": False,
                    "data": {"reason": reason, **(extra or {})},
                }
                if rel is not None:
                    res_obj["releasedAiInputs"] = rel
                return res_obj

        if not isinstance(event, dict):
            return _reject("INVALID_ARGUMENT", "event_not_object", "Input event must be a JSON object.")
        forbidden = sorted(k for k in event.keys() if str(k).lower() in _FORBIDDEN_INPUT_KEYS)
        if forbidden:
            return _reject(
                "CAPABILITY_DENIED",
                "arbitrary_script_forbidden",
                f"Forbidden input payload fields: {', '.join(forbidden)}. Only structured local preview events are allowed.",
            )
        kind = str(event.get("kind") or "").strip().lower()
        if kind not in _ALLOWED_INPUT_KINDS:
            return _reject("INVALID_ARGUMENT", "unsupported_input_kind", f"Unsupported input event kind: {kind}")

        if expected_project_id and expected_project_id != pid:
            return _reject("SCOPE_CHANGED", "project_switched", f"Project switched (expected {expected_project_id}, active {pid}).", release=True)

        wait_event: threading.Event | None = None
        wait_entry: dict[str, Any] | None = None
        eff_vp: dict[str, Any] = {}
        mapped_point: dict[str, Any] | None = None
        seq = 0
        hold_ms = 0
        norm_key_val = ""
        key_code = ""
        key_vk = 0
        ledger_key = ""
        artifact_id = ""
        artifact_digest = ""
        gen = 0
        target_client_id = ""
        frame_id_out = ""

        with self._poll_cond:
            st = self._state(pid)
            sess = self._sessions.get(pid)
            gen = self._generations.get(pid, 0)
            if sess is None or not sess.thread.is_alive():
                return _reject("TARGET_UNAVAILABLE", "preview_not_running", "No running Web preview session.", release=True)
            if expected_artifact_digest and sess.artifact_digest and expected_artifact_digest != sess.artifact_digest:
                return _reject("STALE_REVISION", "artifact_digest_mismatch", "Artifact digest changed; input rejected.", release=True)
            if expected_preview_generation is not None and int(expected_preview_generation) != gen:
                return _reject("STALE_FRAME", "preview_generation_mismatch", "Preview generation changed; input rejected.", release=True)
            if frame_id and st.latest_frame_id and frame_id != st.latest_frame_id:
                return _reject("STALE_FRAME", "stale_frame", f"Stale frameId {frame_id} (latest {st.latest_frame_id}); input rejected.", release=True)

            eff_focused = st.window_focused if window_focused is None else bool(window_focused)
            eff_occluded = st.window_occluded if occluded is None else bool(occluded)
            eff_active = st.active_window if active_window is None else bool(active_window)

            if st.user_taken_over or st.input_owner == "user":
                return _reject("INPUT_TAKEN_OVER", "user_takeover", "User holds input control; AI input rejected.", release=True)
            if escape:
                return _reject("INPUT_TAKEN_OVER", "escape_pressed", "Escape triggered; AI held inputs released.", release=True)
            if cancel:
                return _reject("CANCELLED", "input_cancelled", "Input cancelled; AI held inputs released.", release=True)
            if not eff_active:
                return _reject("INPUT_TAKEN_OVER", "inactive_window", "Preview window is not active; AI input rejected.", release=True)
            if not eff_focused:
                return _reject("INPUT_TAKEN_OVER", "unfocused", "Preview window is unfocused; AI input rejected.", release=True)
            if eff_occluded:
                return _reject("INPUT_TAKEN_OVER", "occluded", "Preview window is occluded; AI input rejected.", release=True)

            eff_vp = {**st.viewport, **(viewport if isinstance(viewport, dict) else {})}
            if kind in ("click", "pointer_down", "pointer_move", "pointer_up", "touch", "scroll", "wheel"):
                if "x" in event or "y" in event:
                    mapped_point = map_client_point_to_logical(
                        x=event.get("x"),
                        y=event.get("y"),
                        content_rect=content_rect or st.latest_frame.get("renderRect"),
                        logical_size=logical_size,
                        viewport=eff_vp,
                    )
                    if not mapped_point.get("ok"):
                        return _reject(
                            str(mapped_point.get("code") or "INPUT_TAKEN_OVER"),
                            str(mapped_point.get("reason") or "letterbox"),
                            str(mapped_point.get("error") or "Point rejected."),
                            extra={"point": mapped_point},
                        )

            # P1-02: Require a real connected, visible preview client before queuing or confirming delivery.
            client = self._active_client_locked(st, sess, gen)
            if client is None:
                return _reject(
                    "TARGET_UNAVAILABLE",
                    "no_preview_client",
                    "No visible preview client is connected; input was not queued or dispatched.",
                    error_code="NO_PREVIEW_CLIENT",
                )
            if not client.get("visible"):
                return _reject(
                    "INPUT_TAKEN_OVER",
                    "page_hidden",
                    "Preview client page is hidden/not visible; input rejected.",
                    error_code="FRAME_NOT_VISIBLE",
                )

            try:
                if simulate_error:
                    raise RuntimeError(simulate_error)
                hold_ms_raw = event.get("holdMs", 0)
                if not isinstance(hold_ms_raw, (int, float)) or isinstance(hold_ms_raw, bool):
                    return _reject("INVALID_ARGUMENT", "invalid_hold_ms", "holdMs must be a number in 0..1500.")
                hold_ms = int(max(0, min(1500, hold_ms_raw)))

                if kind in ("key_down", "key_up", "key_press"):
                    raw_key = str(event.get("key") or "").strip()
                    if not raw_key or len(raw_key) > 32:
                        return _reject("INVALID_ARGUMENT", "invalid_key", "key must be a non-empty string up to 32 chars.")
                    norm_key_val, key_code, key_vk = _normalize_cdp_key(raw_key)
                    ledger_key = key_code or norm_key_val

                st.input_seq += 1
                seq = st.input_seq
                st.viewport = dict(eff_vp)
                artifact_id = sess.artifact_id
                artifact_digest = sess.artifact_digest
                target_client_id = str(client.get("clientId") or "")
                frame_id_out = str(st.latest_frame_id or client.get("frameId") or "")

                cmd_event = dict(event)
                cmd_event["kind"] = kind
                cmd_event["holdMs"] = hold_ms
                if kind in ("key_down", "key_up", "key_press"):
                    cmd_event["key"] = norm_key_val
                    cmd_event["code"] = key_code
                    cmd_event["vk"] = key_vk

                cmd = {
                    "kind": "input",
                    "seq": seq,
                    "opId": eff_op_id,
                    "projectId": pid,
                    "instanceKind": "user_preview",
                    "artifactDigest": artifact_digest,
                    "previewGeneration": gen,
                    "targetClientId": target_client_id,
                    "event": cmd_event,
                    "mappedPoint": mapped_point,
                }
                wait_event = threading.Event()
                wait_entry = {"event": wait_event, "ack": None, "cmd": cmd}
                st.pending_acks[seq] = wait_entry
                st.pending_commands.append(cmd)
                self._poll_cond.notify_all()
                sess.logs.append(
                    {
                        "ts": time.time(),
                        "level": "info",
                        "source": "web.input",
                        "message": f"queued seq={seq} kind={kind} key={norm_key_val} client={target_client_id} op={eff_op_id}",
                    }
                )
            except Exception as exc:
                rel = self._release_ai_inputs_locked(st, reason="dispatch_error")
                st.release_ai_pending = True
                self._poll_cond.notify_all()
                return {
                    "ok": False,
                    "code": "PROBE_FAILED",
                    "errorCode": "PROBE_FAILED",
                    "stage": "web.input",
                    "error": f"Input dispatch failed; AI held inputs released: {exc}",
                    "instanceKind": "user_preview",
                    "projectId": pid,
                    "artifactDigest": sess.artifact_digest,
                    "previewGeneration": gen,
                    "frameId": st.latest_frame_id,
                    "viewport": dict(eff_vp),
                    "focusOwner": st.input_owner,
                    "userTakenOver": st.user_taken_over,
                    "serverRunning": True,
                    "pageConnected": True,
                    "frameVisible": True,
                    "inputQueued": False,
                    "inputDispatched": False,
                    "clientAcked": False,
                    "appStateChanged": False,
                    "targetChanged": False,
                    "gameplayVerified": False,
                    "releasedAiInputs": rel,
                    "data": {"reason": "dispatch_error"},
                }

        eff_timeout = max(0.2, min(5.0, float(ack_timeout_seconds or 2.5)))
        got_signal = False
        cancelled_during_wait = False
        if wait_event is not None:
            if cancel_event is None:
                got_signal = wait_event.wait(timeout=eff_timeout)
            else:
                deadline = time.monotonic() + eff_timeout
                while True:
                    if cancel_event.is_set():
                        cancelled_during_wait = True
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    if wait_event.wait(timeout=min(0.05, remaining)):
                        got_signal = True
                        break

        with self._poll_cond:
            st = self._state(pid)
            ack = wait_entry.get("ack") if wait_entry is not None else None
            st.pending_acks.pop(seq, None)
            if cancelled_during_wait or (cancel_event is not None and cancel_event.is_set()):
                st.pending_commands = deque(c for c in st.pending_commands if c.get("seq") != seq)
                rel = self._release_ai_inputs_locked(st, reason="input_cancelled", op_id=eff_op_id)
                st.release_ai_pending = True
                self._poll_cond.notify_all()
                return {
                    "ok": False,
                    "code": "CANCELLED",
                    "errorCode": "CANCELLED",
                    "stage": "web.input",
                    "error": f"Input seq={seq} cancelled while waiting for client ACK.",
                    "instanceKind": "user_preview",
                    "projectId": pid,
                    "artifactId": artifact_id,
                    "artifactDigest": artifact_digest,
                    "previewGeneration": gen,
                    "frameId": frame_id_out,
                    "clientId": target_client_id,
                    "viewport": dict(eff_vp),
                    "focusOwner": st.input_owner,
                    "userTakenOver": st.user_taken_over,
                    "lastClientAckSeq": st.last_client_ack_seq,
                    "serverRunning": pid in self._sessions,
                    "pageConnected": target_client_id in st.clients,
                    "frameVisible": bool(st.clients.get(target_client_id, {}).get("visible")),
                    "inputQueued": True,
                    "inputDispatched": False,
                    "clientAcked": False,
                    "appStateChanged": False,
                    "targetChanged": False,
                    "gameplayVerified": False,
                    "releasedAiInputs": rel,
                    "data": {"reason": "input_cancelled"},
                }
            if not got_signal or ack is None:
                st.pending_commands = deque(c for c in st.pending_commands if c.get("seq") != seq)
                rel = self._release_ai_inputs_locked(st, reason="client_ack_timeout")
                st.release_ai_pending = True
                self._poll_cond.notify_all()
                return {
                    "ok": False,
                    "code": "PROBE_FAILED",
                    "errorCode": "CLIENT_ACK_TIMEOUT",
                    "stage": "web.input",
                    "error": f"Timed out waiting for preview client ACK for seq={seq}.",
                    "instanceKind": "user_preview",
                    "projectId": pid,
                    "artifactId": artifact_id,
                    "artifactDigest": artifact_digest,
                    "previewGeneration": gen,
                    "frameId": frame_id_out,
                    "clientId": target_client_id,
                    "viewport": dict(eff_vp),
                    "focusOwner": st.input_owner,
                    "userTakenOver": st.user_taken_over,
                    "lastClientAckSeq": st.last_client_ack_seq,
                    "serverRunning": True,
                    "pageConnected": target_client_id in st.clients,
                    "frameVisible": bool(st.clients.get(target_client_id, {}).get("visible")),
                    "inputQueued": True,
                    "inputDispatched": False,
                    "clientAcked": False,
                    "appStateChanged": False,
                    "targetChanged": False,
                    "gameplayVerified": False,
                    "releasedAiInputs": rel,
                    "data": {"reason": "client_ack_timeout"},
                }

            # Re-verify scope, generation, artifact digest, and takeover owner after wait.
            sess_post = self._sessions.get(pid)
            gen_post = self._generations.get(pid, 0)
            if sess_post is None or not sess_post.thread.is_alive() or gen_post != gen:
                rel = self._release_ai_inputs_locked(st, reason="preview_generation_changed")
                st.release_ai_pending = True
                self._poll_cond.notify_all()
                return {
                    "ok": False,
                    "code": "STALE_FRAME",
                    "errorCode": "STALE_FRAME",
                    "stage": "web.input",
                    "error": "Preview generation ended or changed while waiting for client ACK.",
                    "instanceKind": "user_preview",
                    "projectId": pid,
                    "artifactId": artifact_id,
                    "artifactDigest": artifact_digest,
                    "previewGeneration": gen_post,
                    "frameId": st.latest_frame_id,
                    "clientId": target_client_id,
                    "viewport": dict(eff_vp),
                    "focusOwner": st.input_owner,
                    "userTakenOver": st.user_taken_over,
                    "lastClientAckSeq": st.last_client_ack_seq,
                    "serverRunning": bool(sess_post is not None and sess_post.thread.is_alive()),
                    "pageConnected": False,
                    "frameVisible": False,
                    "inputQueued": True,
                    "inputDispatched": False,
                    "clientAcked": False,
                    "appStateChanged": False,
                    "targetChanged": False,
                    "gameplayVerified": False,
                    "releasedAiInputs": rel,
                    "data": {"reason": "preview_generation_mismatch"},
                }
            if artifact_digest and sess_post.artifact_digest and sess_post.artifact_digest != artifact_digest:
                rel = self._release_ai_inputs_locked(st, reason="artifact_digest_mismatch")
                st.release_ai_pending = True
                self._poll_cond.notify_all()
                return {
                    "ok": False,
                    "code": "STALE_REVISION",
                    "errorCode": "STALE_REVISION",
                    "stage": "web.input",
                    "error": "Artifact digest changed while waiting for client ACK.",
                    "instanceKind": "user_preview",
                    "projectId": pid,
                    "artifactId": sess_post.artifact_id,
                    "artifactDigest": sess_post.artifact_digest,
                    "previewGeneration": gen_post,
                    "frameId": st.latest_frame_id,
                    "clientId": target_client_id,
                    "viewport": dict(eff_vp),
                    "focusOwner": st.input_owner,
                    "userTakenOver": st.user_taken_over,
                    "lastClientAckSeq": st.last_client_ack_seq,
                    "serverRunning": True,
                    "pageConnected": target_client_id in st.clients,
                    "frameVisible": bool(st.clients.get(target_client_id, {}).get("visible")),
                    "inputQueued": True,
                    "inputDispatched": False,
                    "clientAcked": False,
                    "appStateChanged": False,
                    "targetChanged": False,
                    "gameplayVerified": False,
                    "releasedAiInputs": rel,
                    "data": {"reason": "artifact_digest_mismatch"},
                }
            if st.user_taken_over or st.input_owner == "user":
                rel = self._release_ai_inputs_locked(st, reason="user_takeover")
                st.release_ai_pending = True
                self._poll_cond.notify_all()
                return {
                    "ok": False,
                    "code": "INPUT_TAKEN_OVER",
                    "errorCode": "INPUT_TAKEN_OVER",
                    "stage": "web.input",
                    "error": "User took over preview control while waiting for client ACK.",
                    "instanceKind": "user_preview",
                    "projectId": pid,
                    "artifactId": artifact_id,
                    "artifactDigest": artifact_digest,
                    "previewGeneration": gen_post,
                    "frameId": frame_id_out,
                    "clientId": target_client_id,
                    "viewport": dict(eff_vp),
                    "focusOwner": st.input_owner,
                    "userTakenOver": st.user_taken_over,
                    "lastClientAckSeq": st.last_client_ack_seq,
                    "serverRunning": True,
                    "pageConnected": target_client_id in st.clients,
                    "frameVisible": bool(st.clients.get(target_client_id, {}).get("visible")),
                    "inputQueued": True,
                    "inputDispatched": False,
                    "clientAcked": False,
                    "appStateChanged": False,
                    "targetChanged": False,
                    "gameplayVerified": False,
                    "releasedAiInputs": rel,
                    "data": {"reason": "user_takeover"},
                }

            ack_err = str(ack.get("error") or "")
            ack_dispatched = bool(ack.get("dispatched"))
            if not ack_dispatched or ack_err:
                ec = str(ack.get("errorCode") or ("INPUT_TAKEN_OVER" if ack_err == "INPUT_TAKEN_OVER" else "CLIENT_REJECTED"))
                return {
                    "ok": False,
                    "code": "INPUT_TAKEN_OVER" if ec == "INPUT_TAKEN_OVER" else "PROBE_FAILED",
                    "errorCode": ec,
                    "stage": "web.input",
                    "error": ack_err or "Preview client did not dispatch input.",
                    "instanceKind": "user_preview",
                    "projectId": pid,
                    "artifactId": artifact_id,
                    "artifactDigest": artifact_digest,
                    "previewGeneration": gen,
                    "frameId": frame_id_out,
                    "clientId": target_client_id,
                    "viewport": dict(ack.get("viewport") or eff_vp),
                    "focusOwner": str(ack.get("focusOwner") or st.input_owner),
                    "userTakenOver": st.user_taken_over,
                    "lastClientAckSeq": st.last_client_ack_seq,
                    "serverRunning": True,
                    "pageConnected": True,
                    "frameVisible": bool(ack.get("visible", True)),
                    "inputQueued": True,
                    "inputDispatched": False,
                    "clientAcked": False,
                    "appStateChanged": False,
                    "targetChanged": False,
                    "gameplayVerified": False,
                    "data": {"reason": ack_err or "client_rejected"},
                }

            if kind == "key_down":
                st.ai_held_keys[ledger_key] = {"key": norm_key_val, "code": key_code, "vk": key_vk, "opId": eff_op_id}
            elif kind in ("key_up", "key_press"):
                st.ai_held_keys.pop(ledger_key, None)
            elif kind == "pointer_down":
                st.ai_held_pointers[int(event.get("pointerId", 1))] = {"opId": eff_op_id, "point": mapped_point}
            elif kind == "pointer_up":
                st.ai_held_pointers.pop(int(event.get("pointerId", 1)), None)
            elif kind == "touch":
                touch_id = int(event.get("touchId", 0))
                if hold_ms > 0:
                    st.ai_held_touches.pop(touch_id, None)
                else:
                    st.ai_held_touches[touch_id] = {"opId": eff_op_id, "point": mapped_point}

            state_changed = bool(ack.get("stateChanged"))
            return {
                "ok": True,
                "instanceKind": "user_preview",
                "projectId": pid,
                "artifactId": artifact_id,
                "artifactDigest": artifact_digest,
                "previewGeneration": gen,
                "frameId": frame_id_out,
                "clientId": target_client_id,
                "viewport": dict(ack.get("viewport") or eff_vp),
                "focusOwner": str(ack.get("focusOwner") or st.input_owner),
                "userTakenOver": st.user_taken_over,
                "lastClientAckSeq": st.last_client_ack_seq,
                "inputSeq": seq,
                "opId": eff_op_id,
                "eventKind": kind,
                "holdMs": hold_ms,
                "mappedPoint": mapped_point,
                "aiHeldKeys": sorted(st.ai_held_keys.keys()),
                "userHeldKeys": sorted(st.user_held_keys),
                "serverRunning": True,
                "serviceStarted": True,
                "pageConnected": True,
                "frameVisible": bool(ack.get("visible", True)),
                "inputQueued": True,
                "inputDispatched": True,
                "clientAcked": True,
                "appStateChanged": state_changed,
                "targetChanged": state_changed,
                "stateSummary": ack.get("stateSummary") if isinstance(ack.get("stateSummary"), dict) else {},
                "domSummary": ack.get("domSummary") if isinstance(ack.get("domSummary"), dict) else {},
                "gameplayVerified": False,
            }

    def start(
        self,
        *,
        project_id: str,
        serve_dir: str | Path,
        artifact_id: str = "",
        source_revision: str = "",
        artifact_digest: str = "",
        build_request_id: str = "",
        expected_source_revision: str = "",
        build_seq: int | None = None,
        expected_control_epoch: int | None = None,
        force_reload: bool = False,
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
            eff_breq = str(build_request_id or "")
            manifest_path = root / ".build_manifest.json"
            if (not eff_rev or not eff_dig or not eff_breq) and manifest_path.is_file():
                try:
                    mf = json.loads(manifest_path.read_text(encoding="utf-8"))
                    eff_rev = eff_rev or str(mf.get("sourceRevision") or "")
                    eff_dig = eff_dig or str(mf.get("artifactDigest") or "")
                    eff_breq = eff_breq or str(mf.get("buildRequestId") or "")
                except Exception:
                    pass
            if expected_source_revision and eff_rev and eff_rev != expected_source_revision:
                return {
                    "ok": False,
                    "code": "STALE_REVISION",
                    "stage": "web.preview",
                    "error": f"Artifact sourceRevision {eff_rev} does not match expected {expected_source_revision}.",
                }
            # D07: While the user is actively controlling a running preview, never force-reload / interrupt gameplay.
            existing = self._sessions.get(pid)
            if (
                not force_reload
                and existing is not None
                and existing.thread.is_alive()
                and (st.user_taken_over or st.input_owner == "user")
            ):
                if artifact_id:
                    st.latest_artifact_id = str(artifact_id)
                if eff_rev:
                    st.latest_source_revision = eff_rev
                if eff_dig:
                    st.latest_artifact_digest = eff_dig
                if eff_breq:
                    st.latest_build_request_id = eff_breq
                gen = self._generations.get(pid, 0)
                return {
                    "ok": True,
                    "deferredReload": True,
                    "preservedRunning": True,
                    "newBuildAvailable": True,
                    "showingStalePreview": True,
                    "staleReason": "user_takeover_deferred",
                    "instanceKind": "user_preview",
                    "projectId": pid,
                    "previewSessionId": existing.preview_session_id,
                    "buildRequestId": existing.build_request_id,
                    "artifactId": existing.artifact_id,
                    "sourceRevision": existing.source_revision,
                    "artifactDigest": existing.artifact_digest,
                    "pendingArtifactId": str(artifact_id or ""),
                    "pendingSourceRevision": eff_rev,
                    "pendingArtifactDigest": eff_dig,
                    "latestArtifactId": st.latest_artifact_id,
                    "latestSourceRevision": st.latest_source_revision,
                    "latestArtifactDigest": st.latest_artifact_digest,
                    "url": existing.url,
                    "port": existing.port,
                    "serveDir": str(existing.root_dir),
                    "running": True,
                    "lifecycleGen": gen,
                    "previewGeneration": gen,
                    "frameId": st.latest_frame_id,
                    "viewport": dict(st.viewport),
                    "inputOwner": st.input_owner,
                    "focusOwner": st.input_owner,
                    "userTakenOver": st.user_taken_over,
                    "inputEpoch": st.input_epoch,
                    "buildSeq": st.build_seq,
                    "controlEpoch": st.control_epoch,
                }
            if not _cleanup_isolated_window(st):
                return {"ok": False, "code": "PROBE_FAILED", "error": "Previous isolated window cleanup failed."}
            self._stop_server_only(pid)
            self._release_ai_inputs_locked(st, reason="preview_restart")
            self._fail_pending_acks_locked(st, "STALE_FRAME", "Preview restarted.")
            st.clients.clear()
            st.user_taken_over = False
            st.takeover_reason = ""
            st.release_ai_pending = False
            # Every new preview start/reload invalidates previous input leases (P0-02).
            st.input_owner = "none"
            st.input_epoch += 1
            next_gen = self._generations.get(pid, 0) + 1
            st.latest_frame_id = ""
            st.latest_frame = {}
            logs: deque[dict[str, Any]] = deque(maxlen=200)
            handler_cls = type(
                f"PreviewHandler_{uuid.uuid4().hex[:6]}",
                (_QuietPreviewHandler,),
                {
                    "log_sink": logs,
                    "inject_preview_bridge": True,
                    "bridge_controller": self,
                    "bridge_meta": {
                        "instanceKind": "user_preview",
                        "projectId": pid,
                        "artifactId": str(artifact_id or ""),
                        "artifactDigest": eff_dig,
                        "lifecycleGen": next_gen,
                    },
                },
            )
            bound_handler = functools.partial(handler_cls, directory=str(root))
            server = _BoundedPreviewHTTPServer(("127.0.0.1", 0), bound_handler)
            port = int(server.server_address[1])
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            server._gc_thread = thread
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
                build_request_id=eff_breq,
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
            if eff_breq:
                st.latest_build_request_id = eff_breq
            return {
                "ok": True,
                "instanceKind": "user_preview",
                "projectId": pid,
                "previewSessionId": sess.preview_session_id,
                "buildRequestId": sess.build_request_id,
                "artifactId": sess.artifact_id,
                "sourceRevision": sess.source_revision,
                "artifactDigest": sess.artifact_digest,
                "url": sess.url,
                "port": port,
                "serveDir": str(root),
                "running": True,
                "lifecycleGen": self._generations[pid],
                "previewGeneration": self._generations[pid],
                "frameId": st.latest_frame_id,
                "viewport": dict(st.viewport),
                "inputOwner": st.input_owner,
                "focusOwner": st.input_owner,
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
            had_window = st.external_window_proc is not None
            return _cleanup_isolated_window(st) and had_window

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
            st = self._state(pid)
            if not _cleanup_isolated_window(st):
                return {"ok": False, "code": "PROBE_FAILED", "error": "Previous isolated window cleanup failed."}
            try:
                tmp_profile = tempfile.mkdtemp(prefix="gc_web_win_")
                st.external_window_profile = tmp_profile
                proc = subprocess.Popen(
                    [
                        browser_bin,
                        f"--app={sess.url}",
                        f"--user-data-dir={tmp_profile}",
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--disable-background-mode",
                        "--no-proxy-server",
                        "--window-size=1024,720",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    **_browser_process_group_options(),
                )
            except Exception as exc:
                _cleanup_isolated_window(st)
                return {"ok": False, "code": "PROBE_FAILED", "error": f"Failed to launch isolated window: {exc}"}
            st.external_window_proc = proc
            st.external_window_job = WindowsProcessJob(proc)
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
            self._release_ai_inputs_locked(st, reason="preview_stop")
            self._fail_pending_acks_locked(st, "TARGET_UNAVAILABLE", "Preview stopped.")
            st.clients.clear()
            st.user_taken_over = False
            st.takeover_reason = ""
            st.release_ai_pending = False
            if st.input_owner != "none":
                st.input_owner = "none"
                st.input_epoch += 1
            self._generations[pid] = self._generations.get(pid, 0) + 1
            self._poll_cond.notify_all()
            return {
                "ok": True,
                "instanceKind": "user_preview",
                "projectId": pid,
                "running": False,
                "stopped": bool(stopped_srv),
                "closedExternalWindow": bool(closed_win),
                "externalWindowCleanupPending": bool(st.external_window_proc is not None or st.external_window_profile),
                "lifecycleGen": self._generations.get(pid, 0),
                "previewGeneration": self._generations.get(pid, 0),
                "inputOwner": st.input_owner,
                "focusOwner": st.input_owner,
                "inputEpoch": st.input_epoch,
                "controlEpoch": st.control_epoch,
                "buildSeq": st.build_seq,
            }

    def peek_availability(self, *, project_id: str) -> dict[str, bool]:
        """Best-effort planning hint; never wait for a build or run window cleanup."""
        if not self._lock.acquire(blocking=False):
            return {}
        try:
            pid = str(project_id or "").strip()
            st = self._states.get(pid)
            sess = self._sessions.get(pid)
            if not st or not sess or not sess.thread.is_alive():
                return {"running": False, "pageConnected": False, "frameVisible": False}
            client = self._active_client_locked(st, sess, self._generations.get(pid, 0), prune=False)
            return {"running": True, "pageConnected": client is not None,
                    "frameVisible": bool(client and client.get("visible"))}
        finally:
            self._lock.release()

    def record_verification(
        self,
        *,
        project_id: str,
        source_revision: str,
        artifact_id: str = "",
        artifact_digest: str = "",
        verified_level: str = "none",
        ok: bool = False,
    ) -> dict[str, Any]:
        """Record a Web verification receipt bound strictly to sourceRevision + artifactDigest."""
        pid = str(project_id or "").strip()
        rev = str(source_revision or "").strip()
        lvl = str(verified_level or "none").strip()
        entry = {
            "projectId": pid,
            "sourceRevision": rev,
            "artifactId": str(artifact_id or "").strip(),
            "artifactDigest": str(artifact_digest or "").strip(),
            "verifiedLevel": lvl,
            "ok": bool(ok),
            "recordedAt": time.time(),
        }
        if not pid:
            return entry
        with self._lock:
            st = self._state(pid)
            st.latest_verify = entry
        return entry

    def peek_capability_state(
        self,
        *,
        project_id: str,
        current_source_revision: str = "",
    ) -> dict[str, Any]:
        """Non-blocking capability projection for W6: never conflates server running with browser loaded
        and never carries over an older sourceRevision's verification to modified code."""
        if not self._lock.acquire(blocking=False):
            return {
                "webPreviewRunning": False,
                "webPreviewPageConnected": False,
                "webVerifiedLevel": "",
            }
        try:
            pid = str(project_id or "").strip()
            st = self._states.get(pid)
            sess = self._sessions.get(pid)
            running = bool(sess is not None and sess.thread.is_alive())
            page_connected = False
            if running and st is not None:
                client = self._active_client_locked(st, sess, self._generations.get(pid, 0), prune=False)
                page_connected = client is not None
            verified_level = ""
            if st is not None and isinstance(st.latest_verify, dict) and st.latest_verify:
                lv = st.latest_verify
                lv_rev = str(lv.get("sourceRevision") or "").strip()
                lv_dig = str(lv.get("artifactDigest") or "").strip()
                lv_level = str(lv.get("verifiedLevel") or "").strip()
                cur_rev = str(current_source_revision or "").strip()
                rev_matches = bool(cur_rev and lv_rev and cur_rev == lv_rev)
                dig_matches = not (st.latest_artifact_digest and lv_dig and st.latest_artifact_digest != lv_dig)
                if rev_matches and dig_matches and lv_level in ("browser_loaded", "render_verified", "interaction_verified"):
                    if lv_level != "interaction_verified" or bool(lv.get("ok")):
                        verified_level = lv_level
            return {
                "webPreviewRunning": running,
                "webPreviewPageConnected": page_connected,
                "webVerifiedLevel": verified_level,
            }
        finally:
            self._lock.release()

    def status(self, *, project_id: str) -> dict[str, Any]:
        pid = str(project_id or "").strip()
        with self._lock:
            st = self._state(pid)
            sess = self._sessions.get(pid)
            ext_open = self._is_ext_window_alive(st)
            gen = self._generations.get(pid, 0)
            if sess is None:
                return {
                    "ok": True,
                    "instanceKind": "user_preview",
                    "projectId": pid,
                    "running": False,
                    "url": "",
                    "port": 0,
                    "previewSessionId": "",
                    "buildRequestId": st.latest_build_request_id,
                    "artifactId": "",
                    "sourceRevision": "",
                    "artifactDigest": "",
                    "serveDir": "",
                    "lifecycleGen": gen,
                    "previewGeneration": gen,
                    "frameId": "",
                    "viewport": dict(st.viewport),
                    "uptimeSeconds": 0.0,
                    "inputOwner": st.input_owner,
                    "focusOwner": st.input_owner,
                    "userTakenOver": st.user_taken_over,
                    "lastClientAckSeq": st.last_client_ack_seq,
                    "serverRunning": False,
                    "pageConnected": False,
                    "frameVisible": False,
                    "inputQueued": False,
                    "clientAcked": False,
                    "appStateChanged": False,
                    "gameplayVerified": False,
                    "connectedClientCount": 0,
                    "inputEpoch": st.input_epoch,
                    "buildSeq": st.build_seq,
                    "controlEpoch": st.control_epoch,
                    "latestArtifactId": st.latest_artifact_id,
                    "latestSourceRevision": st.latest_source_revision,
                    "lastBuildError": st.last_build_error,
                    "lastBuildFailed": st.last_build_failed,
                    "lastFailedSourceRevision": st.last_failed_source_revision,
                    "showingStalePreview": False,
                    "buildHistoryCount": len(st.build_history),
                    "lastExportZipPath": st.last_export_zip_path,
                    "externalWindowOpen": ext_open,
                }
            client = self._active_client_locked(st, sess, gen)
            return {
                "ok": True,
                "instanceKind": "user_preview",
                "projectId": pid,
                "running": bool(sess.thread.is_alive()),
                "serverRunning": bool(sess.thread.is_alive()),
                "pageConnected": client is not None,
                "frameVisible": bool(client and client.get("visible")),
                "inputQueued": bool(st.pending_commands),
                "clientAcked": st.last_client_ack_seq > 0,
                "appStateChanged": False,
                "gameplayVerified": False,
                "connectedClientCount": len([c for c in st.clients.values() if int(c.get("generation") or 0) == gen]),
                "userTakenOver": st.user_taken_over,
                "lastClientAckSeq": st.last_client_ack_seq,
                "url": sess.url,
                "port": sess.port,
                "previewSessionId": sess.preview_session_id,
                "buildRequestId": sess.build_request_id or st.latest_build_request_id,
                "artifactId": sess.artifact_id,
                "sourceRevision": sess.source_revision,
                "artifactDigest": sess.artifact_digest,
                "serveDir": str(sess.root_dir),
                "lifecycleGen": gen,
                "previewGeneration": gen,
                "frameId": st.latest_frame_id,
                "viewport": dict(st.viewport),
                "uptimeSeconds": round(max(0.0, time.time() - sess.started_at), 2),
                "inputOwner": st.input_owner,
                "focusOwner": st.input_owner,
                "inputEpoch": st.input_epoch,
                "buildSeq": st.build_seq,
                "controlEpoch": st.control_epoch,
                "latestArtifactId": st.latest_artifact_id,
                "latestSourceRevision": st.latest_source_revision,
                "latestArtifactDigest": st.latest_artifact_digest,
                "lastBuildError": st.last_build_error,
                "lastBuildFailed": st.last_build_failed,
                "lastFailedSourceRevision": st.last_failed_source_revision,
                "newBuildAvailable": bool(
                    st.latest_artifact_id and st.latest_artifact_id != sess.artifact_id
                ) or bool(
                    st.latest_source_revision
                    and sess.source_revision
                    and st.latest_source_revision != sess.source_revision
                ),
                "staleReason": (
                    "build_failed"
                    if st.last_build_failed
                    else (
                        "newer_build_available"
                        if (
                            (st.latest_artifact_id and st.latest_artifact_id != sess.artifact_id)
                            or (
                                st.latest_source_revision
                                and sess.source_revision
                                and st.latest_source_revision != sess.source_revision
                            )
                        )
                        else ""
                    )
                ),
                "showingStalePreview": bool(
                    st.last_build_failed
                    or (st.latest_source_revision and sess.source_revision and st.latest_source_revision != sess.source_revision)
                    or (st.latest_artifact_id and st.latest_artifact_id != sess.artifact_id)
                ),
                "buildHistoryCount": len(st.build_history),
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
    project_id: str = "",
    artifact_id: str = "",
    artifact_digest: str = "",
    preview_generation: int = 1,
    expected_artifact_digest: str = "",
    expected_preview_generation: int | None = None,
    http_port: int | None = None,
    busy_policy: str = "wait",
    cancel_event: threading.Event | None = None,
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

    lease, lease_err = DEFAULT_LEASE_MANAGER.acquire(
        project_id=project_id,
        artifact_id=artifact_id,
        artifact_digest=artifact_digest,
        timeout_seconds=timeout_seconds,
        busy_policy=busy_policy,
        cancel_event=cancel_event,
    )
    if lease is None:
        return {
            "ok": False,
            "code": lease_err or "WEB_VERIFY_BUSY",
            "stage": "web.verify",
            "phase": "lease",
            "verifiedLevel": "none",
            "browserBinary": Path(browser_bin).name,
            "url": url,
            "cleanupStatus": "clean",
            "jsErrors": [],
            "consoleErrors": [],
            "error": (
                "Web verification cancelled before browser launch."
                if lease_err == "WEB_VERIFY_CANCELLED"
                else f"Project '{project_id}' already has an active headless verification lease."
            ),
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

    parsed_port = http_port
    if parsed_port is None:
        try:
            parsed_port = urlsplit(url).port
        except Exception:
            parsed_port = None

    phase = lease.phase = "setup"
    tmp_profile = ""
    stderr_file: Any = None
    proc: Any = None
    cdp: _MinimalCDPClient | None = None
    result: dict[str, Any] = {}

    def _read_stderr_tail() -> str:
        if proc is not None and getattr(proc, "stderr", None) is not None:
            try:
                raw_err = proc.stderr.read(600)
                if raw_err:
                    return raw_err.decode("utf-8", errors="replace").strip()
            except Exception:
                pass
        try:
            if stderr_file is not None:
                stderr_file.flush()
            if stderr_log_path.is_file():
                return stderr_log_path.read_text(encoding="utf-8", errors="replace")[-600:].strip()
        except Exception:
            pass
        return ""

    try:
        no_proxy_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        debug_port = _pick_free_port()
        tmp_profile = tempfile.mkdtemp(prefix=f"gc_web_verify_{lease.verification_id}_")
        lease.browser_binary = Path(browser_bin).name
        lease.profile_dir = tmp_profile
        lease.debug_port = debug_port
        lease.http_port = parsed_port
        phase = "launch"
        lease.phase = phase
        stderr_log_path = Path(tmp_profile) / "_edge_stderr.log"
        if cancel_event is not None and cancel_event.is_set():
            lease.error_code = "WEB_VERIFY_CANCELLED"
            result = {
                "ok": False,
                "code": "WEB_VERIFY_CANCELLED",
                "stage": "web.verify",
                "phase": phase,
                "verifiedLevel": "none",
                "browserBinary": Path(browser_bin).name,
                "url": url,
                "jsErrors": [],
                "consoleErrors": [],
                "error": "Headless browser verification cancelled before launch.",
            }
            return result

        spawn_t0 = time.perf_counter()
        try:
            stderr_file = open(stderr_log_path, "wb")
        except OSError:
            stderr_file = subprocess.DEVNULL
        popen_kwargs: dict[str, Any] = {
            "stdout": subprocess.DEVNULL,
            "stderr": stderr_file,
            **_browser_process_group_options(),
        }

        proc = subprocess.Popen(
            [
                browser_bin,
                "--headless=new",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--no-first-run",
                "--no-default-browser-check",
                "--no-proxy-server",
                "--no-service-autorun",
                "--disable-crash-reporter",
                "--disable-background-networking",
                "--disable-extensions",
                "--disable-sync",
                "--disable-component-update",
                "--disable-features=msEdgeAccountConsistency,Translate",
                "--mute-audio",
                f"--remote-debugging-port={debug_port}",
                f"--user-data-dir={tmp_profile}",
                "--window-size=800,600",
                "about:blank",
            ],
            **popen_kwargs,
        )
        lease.browser_spawn_sec = max(0.0, time.perf_counter() - spawn_t0)
        lease.browser_pid = getattr(proc, "pid", None)

        phase = "discover"
        lease.phase = phase
        discover_t0 = time.perf_counter()
        ws_url = ""
        deadline = time.time() + min(10.0, float(timeout_seconds))
        while time.time() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                lease.cdp_discover_sec = max(0.0, time.perf_counter() - discover_t0)
                lease.error_code = "WEB_VERIFY_CANCELLED"
                result = {
                    "ok": False,
                    "code": "WEB_VERIFY_CANCELLED",
                    "stage": "web.verify",
                    "phase": phase,
                    "verifiedLevel": "none",
                    "browserBinary": Path(browser_bin).name,
                    "url": url,
                    "jsErrors": [],
                    "consoleErrors": [],
                    "error": "Headless browser verification cancelled during discover.",
                }
                return result
            if proc.poll() is not None:
                lease.cdp_discover_sec = max(0.0, time.perf_counter() - discover_t0)
                lease.browser_exit_code = int(proc.returncode) if isinstance(proc.returncode, int) else None
                lease.error_code = "BROWSER_EXITED_EARLY"
                stderr_tail = _read_stderr_tail()
                result = {
                    "ok": False,
                    "code": "BROWSER_EXITED_EARLY",
                    "stage": "web.verify",
                    "phase": phase,
                    "verifiedLevel": "none",
                    "browserBinary": Path(browser_bin).name,
                    "url": url,
                    "jsErrors": [],
                    "consoleErrors": [],
                    "error": f"Headless browser exited early (code={proc.returncode}) at phase '{phase}': {stderr_tail[:240]}",
                }
                return result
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
                time.sleep(0.1)
        lease.cdp_discover_sec = max(0.0, time.perf_counter() - discover_t0)
        if not ws_url:
            lease.error_code = "CDP_TARGET_MISSING"
            result = {
                "ok": False,
                "code": "CDP_TARGET_MISSING",
                "stage": "web.verify",
                "phase": phase,
                "verifiedLevel": "none",
                "browserBinary": Path(browser_bin).name,
                "url": url,
                "jsErrors": [],
                "consoleErrors": [],
                "error": "Headless browser failed to expose CDP page target.",
            }
            return result

        phase = "connect"
        lease.phase = phase
        call_to = max(8.0, min(20.0, float(timeout_seconds)))
        cdp = _MinimalCDPClient(ws_url, timeout=call_to)
        cdp.call("Page.enable", timeout=call_to)
        cdp.call("Runtime.enable", timeout=call_to)
        cdp.call("Log.enable", timeout=call_to)
        phase = "navigate"
        lease.phase = phase
        nav_t0 = time.perf_counter()
        cdp.call("Page.navigate", {"url": url}, timeout=call_to)
        phase = "evaluate"
        lease.phase = phase
        cdp.drain_events(0.7)
        lease.page_load_sec = max(0.0, time.perf_counter() - nav_t0)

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
                          // Scale the full source into the bounded probe, including center and edges.
                          ctx.drawImage(c, 0, 0, cw, ch, 0, 0, probe.width, probe.height);
                          const data = ctx.getImageData(0, 0, probe.width, probe.height).data;
                          const first = [data[0], data[1], data[2], data[3]];
                          for (let i = 4; i < data.length; i += 4) {{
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
        resource_404s: list[str] = []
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
                entry_obj = p.get("entry") or {}
                entry_txt = str(entry_obj.get("text") or "log.error")
                console_errors.append(entry_txt)
                if entry_obj.get("source") == "network" or "404" in entry_txt:
                    resource_404s.append(entry_txt)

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

        passive_excluded = bool(causal_control["excludedPassiveKeys"])
        frame_id = f"vfrm_{preview_generation}_{uuid.uuid4().hex[:8]}"
        verdict = evaluate_verify_verdict(
            errors_clean=errors_clean,
            input_dispatched=bool(dispatch_ok),
            state_changed_keys=state_changed_keys if qualifying_state else [],
            dom_changed_keys=dom_changed_keys if qualifying_dom else [],
            after_state=after_state if isinstance(after_state, dict) else {},
            after_dom=dom_after if isinstance(dom_after, dict) else {},
            expect=expect,
            observed_target=observed_target,
            expected_artifact_digest=expected_artifact_digest,
            actual_artifact_digest=artifact_digest,
            expected_preview_generation=expected_preview_generation,
            actual_preview_generation=preview_generation,
            passive_excluded=passive_excluded,
            canvas_ready=canvas_ready,
        )

        if not errors_clean:
            verified_level = "none"
        elif verdict["ok"]:
            verified_level = "interaction_verified"
        elif canvas_ready:
            verified_level = "render_verified"
        else:
            verified_level = "browser_loaded"

        passed = bool(verdict["ok"])
        if not passed:
            input_state_changed = False
            if verdict["reason"] in ("self_reported_pass_rejected", "self_reported_pass_constant"):
                evidence_source = "none"
        err_code = "" if passed else (
            "PASSIVE_DRIFT_EXCLUDED" if (passive_excluded and verdict["code"] != "STALE_REVISION" and verdict["code"] != "STALE_FRAME" and verdict["reason"] != "self_reported_pass_rejected")
            else str(verdict["code"] or "PROBE_FAILED")
        )
        viewport_info = {
            "width": 800,
            "height": 600,
            "dpr": 1.0,
            "scale": 1.0,
            "scrollX": 0.0,
            "scrollY": 0.0,
            "orientation": "landscape",
        }

        lease.error_code = err_code or None
        lease.first_interaction_sec = max(0.0, time.time() - lease.started_at) if passed else 0.0
        result = {
            "ok": passed,
            "code": err_code,
            "reason": str(verdict.get("reason") or ""),
            "stage": "web.verify",
            "instanceKind": "isolated_verify",
            "projectId": str(project_id or ""),
            "artifactDigest": str(artifact_digest or ""),
            "previewGeneration": int(preview_generation),
            "frameId": frame_id,
            "viewport": viewport_info,
            "focusOwner": "ai",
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
            "resource404s": resource_404s,
            "stageChecklist": {
                "serviceStarted": True,
                "frameVisible": bool(canvas_ready or has_visible_canvas or bool(before_val.get("hasSvg")) or bool(dom_s1)),
                "inputArrived": bool(dispatch_ok),
                "targetChanged": bool(input_state_changed),
                "gameplayVerified": bool(passed and (not causal_control["ran"] or causal_control["shiftedProbeConfirmed"])),
            },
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
                            "Self-reported PASS flag without qualifying causal state/DOM delta rejected."
                            if verdict.get("reason") in ("self_reported_pass_rejected", "self_reported_pass_constant")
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
                )
            ),
        }
        return result
    except MemoryError as exc:
        lease.error_code = "BROWSER_RESOURCE_EXHAUSTED"
        result = {
            "ok": False,
            "code": "BROWSER_RESOURCE_EXHAUSTED",
            "stage": "web.verify",
            "phase": phase,
            "verifiedLevel": "none",
            "browserBinary": Path(browser_bin).name,
            "url": url,
            "jsErrors": [],
            "consoleErrors": [],
            "error": f"Headless browser verification exhausted memory at phase '{phase}': {exc}",
        }
        return result
    except (TimeoutError, socket.timeout, OSError, RuntimeError, EOFError) as exc:
        code = "BROWSER_TIMEOUT" if isinstance(exc, (TimeoutError, socket.timeout)) else "PROBE_FAILED"
        lease.error_code = code
        result = {
            "ok": False,
            "code": code,
            "stage": "web.verify",
            "phase": phase,
            "verifiedLevel": "none",
            "browserBinary": Path(browser_bin).name,
            "url": url,
            "jsErrors": [],
            "consoleErrors": [],
            "error": f"Headless browser verification failed at phase '{phase}': {exc}",
        }
        return result
    finally:
        cleanup_t0 = time.perf_counter()
        cdp_ok = True
        if cdp is not None:
            try:
                cdp.close()
            except Exception:
                cdp_ok = False
        proc_ok = True
        if proc is not None:
            try:
                term_res = _terminate_process_tree(proc)
                if isinstance(term_res, tuple) and len(term_res) == 2:
                    proc_ok, rc_out = bool(term_res[0]), term_res[1]
                    if lease.browser_exit_code is None and isinstance(rc_out, int):
                        lease.browser_exit_code = rc_out
                else:
                    polled = proc.poll() if hasattr(proc, "poll") else 0
                    proc_ok = polled is not None
                    if lease.browser_exit_code is None and isinstance(polled, int):
                        lease.browser_exit_code = polled
            except Exception:
                proc_ok = False
            try:
                if getattr(proc, "stderr", None) is not None:
                    proc.stderr.close()
            except Exception:
                pass
        if stderr_file not in (None, subprocess.DEVNULL):
            try:
                stderr_file.close()
            except Exception:
                pass
        try:
            prof_ok, prof_err = cleanup_profile_dir(tmp_profile) if tmp_profile else (True, "")
        except OSError as exc:
            prof_ok, prof_err = False, str(exc)
        finally:
            DEFAULT_LEASE_MANAGER.release(lease)
        lease.cleanup_sec = max(0.0, time.perf_counter() - cleanup_t0)
        lease.cleanup_details = {
            "cdpClosed": cdp_ok,
            "browserStopped": proc_ok,
            "profileRemoved": prof_ok,
            **({"profileError": prof_err} if prof_err else {}),
        }
        lease.cleanup_status = "clean" if (cdp_ok and proc_ok and prof_ok) else ("partial" if (cdp_ok or proc_ok or prof_ok) else "failed")
        if isinstance(result, dict):
            meta = lease.to_metadata()
            for k, v in meta.items():
                if k not in result or result[k] in ("", None):
                    result[k] = v
            result["cleanupStatus"] = lease.cleanup_status
            result["cleanupDetails"] = dict(lease.cleanup_details)
            result["browserExitCode"] = lease.browser_exit_code
            result["verificationId"] = lease.verification_id
            result["leaseId"] = lease.lease_id
