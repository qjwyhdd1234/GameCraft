"""PortablePort contract, Browser/WeChat/Douyin adapters, rigorous static checker, dependency graph builder, and isolated Mini-Game exporter."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import time
import uuid
from typing import Any

from .js_static import (
    JS_EXTS,
    MANAGED_PLATFORM_PORT_FILES,
    SCAN_EXTS,
    SKIP_DIRS,
    ModuleInfo,
    analyze_module,
    is_forbidden_export_path,
    resolve_export_kind,
    resolve_local_specifier,
    scan_module_blockers,
)
from .target_probe import inspect_minigame_target

ADAPTER_VERSION_BASE = "1.1.0"
WX_ADAPTER_VERSION = f"{ADAPTER_VERSION_BASE}-wx"
TT_ADAPTER_VERSION = f"{ADAPTER_VERSION_BASE}-tt"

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

WX_PORT_JS = """// GameCraft WxMiniPort v1.1 — WeChat Mini-Game PortablePort adapter (wx.* runtime).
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

TT_PORT_JS = """// GameCraft TtMiniPort v1.1 — Douyin Mini-Game PortablePort adapter (tt.* runtime).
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


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _is_symlink_within(root: Path, path: Path) -> bool:
    """Return True if path itself or any intermediate directory below root is a symlink."""
    cur = path
    while True:
        try:
            if cur.is_symlink():
                return True
        except OSError:
            return True
        if cur == root or cur.parent == cur:
            break
        cur = cur.parent
    return False


def _is_custom_port_rel(rel: str) -> bool:
    return (rel.startswith("src/ports/") or rel.startswith("ports/")) and rel not in MANAGED_PLATFORM_PORT_FILES


def _load_declared_assets(root: Path, asset_manifest: list[str] | None = None) -> tuple[list[tuple[str, str]], list[str]]:
    """Load explicit asset manifest entries from argument or `gamecraft.assets.json`.

    Returns ([(rel_spec, source)], errors).
    """
    specs: list[tuple[str, str]] = []
    errors: list[str] = []
    if asset_manifest is not None:
        for item in asset_manifest:
            if isinstance(item, str) and item.strip():
                specs.append((item.strip(), "asset_manifest_arg"))
        return (specs, errors)

    manifest_file = root / "gamecraft.assets.json"
    if manifest_file.is_file():
        try:
            parsed = json.loads(manifest_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"gamecraft.assets.json invalid JSON: {exc}")
            return (specs, errors)
        items: Any = parsed.get("assets") if isinstance(parsed, dict) else parsed
        if isinstance(items, list):
            for entry in items:
                if isinstance(entry, str) and entry.strip():
                    specs.append((entry.strip(), "gamecraft.assets.json"))
                elif isinstance(entry, dict) and isinstance(entry.get("path"), str) and entry["path"].strip():
                    specs.append((entry["path"].strip(), "gamecraft.assets.json"))
        else:
            errors.append("gamecraft.assets.json must be a JSON array or object with `assets` array.")
    return (specs, errors)


def _compute_core_revision(root: Path, rel_paths: list[str]) -> str:
    """Compute a deterministic SHA-256 revision over all reachable core source & asset files."""
    h = hashlib.sha256()
    for rel in sorted(set(rel_paths)):
        p = root / rel
        if not p.is_file():
            continue
        digest = _sha256_file(p)
        h.update(f"{rel}:{digest}\n".encode("utf-8"))
    return h.hexdigest()


def build_dependency_graph(
    project_root: str | Path,
    *,
    platform: str | None = None,
    asset_manifest: list[str] | None = None,
) -> dict[str, Any]:
    """Statically analyze entrypoint `src/main.js`, validate `bootGame` export, and trace reachable modules & assets.

    Does NOT execute or import user code. Scans user-authored `ports/` files rigorously.
    """
    root = Path(project_root).resolve()
    target_platforms: tuple[str, ...] = (platform,) if platform in ("mini_wx", "mini_tt") else ("mini_wx", "mini_tt")

    main_js = root / "src" / "main.js"
    if not main_js.is_file():
        # Check if an uncompiled TS entry exists instead
        for alt_name in ("main.ts", "main.tsx", "main.jsx"):
            alt_entry = root / "src" / alt_name
            if alt_entry.is_file():
                return {
                    "ok": False,
                    "code": "UNCOMPILED_TS",
                    "error": f"Uncompiled entry `src/{alt_name}` found; compile to JS `src/main.js` exporting function bootGame(port).",
                    "entry": f"src/{alt_name}",
                    "reachableModules": [],
                    "customPorts": [],
                    "assets": [],
                    "blockers": [
                        {
                            "rule": "uncompiled_ts_file",
                            "file": f"src/{alt_name}",
                            "path": f"src/{alt_name}",
                            "line": 1,
                            "reason": "UNCOMPILED_TS",
                            "target": list(target_platforms)[0] if len(target_platforms) == 1 else list(target_platforms),
                            "targets": list(target_platforms),
                            "message": f"Entry `src/{alt_name}` is uncompiled TypeScript/JSX.",
                            "suggestion": "Compile TypeScript/JSX to standard ES module JS at src/main.js.",
                        }
                    ],
                }
        return {
            "ok": False,
            "code": "MISSING_ENTRY",
            "error": "Missing required portable entry file src/main.js (expected export function bootGame(port)).",
            "entry": "src/main.js",
            "reachableModules": [],
            "customPorts": [],
            "assets": [],
            "blockers": [],
        }

    modules_cache: dict[Path, ModuleInfo] = {}
    reachable_modules: dict[str, dict[str, Any]] = {}
    custom_ports: list[str] = []
    assets: dict[str, dict[str, Any]] = {}
    missing_deps: list[str] = []
    missing_assets: list[str] = []
    forbidden_refs: list[dict[str, Any]] = []
    ts_issues: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    dynamic_import_count = 0

    def load_mod(p: Path) -> ModuleInfo:
        if p not in modules_cache:
            rel = p.relative_to(root).as_posix()
            modules_cache[p] = analyze_module(p, rel)
        return modules_cache[p]

    # Step 1: Parse entry and verify `bootGame` callable export
    entry_mod = load_mod(main_js.resolve())
    if entry_mod.ts_issues:
        ts_issues.extend(entry_mod.ts_issues)

    found, exp_kind, exp_reason, exp_line = resolve_export_kind(entry_mod, "bootGame", root, modules_cache)
    boot_export_error: tuple[str, str] | None = None
    if not found:
        if entry_mod.default_export is not None:
            dk = entry_mod.default_export.kind
            if dk != "function":
                boot_export_error = (
                    "INVALID_BOOT_EXPORT",
                    f"src/main.js exports non-function default ({dk}: {entry_mod.default_export.reason or 'value'}) and lacks named function export `bootGame(port)`.",
                )
            else:
                boot_export_error = (
                    "MISSING_BOOT_EXPORT",
                    "src/main.js uses `export default` instead of required named function export `export function bootGame(port)`.",
                )
        else:
            exported_names = sorted(entry_mod.exports.keys())
            extra = f" (found exports: {', '.join(exported_names)})" if exported_names else " (no exports found)"
            boot_export_error = (
                "MISSING_BOOT_EXPORT",
                f"src/main.js does not export required function `bootGame(port)`{extra}.",
            )
    elif exp_kind != "function":
        boot_export_error = (
            "INVALID_BOOT_EXPORT",
            f"src/main.js exports `bootGame` at line {exp_line}, but static analysis determined it is `{exp_kind}` ({exp_reason}), not a function.",
        )

    # Step 2: BFS traverse reachable modules from `src/main.js`
    queue: list[tuple[Path, str]] = [(main_js.resolve(), "root")]
    visited: set[Path] = set()

    while queue:
        cur_path, imported_by = queue.pop(0)
        if cur_path in visited:
            continue
        visited.add(cur_path)

        try:
            rel_cur = cur_path.relative_to(root).as_posix()
        except ValueError:
            forbidden_refs.append({"path": str(cur_path), "reason": "PATH_TRAVERSAL"})
            continue

        if _is_symlink_within(root, cur_path):
            forbidden_refs.append({"path": rel_cur, "reason": "SYMLINK_REJECTED"})
            continue

        forb = is_forbidden_export_path(rel_cur)
        if forb:
            forbidden_refs.append({"path": rel_cur, "reason": forb})
            continue

        role = "entry" if rel_cur == "src/main.js" else ("custom_port" if _is_custom_port_rel(rel_cur) else "module")
        if role == "custom_port":
            custom_ports.append(rel_cur)
        reachable_modules[rel_cur] = {"path": rel_cur, "role": role, "importedBy": imported_by}

        if cur_path.suffix.lower() not in SCAN_EXTS:
            continue

        mod = load_mod(cur_path)
        if mod.ts_issues:
            ts_issues.extend(mod.ts_issues)

        dynamic_import_count += len(mod.dynamic_imports)
        blockers.extend(scan_module_blockers(mod, target_platforms=target_platforms))

        # Trace module imports / re-exports / static dynamic imports / static requires
        for edge in mod.imports:
            spec = edge.spec.strip()
            if not spec.startswith(("./", "../")):
                # External / bare SDK imports already recorded in scan_module_blockers
                continue
            target_path, target_rel, escaped = resolve_local_specifier(cur_path, spec, root)
            if escaped:
                missing_deps.append(f"{rel_cur} -> {spec} (escapes project root)")
                continue
            if target_path is None:
                missing_deps.append(f"{rel_cur} -> {target_rel}")
                continue
            if _is_symlink_within(root, target_path):
                forbidden_refs.append({"path": target_rel, "reason": "SYMLINK_REJECTED"})
                continue
            forb_dep = is_forbidden_export_path(target_rel)
            if forb_dep:
                forbidden_refs.append({"path": target_rel, "reason": forb_dep})
                continue
            if target_rel in MANAGED_PLATFORM_PORT_FILES:
                continue
            if target_path.suffix.lower() not in SCAN_EXTS and target_path.suffix.lower() != ".json":
                # Treated as imported asset
                assets[target_rel] = {"path": target_rel, "source": rel_cur, "line": edge.line}
                continue
            if target_path not in visited:
                queue.append((target_path, rel_cur))

        # Trace explicit local asset references in this module
        for aref in mod.asset_refs:
            spec = aref["spec"].split("?", 1)[0].split("#", 1)[0].strip()
            asset_path, asset_rel, escaped = resolve_local_specifier(cur_path, spec, root)
            if escaped:
                missing_assets.append(f"{rel_cur}:{aref['line']} -> {spec} (escapes project root)")
                continue
            if asset_path is None:
                missing_assets.append(f"{rel_cur}:{aref['line']} -> {asset_rel}")
                continue
            if _is_symlink_within(root, asset_path):
                forbidden_refs.append({"path": asset_rel, "reason": "SYMLINK_REJECTED"})
                continue
            forb_asset = is_forbidden_export_path(asset_rel)
            if forb_asset:
                forbidden_refs.append({"path": asset_rel, "reason": forb_asset})
                continue
            assets[asset_rel] = {"path": asset_rel, "source": f"{rel_cur}:{aref['line']}", "via": aref["via"]}

    # Step 3: Load explicit declared assets from manifest / argument
    declared_assets, manifest_errors = _load_declared_assets(root, asset_manifest=asset_manifest)
    for merr in manifest_errors:
        forbidden_refs.append({"path": "gamecraft.assets.json", "reason": merr})
    for raw_spec, src_label in declared_assets:
        clean_spec = raw_spec.replace("\\", "/").lstrip("/")
        cand = (root / clean_spec).resolve()
        try:
            rel_a = cand.relative_to(root).as_posix()
        except ValueError:
            missing_assets.append(f"{src_label} -> {raw_spec} (escapes project root)")
            continue
        if _is_symlink_within(root, cand):
            forbidden_refs.append({"path": rel_a, "reason": "SYMLINK_REJECTED"})
            continue
        forb_a = is_forbidden_export_path(rel_a)
        if forb_a:
            forbidden_refs.append({"path": rel_a, "reason": forb_a})
            continue
        if not cand.is_file():
            missing_assets.append(f"{src_label} -> {rel_a}")
            continue
        assets[rel_a] = {"path": rel_a, "source": src_label, "via": "manifest"}

    return {
        "ok": (
            boot_export_error is None
            and not ts_issues
            and not missing_deps
            and not missing_assets
            and not forbidden_refs
            and not blockers
        ),
        "entry": "src/main.js",
        "bootExport": {
            "found": found,
            "kind": exp_kind,
            "reason": exp_reason,
            "line": exp_line,
            "valid": boot_export_error is None,
        },
        "bootExportError": boot_export_error,
        "reachableModules": sorted(reachable_modules.keys()),
        "moduleMeta": reachable_modules,
        "customPorts": sorted(set(custom_ports)),
        "assets": sorted(assets.keys()),
        "assetMeta": assets,
        "missingDependencies": sorted(set(missing_deps)),
        "missingAssets": sorted(set(missing_assets)),
        "forbiddenRefs": forbidden_refs,
        "tsIssues": ts_issues,
        "blockers": blockers,
        "dynamicImportCount": dynamic_import_count,
    }


def inspect_portable_compatibility(
    project_root: str | Path,
    *,
    platform: str | None = None,
) -> dict[str, Any]:
    """Read-only static scan of game logic (including user-authored `ports/` files) for Mini-Game portability.

    Managed GameCraft platform adapter files (`browserPort.js`, `browserEntry.js`, `portablePort.d.ts`, `wxPort.js`, `ttPort.js`)
    are excluded because they are swapped per target on export.
    User-authored files under `src/ports/` or `ports/` ARE scanned and validated!

    Hard-fails (`ok=False, portableReady=False`) on:
    - missing/invalid `bootGame` export when `src/main.js` exists
    - uncompiled TS/TSX/JSX files or TS syntax inside JS modules
    - missing referenced local assets
    """
    root = Path(project_root).resolve()
    target_platforms: tuple[str, ...] = (platform,) if platform in ("mini_wx", "mini_tt") else ("mini_wx", "mini_tt")
    targets_list = ["web", "mini_wx", "mini_tt"]

    if not root.exists() or not root.is_dir():
        return {
            "ok": False,
            "code": "MISSING_ENTRY",
            "status": "missing_root",
            "portableReady": False,
            "scannedFiles": 0,
            "blockerCount": 1,
            "blockers": [
                {
                    "rule": "missing_root",
                    "file": str(root),
                    "path": str(root),
                    "line": 0,
                    "reason": "MISSING_ROOT",
                    "target": list(target_platforms),
                    "targets": list(target_platforms),
                    "message": "Project root not found.",
                    "suggestion": "Verify the active project directory exists.",
                }
            ],
            "targets": targets_list,
        }

    blockers: list[dict[str, Any]] = []
    ts_issues: list[dict[str, Any]] = []
    missing_assets: list[str] = []
    scanned_paths: set[str] = set()
    main_js = root / "src" / "main.js"
    has_uncompiled_main = any((root / "src" / nm).is_file() for nm in ("main.ts", "main.tsx", "main.jsx"))

    graph_info: dict[str, Any] | None = None
    if main_js.is_file() or has_uncompiled_main:
        graph_info = build_dependency_graph(root, platform=platform)
        for rel in graph_info.get("reachableModules", []):
            scanned_paths.add(rel)
        ts_issues.extend(graph_info.get("tsIssues", []))
        missing_assets.extend(graph_info.get("missingAssets", []))
        blockers.extend(graph_info.get("blockers", []))

        boot_err = graph_info.get("bootExportError")
        if boot_err is not None:
            err_code, err_msg = boot_err
            blockers.append(
                {
                    "rule": "invalid_boot_export" if err_code == "INVALID_BOOT_EXPORT" else "missing_boot_export",
                    "file": graph_info.get("entry", "src/main.js"),
                    "path": graph_info.get("entry", "src/main.js"),
                    "line": int(graph_info.get("bootExport", {}).get("line") or 1),
                    "reason": err_code,
                    "target": list(target_platforms),
                    "targets": list(target_platforms),
                    "message": err_msg,
                    "suggestion": "Export a callable named function `export function bootGame(port) { ... }` from src/main.js.",
                }
            )
            return {
                "ok": False,
                "code": err_code,
                "status": "invalid_entry",
                "error": err_msg,
                "portableReady": False,
                "exportReady": False,
                "scannedFiles": max(len(scanned_paths), 1),
                "blockerCount": len(blockers),
                "blockers": blockers,
                "entryStatus": err_code,
                "bootExport": graph_info.get("bootExport"),
                "targets": targets_list,
            }

        if graph_info.get("code") == "UNCOMPILED_TS":
            return {
                "ok": False,
                "code": "UNCOMPILED_TS",
                "status": "uncompiled_ts",
                "error": graph_info.get("error"),
                "portableReady": False,
                "exportReady": False,
                "scannedFiles": max(len(scanned_paths), 1),
                "blockerCount": len(blockers),
                "blockers": blockers,
                "targets": targets_list,
            }

    # Also scan ALL remaining non-managed JS/TS/JSX files in project (including user-authored `ports/`)
    dedup_keys: set[tuple[str, str, int, str]] = {
        (str(b.get("rule") or ""), str(b.get("file") or ""), int(b.get("line") or 0), str(b.get("reason") or ""))
        for b in blockers
    }

    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SCAN_EXTS:
            continue
        rel = path.relative_to(root).as_posix()
        if rel.endswith(".d.ts"):
            continue
        parts = set(path.relative_to(root).parts[:-1])
        if parts & SKIP_DIRS:
            continue
        if rel in MANAGED_PLATFORM_PORT_FILES:
            continue
        if rel in scanned_paths:
            continue
        scanned_paths.add(rel)
        mod = analyze_module(path, rel)
        if mod.ts_issues:
            ts_issues.extend(mod.ts_issues)
        for b in scan_module_blockers(mod, target_platforms=target_platforms):
            k = (str(b.get("rule") or ""), str(b.get("file") or ""), int(b.get("line") or 0), str(b.get("reason") or ""))
            if k not in dedup_keys:
                dedup_keys.add(k)
                blockers.append(b)

    scanned = len(scanned_paths)
    if scanned == 0:
        return {
            "ok": True,
            "status": "empty_no_logic",
            "portableReady": False,
            "exportReady": False,
            "scannedFiles": 0,
            "blockerCount": 1,
            "blockers": [
                {
                    "rule": "no_game_logic_found",
                    "file": "",
                    "path": "",
                    "line": 0,
                    "reason": "NO_GAME_LOGIC",
                    "target": list(target_platforms),
                    "targets": list(target_platforms),
                    "message": "No portable game logic files found to scan; empty project cannot be marked portable-ready.",
                    "suggestion": "Add portable ES module game logic under src/ with src/main.js exporting bootGame(port).",
                }
            ],
            "targets": targets_list,
        }

    # Uncompiled TS issues -> hard reject (ok=False, code="UNCOMPILED_TS")
    if ts_issues:
        for tsi in ts_issues:
            k = (str(tsi.get("rule") or ""), str(tsi.get("file") or ""), int(tsi.get("line") or 0), "UNCOMPILED_TS")
            if k not in dedup_keys:
                dedup_keys.add(k)
                blockers.append(
                    {
                        "rule": tsi["rule"],
                        "file": tsi["file"],
                        "path": tsi["path"],
                        "line": tsi["line"],
                        "reason": "UNCOMPILED_TS",
                        "target": list(target_platforms),
                        "targets": list(target_platforms),
                        "message": tsi["message"],
                        "suggestion": "Compile TypeScript/JSX files to standard JavaScript ES modules before Mini-Game export.",
                    }
                )
        return {
            "ok": False,
            "code": "UNCOMPILED_TS",
            "status": "uncompiled_ts",
            "error": ts_issues[0]["message"],
            "portableReady": False,
            "exportReady": False,
            "scannedFiles": scanned,
            "blockerCount": len(blockers),
            "blockers": blockers,
            "targets": targets_list,
        }

    # Missing referenced local assets -> hard reject (ok=False, code="MISSING_ASSET")
    if missing_assets:
        for ma in missing_assets:
            blockers.append(
                {
                    "rule": "missing_asset",
                    "file": ma.split(" -> ", 1)[0].split(":", 1)[0],
                    "path": ma.split(" -> ", 1)[0].split(":", 1)[0],
                    "line": 0,
                    "reason": "MISSING_ASSET",
                    "target": list(target_platforms),
                    "targets": list(target_platforms),
                    "message": f"Missing referenced local asset: {ma}",
                    "suggestion": "Add the missing asset file locally or fix its relative path.",
                }
            )
        return {
            "ok": False,
            "code": "MISSING_ASSET",
            "status": "missing_asset",
            "error": f"Missing referenced local assets: {', '.join(missing_assets)}",
            "portableReady": False,
            "exportReady": False,
            "scannedFiles": scanned,
            "blockerCount": len(blockers),
            "blockers": blockers,
            "missingAssets": missing_assets,
            "targets": targets_list,
        }

    ready = len(blockers) == 0
    return {
        "ok": True,
        "status": "static_clean" if ready else "blockers_found",
        "portableReady": ready,
        "exportReady": ready and main_js.is_file(),
        "entryStatus": "valid_boot_export" if main_js.is_file() else "missing_main_js",
        "scannedFiles": scanned,
        "blockerCount": len(blockers),
        "blockers": blockers,
        "customPorts": sorted(p for p in scanned_paths if _is_custom_port_rel(p)),
        "targets": targets_list,
    }


def export_minigame_project(
    project_root: str | Path,
    *,
    platform: str,
    project_id: str = "",
    app_id: str = "",
    asset_manifest: list[str] | None = None,
) -> dict[str, Any]:
    """Export an independent WeChat (mini_wx) or Douyin (mini_tt) Mini-Game project from reachable portable core logic.

    Copies ONLY:
    - Reachable JS/MJS/CJS/JSON modules traced from src/main.js (including passing user-authored ports/)
    - Explicitly referenced/declared local assets (supporting Chinese & relative paths)
    - Freshly generated managed platform adapter and sanitized config files

    NEVER copies unreferenced .txt/notes/logs/secrets/.env/.gamecraft/build artifacts.
    """
    plat = str(platform or "").strip().lower()
    if plat not in ("mini_wx", "mini_tt"):
        return {
            "ok": False,
            "code": "UNSUPPORTED_PROFILE",
            "stage": "mini.export",
            "portableReady": False,
            "runtimeVerified": False,
            "verifiedLevel": "none",
            "error": f"Unsupported mini-game platform: {platform}. Expected 'mini_wx' or 'mini_tt'.",
        }

    root = Path(project_root).resolve()
    if not root.exists() or not root.is_dir():
        return {
            "ok": False,
            "code": "MISSING_ENTRY",
            "stage": "mini.export",
            "portableReady": False,
            "runtimeVerified": False,
            "verifiedLevel": "none",
            "error": f"Project root not found: {root}",
        }

    pid = str(project_id or root.name)
    adapter_version = WX_ADAPTER_VERSION if plat == "mini_wx" else TT_ADAPTER_VERSION

    # Step 1: Rigorous entrypoint + reachable dependency graph + asset + TS + custom port analysis
    graph = build_dependency_graph(root, platform=plat, asset_manifest=asset_manifest)

    if graph.get("code") == "MISSING_ENTRY":
        return {
            "ok": False,
            "code": "MISSING_ENTRY",
            "stage": "mini.export",
            "portableReady": False,
            "runtimeVerified": False,
            "verifiedLevel": "none",
            "error": graph["error"],
            "compatibility": graph,
        }

    if graph.get("code") == "UNCOMPILED_TS" or graph.get("tsIssues"):
        ts_list = graph.get("tsIssues") or []
        return {
            "ok": False,
            "code": "UNCOMPILED_TS",
            "stage": "mini.export",
            "portableReady": False,
            "runtimeVerified": False,
            "verifiedLevel": "none",
            "error": graph.get("error") or (ts_list[0]["message"] if ts_list else "Uncompiled TypeScript/JSX detected."),
            "tsIssues": ts_list,
            "compatibility": graph,
        }

    boot_err = graph.get("bootExportError")
    if boot_err is not None:
        err_code, err_msg = boot_err
        return {
            "ok": False,
            "code": err_code,
            "stage": "mini.export",
            "portableReady": False,
            "runtimeVerified": False,
            "verifiedLevel": "none",
            "error": err_msg,
            "bootExport": graph.get("bootExport"),
            "compatibility": graph,
        }

    if graph.get("forbiddenRefs"):
        return {
            "ok": False,
            "code": "UNSUPPORTED_PROFILE",
            "stage": "mini.export",
            "portableReady": False,
            "runtimeVerified": False,
            "verifiedLevel": "none",
            "error": f"Forbidden/unsafe file references rejected: {graph['forbiddenRefs']}",
            "forbiddenRefs": graph["forbiddenRefs"],
            "compatibility": graph,
        }

    if graph.get("missingAssets"):
        return {
            "ok": False,
            "code": "MISSING_ASSET",
            "stage": "mini.export",
            "portableReady": False,
            "runtimeVerified": False,
            "verifiedLevel": "none",
            "error": f"Missing referenced local assets: {', '.join(graph['missingAssets'])}",
            "missingAssets": graph["missingAssets"],
            "compatibility": graph,
        }

    if graph.get("missingDependencies"):
        return {
            "ok": False,
            "code": "MISSING_DEPENDENCY",
            "stage": "mini.export",
            "portableReady": False,
            "runtimeVerified": False,
            "verifiedLevel": "none",
            "error": f"Missing referenced local module dependencies: {', '.join(graph['missingDependencies'])}",
            "missingDependencies": graph["missingDependencies"],
            "compatibility": graph,
        }

    blockers = graph.get("blockers") or []
    dyn_blockers = [b for b in blockers if b.get("reason") == "DYNAMIC_IMPORT"]
    if dyn_blockers:
        return {
            "ok": False,
            "code": "UNSUPPORTED_PROFILE",
            "stage": "mini.export",
            "portableReady": False,
            "runtimeVerified": False,
            "verifiedLevel": "none",
            "error": f"Non-static dynamic import() is not supported for mini-game export: {dyn_blockers[0]['message']}",
            "blockers": blockers,
            "unsupportedDynamicImports": [f"{b['path']}:{b['line']} {b.get('snippet', '')}" for b in dyn_blockers],
            "compatibility": graph,
        }

    sdk_blockers = [b for b in blockers if b.get("reason") in ("UNKNOWN_SDK", "EXTERNAL_CDN")]
    if blockers:
        return {
            "ok": False,
            "code": "UNSUPPORTED_PROFILE" if len(sdk_blockers) == len(blockers) else "BUILD_FAILED",
            "stage": "mini.export",
            "portableReady": False,
            "runtimeVerified": False,
            "verifiedLevel": "none",
            "error": f"Project failed portability scan ({len(blockers)} blocker(s)); fix blockers before exporting to {plat}.",
            "blockerCount": len(blockers),
            "blockers": blockers,
            "compatibility": graph,
        }

    # Step 2: Compute coreRevision over ONLY reachable core files + explicit assets
    reachable_modules: list[str] = list(graph["reachableModules"])
    asset_files: list[str] = list(graph["assets"])
    core_files = sorted(set(reachable_modules) | set(asset_files))
    core_revision = _compute_core_revision(root, core_files)

    # Track how many files under src/ were intentionally skipped (not reachable)
    skipped_unreachable = 0
    src_dir = root / "src"
    core_set = set(core_files)
    if src_dir.is_dir():
        for p in src_dir.rglob("*"):
            if not p.is_file():
                continue
            rel = p.relative_to(root).as_posix()
            if rel in core_set or rel in MANAGED_PLATFORM_PORT_FILES or rel.endswith(".d.ts"):
                continue
            skipped_unreachable += 1

    # Step 3: Stage isolated target directory
    exports_root = root / "exports"
    exports_root.mkdir(parents=True, exist_ok=True)
    ts_sec = int(time.time())
    rand_hex = uuid.uuid4().hex[:6]
    export_id = f"{plat}-{ts_sec}-{rand_hex}"
    target_build_id = f"{plat}-{core_revision[:12]}-{ts_sec}-{rand_hex}"
    staging_dir = exports_root / f".staging-{export_id}"
    export_dir = exports_root / export_id
    (staging_dir / "src" / "ports").mkdir(parents=True, exist_ok=True)

    manifest_entries: list[dict[str, Any]] = []
    copied: list[str] = []
    excluded_files: list[str] = []

    try:
        module_meta = graph.get("moduleMeta", {})
        asset_meta = graph.get("assetMeta", {})

        for rel in core_files:
            forb = is_forbidden_export_path(rel)
            if forb:
                excluded_files.append(f"{rel}:{forb}")
                continue
            src_path = root / rel
            if not src_path.is_file() or _is_symlink_within(root, src_path):
                raise FileNotFoundError(f"Reachable file disappeared or is a symlink: {rel}")
            dst_path = staging_dir / rel
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_path, dst_path)
            digest = _sha256_file(dst_path)
            size_bytes = dst_path.stat().st_size
            copied.append(rel)
            if rel in module_meta:
                role = module_meta[rel]["role"]
                source = module_meta[rel]["importedBy"]
            else:
                role = "asset"
                source = asset_meta.get(rel, {}).get("source", "manifest")
            manifest_entries.append(
                {
                    "path": rel,
                    "sizeBytes": size_bytes,
                    "sha256": digest,
                    "role": role,
                    "source": source,
                }
            )

        # Verify core source revision did not drift during copy
        post_revision = _compute_core_revision(root, core_files)
        if post_revision != core_revision:
            shutil.rmtree(staging_dir, ignore_errors=True)
            return {
                "ok": False,
                "code": "STALE_REVISION",
                "stage": "mini.export",
                "portableReady": True,
                "runtimeVerified": False,
                "verifiedLevel": "none",
                "error": "Core source files changed while staging mini-game export; retry export.",
                "previousCoreRevision": core_revision,
                "currentCoreRevision": post_revision,
            }

        # Step 4: Write managed platform adapter & sanitized config (zero tokens/secrets)
        if plat == "mini_wx":
            adapter_rel = "src/ports/wxPort.js"
            adapter_content = WX_PORT_JS
            game_js_content = (
                'import { createWxPort } from "./src/ports/wxPort.js";\n'
                'import { bootGame } from "./src/main.js";\n'
                "bootGame(createWxPort());\n"
            )
            game_json_content = json.dumps({"deviceOrientation": "landscape", "showStatusBar": False}, indent=2, ensure_ascii=False)
            project_cfg_content = json.dumps(
                {
                    "projectname": pid,
                    "appid": app_id or "touristappid",
                    "compileType": "game",
                    "setting": {"es6": True, "minified": False},
                },
                indent=2,
                ensure_ascii=False,
            )
        else:
            adapter_rel = "src/ports/ttPort.js"
            adapter_content = TT_PORT_JS
            game_js_content = (
                'import { createTtPort } from "./src/ports/ttPort.js";\n'
                'import { bootGame } from "./src/main.js";\n'
                "bootGame(createTtPort());\n"
            )
            game_json_content = json.dumps({"deviceOrientation": "landscape"}, indent=2, ensure_ascii=False)
            project_cfg_content = json.dumps(
                {
                    "projectname": pid,
                    "appid": app_id or "tt_dev_appid",
                    "setting": {"es6": True},
                },
                indent=2,
                ensure_ascii=False,
            )

        generated = (
            (adapter_rel, adapter_content, "platform_adapter"),
            ("game.js", game_js_content, "platform_adapter"),
            ("game.json", game_json_content, "platform_config"),
            ("project.config.json", project_cfg_content, "platform_config"),
        )
        for rel, content, role in generated:
            dst = staging_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            raw_bytes = content.encode("utf-8")
            dst.write_bytes(raw_bytes)
            copied.append(rel)
            manifest_entries.append(
                {
                    "path": rel,
                    "sizeBytes": len(raw_bytes),
                    "sha256": _sha256_bytes(raw_bytes),
                    "role": role,
                    "source": f"generated:{adapter_version}",
                }
            )

        config_digest = _sha256_bytes(
            (f"game.json:{game_json_content}\nproject.config.json:{project_cfg_content}").encode("utf-8")
        )
        manifest_entries.sort(key=lambda e: e["path"])
        artifact_digest = _sha256_bytes(
            "\n".join(f"{e['path']}:{e['sizeBytes']}:{e['sha256']}:{e['role']}" for e in manifest_entries).encode("utf-8")
        )
        coverage = {
            "scannedFiles": len(reachable_modules),
            "reachableModules": len(reachable_modules),
            "customPorts": len(graph.get("customPorts", [])),
            "assetsCopied": len(asset_files),
            "excludedFiles": len(excluded_files),
            "skippedUnreachable": skipped_unreachable,
            "dynamicImports": int(graph.get("dynamicImportCount", 0)),
            "blockerCount": 0,
        }

        manifest_doc = {
            "schemaVersion": "1.1",
            "projectId": pid,
            "platform": plat,
            "targetBuildId": target_build_id,
            "exportId": export_id,
            "coreRevision": core_revision,
            "adapterVersion": adapter_version,
            "configDigest": config_digest,
            "artifactDigest": artifact_digest,
            "verifiedLevel": "static_export",
            "runtimeVerified": False,
            "simulator": "not_run",
            "device": "not_run",
            "coverage": coverage,
            "files": manifest_entries,
        }
        manifest_path = staging_dir / "gamecraft.manifest.json"
        manifest_path.write_text(json.dumps(manifest_doc, indent=2, ensure_ascii=False), encoding="utf-8")
        copied.append("gamecraft.manifest.json")

        staging_dir.rename(export_dir)
    except Exception as exc:
        shutil.rmtree(staging_dir, ignore_errors=True)
        return {
            "ok": False,
            "code": "BUILD_FAILED",
            "stage": "mini.export",
            "portableReady": False,
            "runtimeVerified": False,
            "verifiedLevel": "none",
            "error": f"Failed while staging mini-game export: {exc}",
        }

    return {
        "ok": True,
        "projectId": pid,
        "platform": plat,
        "exportId": export_id,
        "targetBuildId": target_build_id,
        "coreRevision": core_revision,
        "adapterVersion": adapter_version,
        "configDigest": config_digest,
        "artifactDigest": artifact_digest,
        "exportDir": str(export_dir),
        "files": sorted(set(copied)),
        "manifest": manifest_entries,
        "coverage": coverage,
        "verifiedLevel": "static_export",
        "runtimeVerified": False,
        "simulator": "not_run",
        "device": "not_run",
    }
