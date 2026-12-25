"""Batch 4.0 P1/Wave 1: PortablePort contract, Browser/WeChat/Douyin port adapters, compatibility scanner, and Mini-Game exporter."""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import time
import uuid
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

WX_PORT_JS = """// GameCraft WxMiniPort v1.0 — WeChat Mini-Game PortablePort adapter (wx.* runtime).
export function createWxPort() {
  const canvas = wx.createCanvas();
  const listeners = new Set();
  const emit = (ev) => {
    for (const fn of listeners) {
      try { fn(ev); } catch (err) { console.error("[WxMiniPort input error]", err); }
    }
  };
  wx.onTouchStart((res) => {
    const t = (res.touches && res.touches[0]) || {};
    emit({ type: "pointerdown", x: t.clientX || 0, y: t.clientY || 0 });
  });
  wx.onTouchMove((res) => {
    const t = (res.touches && res.touches[0]) || {};
    emit({ type: "pointermove", x: t.clientX || 0, y: t.clientY || 0 });
  });
  wx.onTouchEnd((res) => {
    const t = (res.changedTouches && res.changedTouches[0]) || {};
    emit({ type: "pointerup", x: t.clientX || 0, y: t.clientY || 0 });
  });
  let lastTs = Date.now();
  return {
    platform: "mini_wx",
    getCanvas: () => canvas,
    requestFrame: (cb) =>
      requestAnimationFrame(() => {
        const now = Date.now();
        const dt = Math.max(0, Math.min(100, now - lastTs));
        lastTs = now;
        cb(dt);
      }),
    cancelFrame: (id) => cancelAnimationFrame(id),
    onInput: (handler) => {
      listeners.add(handler);
      return () => listeners.delete(handler);
    },
    storage: {
      getItem: (k) => { try { return wx.getStorageSync(k) || null; } catch { return null; } },
      setItem: (k, v) => { try { wx.setStorageSync(k, String(v)); } catch {} },
      removeItem: (k) => { try { wx.removeStorageSync(k); } catch {} },
    },
    log: (level, message) => {
      const fn = console[level] || console.log;
      fn(`[GameCraft:wx:${level}]`, message);
    },
  };
}
"""

TT_PORT_JS = """// GameCraft TtMiniPort v1.0 — Douyin Mini-Game PortablePort adapter (tt.* runtime).
export function createTtPort() {
  const canvas = tt.createCanvas();
  const listeners = new Set();
  const emit = (ev) => {
    for (const fn of listeners) {
      try { fn(ev); } catch (err) { console.error("[TtMiniPort input error]", err); }
    }
  };
  tt.onTouchStart((res) => {
    const t = (res.touches && res.touches[0]) || {};
    emit({ type: "pointerdown", x: t.clientX || 0, y: t.clientY || 0 });
  });
  tt.onTouchMove((res) => {
    const t = (res.touches && res.touches[0]) || {};
    emit({ type: "pointermove", x: t.clientX || 0, y: t.clientY || 0 });
  });
  tt.onTouchEnd((res) => {
    const t = (res.changedTouches && res.changedTouches[0]) || {};
    emit({ type: "pointerup", x: t.clientX || 0, y: t.clientY || 0 });
  });
  let lastTs = Date.now();
  return {
    platform: "mini_tt",
    getCanvas: () => canvas,
    requestFrame: (cb) =>
      requestAnimationFrame(() => {
        const now = Date.now();
        const dt = Math.max(0, Math.min(100, now - lastTs));
        lastTs = now;
        cb(dt);
      }),
    cancelFrame: (id) => cancelAnimationFrame(id),
    onInput: (handler) => {
      listeners.add(handler);
      return () => listeners.delete(handler);
    },
    storage: {
      getItem: (k) => { try { return tt.getStorageSync(k) || null; } catch { return null; } },
      setItem: (k, v) => { try { tt.setStorageSync(k, String(v)); } catch {} },
      removeItem: (k) => { try { tt.removeStorageSync(k); } catch {} },
    },
    log: (level, message) => {
      const fn = console[level] || console.log;
      fn(`[GameCraft:tt:${level}]`, message);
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
_SKIP_DIRS = {"node_modules", "dist", "build", ".git", ".gamecraft", "exports"}


def inspect_portable_compatibility(project_root: str | Path) -> dict[str, Any]:
    """Read-only scan of game logic files for Mini-Game portability blockers.

    Empty directories with zero scanned logic files MUST NOT be reported as portableReady.
    Files under `src/ports/` (adapter layer) are excluded from DOM blocker checks.
    """
    root = Path(project_root).resolve()
    if not root.exists() or not root.is_dir():
        return {
            "ok": False,
            "status": "missing_root",
            "portableReady": False,
            "scannedFiles": 0,
            "blockerCount": 1,
            "blockers": [{"rule": "missing_root", "file": str(root), "line": 0, "message": "Project root not found."}],
        }

    blockers: list[dict[str, Any]] = []
    scanned = 0
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in _SCAN_EXTS:
            continue
        rel = path.relative_to(root).as_posix()
        if rel.endswith(".d.ts"):
            continue
        parts = set(path.relative_to(root).parts[:-1])
        if parts & _SKIP_DIRS:
            continue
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

    if scanned == 0:
        return {
            "ok": True,
            "status": "empty_no_logic",
            "portableReady": False,
            "scannedFiles": 0,
            "blockerCount": 1,
            "blockers": [
                {
                    "rule": "no_game_logic_found",
                    "file": "",
                    "line": 0,
                    "message": "No portable game logic files found to scan; empty project cannot be marked portable-ready.",
                }
            ],
            "targets": ["web", "mini_wx", "mini_tt"],
        }

    ready = len(blockers) == 0
    return {
        "ok": True,
        "status": "static_clean" if ready else "blockers_found",
        "portableReady": ready,
        "scannedFiles": scanned,
        "blockerCount": len(blockers),
        "blockers": blockers,
        "targets": ["web", "mini_wx", "mini_tt"],
    }


def export_minigame_project(
    project_root: str | Path,
    *,
    platform: str,
    project_id: str = "",
    app_id: str = "",
) -> dict[str, Any]:
    """Export an independent WeChat (mini_wx) or Douyin (mini_tt) Mini-Game project from portable core logic."""
    plat = str(platform or "").strip().lower()
    if plat not in ("mini_wx", "mini_tt"):
        return {
            "ok": False,
            "code": "UNSUPPORTED_PROFILE",
            "stage": "mini.export",
            "error": f"Unsupported mini-game platform: {platform}. Expected 'mini_wx' or 'mini_tt'.",
        }
    root = Path(project_root).resolve()
    pid = str(project_id or root.name)
    scan = inspect_portable_compatibility(root)
    if not scan.get("portableReady"):
        return {
            "ok": False,
            "code": "BUILD_FAILED",
            "stage": "mini.export",
            "error": "Project failed portability scan; fix blockers before exporting to mini-game platform.",
            "compatibility": scan,
        }

    main_js = root / "src" / "main.js"
    if not main_js.is_file():
        return {
            "ok": False,
            "code": "BUILD_FAILED",
            "stage": "mini.export",
            "error": "Missing required portable entry file src/main.js (expected export bootGame(port)).",
            "compatibility": scan,
        }

    exports_root = root / "exports"
    exports_root.mkdir(parents=True, exist_ok=True)
    export_id = f"{plat}-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    staging_dir = exports_root / f".staging-{export_id}"
    export_dir = exports_root / export_id
    (staging_dir / "src" / "ports").mkdir(parents=True, exist_ok=True)

    # Copy core portable logic (everything under src/ excluding GameCraft's platform-adapter files) plus transitively imported local modules
    platform_port_files = frozenset({
        "src/ports/browserPort.js",
        "src/ports/browserEntry.js",
        "src/ports/portablePort.d.ts",
        "src/ports/wxPort.js",
        "src/ports/ttPort.js",
    })
    copied: list[str] = []
    copied_set: set[str] = set()
    to_trace: list[Path] = []
    src_dir = root / "src"
    if src_dir.is_dir():
        for p in sorted(src_dir.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(root).as_posix()
            if rel in platform_port_files or rel.endswith(".d.ts"):
                continue
            dst = staging_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
            copied.append(rel)
            copied_set.add(rel)
            if p.suffix.lower() in (".js", ".mjs", ".cjs"):
                to_trace.append(p)

    js_dep_re = re.compile(
        r"""(?:import|export)\s+(?:[^'"]*?\s+from\s+)?["'](\.[^"']+)["']"""
        r"""|import\(\s*["'](\.[^"']+)["']\s*\)"""
        r"""|require\(\s*["'](\.[^"']+)["']\s*\)"""
    )
    dynamic_expr_import_re = re.compile(r"""import\(\s*(?!["'])([^)]+)\)""")
    missing_deps: list[str] = []
    unsupported_dynamic: list[str] = []
    traced: set[Path] = set()
    while to_trace:
        cur = to_trace.pop(0)
        if cur in traced:
            continue
        traced.add(cur)
        try:
            code_txt = cur.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for dm in dynamic_expr_import_re.finditer(code_txt):
            expr = dm.group(1).strip()
            if expr:
                unsupported_dynamic.append(f"{cur.relative_to(root).as_posix()}: import({expr})")
        for m in js_dep_re.finditer(code_txt):
            spec = (m.group(1) or m.group(2) or m.group(3) or "").split("?", 1)[0].split("#", 1)[0].strip()
            if not spec:
                continue
            cand = (cur.parent / spec).resolve()
            if not cand.is_file() and cand.suffix == "":
                for ext in (".js", ".mjs", ".cjs", ".json"):
                    alt = cand.with_suffix(ext)
                    if alt.is_file():
                        cand = alt
                        break
            try:
                rel_dep = cand.relative_to(root).as_posix()
            except ValueError:
                missing_deps.append(spec)
                continue
            if not cand.is_file():
                missing_deps.append(rel_dep)
                continue
            if rel_dep in platform_port_files:
                continue
            if rel_dep not in copied_set:
                dst = staging_dir / rel_dep
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(cand, dst)
                copied.append(rel_dep)
                copied_set.add(rel_dep)
                if cand.suffix.lower() in (".js", ".mjs", ".cjs"):
                    to_trace.append(cand)

    if unsupported_dynamic:
        shutil.rmtree(staging_dir, ignore_errors=True)
        return {
            "ok": False,
            "code": "UNSUPPORTED_PROFILE",
            "stage": "mini.export",
            "error": f"Non-static dynamic import() is not supported for mini-game export: {', '.join(sorted(set(unsupported_dynamic)))}",
            "unsupportedDynamicImports": sorted(set(unsupported_dynamic)),
            "compatibility": scan,
        }

    if missing_deps:
        shutil.rmtree(staging_dir, ignore_errors=True)
        return {
            "ok": False,
            "code": "BUILD_FAILED",
            "stage": "mini.export",
            "error": f"Missing referenced local module dependencies: {', '.join(sorted(set(missing_deps)))}",
            "missingDependencies": sorted(set(missing_deps)),
            "compatibility": scan,
        }

    if plat == "mini_wx":
        (staging_dir / "src" / "ports" / "wxPort.js").write_text(WX_PORT_JS, encoding="utf-8")
        (staging_dir / "game.js").write_text(
            'import { createWxPort } from "./src/ports/wxPort.js";\n'
            'import { bootGame } from "./src/main.js";\n'
            "bootGame(createWxPort());\n",
            encoding="utf-8",
        )
        (staging_dir / "game.json").write_text(
            json.dumps({"deviceOrientation": "landscape", "showStatusBar": False}, indent=2),
            encoding="utf-8",
        )
        (staging_dir / "project.config.json").write_text(
            json.dumps(
                {
                    "projectname": pid,
                    "appid": app_id or "touristappid",
                    "compileType": "game",
                    "setting": {"es6": True, "minified": False},
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        copied.extend(["src/ports/wxPort.js", "game.js", "game.json", "project.config.json"])
    else:
        (staging_dir / "src" / "ports" / "ttPort.js").write_text(TT_PORT_JS, encoding="utf-8")
        (staging_dir / "game.js").write_text(
            'import { createTtPort } from "./src/ports/ttPort.js";\n'
            'import { bootGame } from "./src/main.js";\n'
            "bootGame(createTtPort());\n",
            encoding="utf-8",
        )
        (staging_dir / "game.json").write_text(
            json.dumps({"deviceOrientation": "landscape"}, indent=2),
            encoding="utf-8",
        )
        (staging_dir / "project.config.json").write_text(
            json.dumps(
                {
                    "projectname": pid,
                    "appid": app_id or "tt_dev_appid",
                    "setting": {"es6": True},
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        copied.extend(["src/ports/ttPort.js", "game.js", "game.json", "project.config.json"])

    staging_dir.rename(export_dir)

    return {
        "ok": True,
        "projectId": pid,
        "platform": plat,
        "exportId": export_id,
        "exportDir": str(export_dir),
        "files": sorted(set(copied)),
        "verifiedLevel": "static",
        "simulator": "not_run",
        "device": "not_run",
    }
