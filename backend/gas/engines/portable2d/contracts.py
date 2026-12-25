"""Batch 4.0 P1: PortablePort TypeScript interface, BrowserPort runtime, and compatibility scanner."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

PORTABLE_PORT_DTS = """// GameCraft PortablePort v1.0 — shared runtime contract for Web, WeChat Mini-Game, and Douyin Mini-Game.
export interface PortableCanvas {
  width: number;
  height: number;
  getContext(kind: "2d"): CanvasRenderingContext2D | null;
}

export interface PortableInputEvent {
  type: "keydown" | "keyup" | "pointerdown" | "pointermove" | "pointerup";
  key?: string;
  x?: number;
  y?: number;
}

export interface PortableStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export interface PortablePort {
  readonly platform: "web" | "mini_wx" | "mini_tt";
  getCanvas(): PortableCanvas;
  requestFrame(cb: (dtMs: number) => void): number;
  cancelFrame(id: number): void;
  onInput(handler: (ev: PortableInputEvent) => void): () => void;
  storage: PortableStorage;
  log(level: "info" | "warn" | "error", message: string): void;
}
"""

BROWSER_PORT_JS = """// GameCraft BrowserPort v1.0 — zero-dependency browser implementation of PortablePort.
export function createBrowserPort(canvasId = "game-canvas") {
  const canvas = document.getElementById(canvasId);
  if (!canvas) {
    throw new Error(`BrowserPort: canvas #${canvasId} not found`);
  }
  const listeners = new Set();
  const emit = (ev) => {
    for (const fn of listeners) {
      try {
        fn(ev);
      } catch (err) {
        console.error("[BrowserPort input error]", err);
      }
    }
  };
  window.addEventListener("keydown", (e) => emit({ type: "keydown", key: e.key }));
  window.addEventListener("keyup", (e) => emit({ type: "keyup", key: e.key }));
  canvas.addEventListener("pointerdown", (e) => {
    const r = canvas.getBoundingClientRect();
    emit({ type: "pointerdown", x: e.clientX - r.left, y: e.clientY - r.top });
  });
  canvas.addEventListener("pointermove", (e) => {
    const r = canvas.getBoundingClientRect();
    emit({ type: "pointermove", x: e.clientX - r.left, y: e.clientY - r.top });
  });
  canvas.addEventListener("pointerup", (e) => {
    const r = canvas.getBoundingClientRect();
    emit({ type: "pointerup", x: e.clientX - r.left, y: e.clientY - r.top });
  });

  let lastTs = performance.now();
  return {
    platform: "web",
    getCanvas: () => canvas,
    requestFrame: (cb) =>
      window.requestAnimationFrame((now) => {
        const dt = Math.max(0, Math.min(100, now - lastTs));
        lastTs = now;
        cb(dt);
      }),
    cancelFrame: (id) => window.cancelAnimationFrame(id),
    onInput: (handler) => {
      listeners.add(handler);
      return () => listeners.delete(handler);
    },
    storage: {
      getItem: (k) => {
        try {
          return window.localStorage.getItem(k);
        } catch {
          return null;
        }
      },
      setItem: (k, v) => {
        try {
          window.localStorage.setItem(k, String(v));
        } catch {
          // ignore storage quota errors in sandboxed frames
        }
      },
      removeItem: (k) => {
        try {
          window.localStorage.removeItem(k);
        } catch {
          // ignore
        }
      },
    },
    log: (level, message) => {
      const fn = console[level] || console.log;
      fn(`[GameCraft:${level}]`, message);
    },
  };
}
"""

_BLOCKER_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "dom_query",
        re.compile(r"\bdocument\.(?:querySelector|getElementById|createElement|body|documentElement)\b"),
        "Direct DOM API call outside port adapter breaks WeChat/Douyin Mini-Game runtime.",
    ),
    (
        "window_dom",
        re.compile(r"\bwindow\.(?:location|history|alert|confirm|prompt|innerWidth|innerHeight)\b"),
        "Direct browser window API breaks Mini-Game sandbox; route through PortablePort.",
    ),
    (
        "local_storage_direct",
        re.compile(r"\b(?:window\.)?(?:localStorage|sessionStorage)\b"),
        "Direct localStorage/sessionStorage breaks Mini-Game storage; use port.storage.",
    ),
    (
        "eval_or_function",
        re.compile(r"\b(?:eval\s*\(|new\s+Function\s*\()"),
        "Dynamic eval/new Function is forbidden in WeChat/Douyin Mini-Game CSP.",
    ),
    (
        "external_cdn",
        re.compile(r"https?://(?:cdn\.|unpkg\.com|esm\.sh|cdnjs\.)"),
        "External CDN script/module URL is blocked in offline/Mini-Game packages.",
    ),
)

_SCAN_EXTS = {".js", ".mjs", ".ts", ".jsx", ".tsx"}
_SKIP_DIRS = {"node_modules", "dist", "build", ".git", ".gamecraft"}


def inspect_portable_compatibility(project_root: str | Path) -> dict[str, Any]:
    """Read-only scan of game logic files for Mini-Game portability blockers.

    Files under `src/ports/` (adapter layer) are intentionally excluded from DOM blocker checks
    because adapters are where platform-specific APIs belong.
    """
    root = Path(project_root).resolve()
    if not root.exists() or not root.is_dir():
        return {
            "ok": False,
            "portableReady": False,
            "scannedFiles": 0,
            "blockers": [{"rule": "missing_root", "file": str(root), "line": 0, "message": "Project root not found."}],
        }

    blockers: list[dict[str, Any]] = []
    scanned = 0
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in _SCAN_EXTS:
            continue
        rel = path.relative_to(root).as_posix()
        parts = set(path.relative_to(root).parts[:-1])
        if parts & _SKIP_DIRS:
            continue
        # Adapter layer is allowed to touch browser DOM / wx / tt APIs directly.
        if rel.startswith("src/ports/") or rel.startswith("ports/"):
            continue
        scanned += 1
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("//") or stripped.startswith("*"):
                continue
            for rule_id, pattern, message in _BLOCKER_PATTERNS:
                if pattern.search(line):
                    blockers.append(
                        {
                            "rule": rule_id,
                            "file": rel,
                            "line": lineno,
                            "snippet": stripped[:140],
                            "message": message,
                        }
                    )

    return {
        "ok": True,
        "portableReady": len(blockers) == 0,
        "scannedFiles": scanned,
        "blockerCount": len(blockers),
        "blockers": blockers,
        "targets": ["web", "mini_wx", "mini_tt"],
    }
