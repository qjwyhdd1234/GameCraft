"""Batch 4.0 W1/W2/W3/W6: Neutral Web project inspect, initialize, immutable snapshot build, and minimal runtime export."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

from ..portable2d.contracts import (
    BROWSER_PORT_JS,
    PORTABLE_PORT_DTS,
    inspect_portable_compatibility,
)

_SKIP_DIRS = {".git", "node_modules", ".gamecraft", "dist", "exports", "__pycache__"}
_RUNTIME_EXTS = {
    ".html",
    ".htm",
    ".js",
    ".mjs",
    ".cjs",
    ".css",
    ".json",
    ".svg",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".mp3",
    ".wav",
    ".ogg",
    ".m4a",
    ".glsl",
    ".vert",
    ".frag",
    ".wasm",
    ".glb",
    ".gltf",
    ".bin",
}
_LOCAL_REF_RE = re.compile(r"""(?:src|href)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_FETCH_REF_RE = re.compile(r"""fetch\(\s*["']([^"']+)["']""", re.IGNORECASE)
_JS_IMPORT_RE = re.compile(
    r"""(?:import|export)\s+(?:[^'"]*?\s+from\s+)?["'](\.[^"']+)["']"""
    r"""|import\(\s*["'](\.[^"']+)["']\s*\)"""
    r"""|require\(\s*["'](\.[^"']+)["']\s*\)"""
)
_NEW_URL_RE = re.compile(r"""new\s+URL\(\s*["']([^"']+)["']\s*,\s*import\.meta\.url\s*\)""")
_EXTERNAL_URL_RE = re.compile(r"^(?:https?:|data:|blob:|mailto:|javascript:|//|#)", re.IGNORECASE)
_SCRIPT_TAG_RE = re.compile(r"""<script\b([^>]*)>""", re.IGNORECASE)
_BARE_IMPORT_RE = re.compile(
    r"""(?:^|\n)\s*(?:import|export)\s+(?:[^'"\n]*?\s+from\s+)?["']([^."'/][^"']*)["']"""
    r"""|(?:^|\n)\s*import\(\s*["']([^."'/][^"']*)["']\s*\)"""
)
_IMPORTMAP_RE = re.compile(r"""<script\b[^>]*type\s*=\s*["']importmap["'][^>]*>(.*?)</script>""", re.IGNORECASE | re.DOTALL)
_BUNDLER_CONFIG_NAMES = {
    "vite.config.js",
    "vite.config.ts",
    "vite.config.mjs",
    "webpack.config.js",
    "webpack.config.cjs",
    "rollup.config.js",
    "rollup.config.mjs",
    "esbuild.config.js",
    "esbuild.config.mjs",
    "parcel.config.json",
    ".parcelrc",
}
_BUILD_SCRIPT_KEYS = ("build", "compile", "bundle", "dev", "start", "preview", "prepare", "prebuild", "postbuild")
_LIFECYCLE_SCRIPT_KEYS = ("preinstall", "install", "postinstall", "prepublish", "preprepare")
_PHASER_MARKER_RE = re.compile(r"""(?:["']phaser(?:\/[^"']*)?["']|\bPhaser\.Game\b)""", re.IGNORECASE)
_THREE_MARKER_RE = re.compile(r"""(?:["']three(?:\/[^"']*)?["']|\bTHREE\.(?:Scene|WebGLRenderer)\b)""", re.IGNORECASE)
_CJS_MARKER_RE = re.compile(r"""(?:\brequire\s*\(|\bmodule\.exports\b|\bexports\.\w+\s*=)""")
_ESM_MARKER_RE = re.compile(r"""(?:^|\n)\s*(?:import\s+(?:[\w*{]|\s)|export\s+(?:default|const|let|var|function|class|\{))""")


def _strip_js_comments(code: str) -> str:
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.DOTALL)
    code = re.sub(r"(^|[^\:])//[^\n]*", r"\1", code)
    return code


def _read_importmap_keys(html_text: str) -> set[str]:
    keys: set[str] = set()
    for body in _IMPORTMAP_RE.findall(html_text):
        try:
            obj = json.loads(body)
            imports = obj.get("imports") if isinstance(obj, dict) else None
            if isinstance(imports, dict):
                for k in imports.keys():
                    if isinstance(k, str) and k.strip():
                        keys.add(k.strip())
        except Exception:
            continue
    return keys


def _is_bare_spec_mapped(spec: str, importmap_keys: set[str]) -> bool:
    if spec in importmap_keys:
        return True
    for key in importmap_keys:
        if key.endswith("/") and spec.startswith(key):
            return True
    return False


def _detect_web_profile(
    root: Path,
    files: list[str],
    collected: dict[str, Any],
    *,
    entry_html: str,
    has_portable_port: bool,
) -> dict[str, Any]:
    """Read-only project profiling (D-01 / T32 / T33 / T34 / T38). Never executes scripts or installs deps."""
    unsupported: list[str] = []
    scripts_detected: list[str] = []
    custom_scripts: list[str] = []
    lifecycle_scripts: list[str] = []
    deps: set[str] = set()
    pkg_type = ""
    pkg_obj: dict[str, Any] | None = None

    if "package.json" in files:
        pkg_path = root / "package.json"
        try:
            if pkg_path.stat().st_size <= 256 * 1024:
                parsed = json.loads(pkg_path.read_text(encoding="utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    pkg_obj = parsed
        except Exception:
            unsupported.append("invalid_package_json")

    if pkg_obj is not None:
        raw_type = pkg_obj.get("type")
        if isinstance(raw_type, str):
            pkg_type = raw_type.strip().lower()
        for sec in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
            sec_obj = pkg_obj.get(sec)
            if isinstance(sec_obj, dict):
                deps.update(str(k).strip().lower() for k in sec_obj.keys())
        scripts_obj = pkg_obj.get("scripts")
        if isinstance(scripts_obj, dict):
            scripts_detected = sorted(str(k).strip() for k in scripts_obj.keys() if str(k).strip())
            for sk in scripts_detected:
                sk_low = sk.lower()
                if sk_low in _LIFECYCLE_SCRIPT_KEYS:
                    lifecycle_scripts.append(sk)
                if sk_low in _BUILD_SCRIPT_KEYS or sk_low in _LIFECYCLE_SCRIPT_KEYS or sk_low not in ("test",):
                    custom_scripts.append(sk)
            if custom_scripts:
                unsupported.append(f"custom_scripts_not_executed: {', '.join(custom_scripts)}")

    uncompiled_files = sorted(
        f for f in files if f.lower().endswith((".ts", ".tsx")) and not f.lower().endswith(".d.ts")
    )
    bundler_configs = sorted(f for f in files if Path(f).name.lower() in _BUNDLER_CONFIG_NAMES)
    if bundler_configs:
        unsupported.append(f"bundler_config_requires_build: {', '.join(bundler_configs)}")

    html_text = ""
    has_module_script = False
    has_classic_script = False
    external_scripts: list[str] = []
    importmap_keys: set[str] = set()
    if entry_html:
        try:
            html_text = (root / entry_html).read_text(encoding="utf-8", errors="replace")
        except OSError:
            html_text = ""
        importmap_keys = _read_importmap_keys(html_text)
        for attrs in _SCRIPT_TAG_RE.findall(html_text):
            if re.search(r"""type\s*=\s*["']module["']""", attrs, re.IGNORECASE):
                has_module_script = True
            elif not re.search(r"""type\s*=\s*["']importmap["']""", attrs, re.IGNORECASE):
                has_classic_script = True
        for ref in _LOCAL_REF_RE.findall(html_text):
            if _EXTERNAL_URL_RE.match(ref.strip()) and ref.strip().lower().startswith(("http://", "https://", "//")):
                external_scripts.append(ref.strip())

    has_esm_code = has_module_script
    has_cjs_code = False
    bare_imports: list[str] = []
    phaser_detected = any(d == "phaser" or d.startswith("phaser/") for d in deps) or any(
        "phaser" in Path(f).name.lower() and f.lower().endswith((".js", ".mjs")) for f in files
    )
    three_dep = any(d == "three" or d.startswith("three/") for d in deps)
    three_detected = three_dep or any(
        "three" in Path(f).name.lower() and f.lower().endswith((".js", ".mjs")) for f in files
    )
    if _PHASER_MARKER_RE.search(html_text):
        phaser_detected = True
    if _THREE_MARKER_RE.search(html_text):
        three_detected = True

    runtime_paths: list[Path] = list(collected.get("files") or [])
    for p in runtime_paths:
        if p.suffix.lower() not in (".js", ".mjs", ".cjs"):
            continue
        try:
            raw = p.read_bytes()[:128 * 1024].decode("utf-8", errors="replace")
        except OSError:
            continue
        code = _strip_js_comments(raw)
        if _PHASER_MARKER_RE.search(code):
            phaser_detected = True
        if _THREE_MARKER_RE.search(code):
            three_detected = True
        if _ESM_MARKER_RE.search(code):
            has_esm_code = True
        if _CJS_MARKER_RE.search(code):
            has_cjs_code = True
        for m in _BARE_IMPORT_RE.finditer(code):
            spec = (m.group(1) or m.group(2) or "").strip()
            if not spec or _EXTERNAL_URL_RE.match(spec):
                continue
            if not _is_bare_spec_mapped(spec, importmap_keys) and spec not in bare_imports:
                bare_imports.append(spec)

    # Also check .ts/.tsx files for engine markers (without running them!)
    for rel_ts in uncompiled_files[:40]:
        try:
            ts_raw = (root / rel_ts).read_bytes()[:64 * 1024].decode("utf-8", errors="replace")
        except OSError:
            continue
        if _PHASER_MARKER_RE.search(ts_raw):
            phaser_detected = True
        if _THREE_MARKER_RE.search(ts_raw):
            three_detected = True

    uncompiled_refs = list(collected.get("uncompiledTs") or [])
    missing_refs = list(collected.get("missingRefs") or [])
    if uncompiled_refs:
        unsupported.append(f"uncompiled_typescript_cannot_run_directly: {', '.join(uncompiled_refs)}")
    elif uncompiled_files and not entry_html:
        unsupported.append(f"uncompiled_typescript_requires_build: {', '.join(uncompiled_files[:10])}")
    if bare_imports:
        unsupported.append(f"bare_module_import_requires_bundle: {', '.join(sorted(bare_imports)[:10])}")
    if missing_refs:
        unsupported.append(f"missing_local_ref: {', '.join(missing_refs[:10])}")
    if external_scripts:
        unsupported.append(f"external_url_ref: {', '.join(external_scripts[:5])}")

    # Determine moduleFormat
    if has_esm_code and has_cjs_code:
        module_format = "mixed"
    elif has_esm_code or pkg_type == "module":
        module_format = "esm"
    elif has_cjs_code or pkg_type == "commonjs":
        module_format = "cjs"
    elif has_classic_script:
        module_format = "classic"
    else:
        module_format = "unknown"

    # Determine profile
    has_build_script = any(s.lower() in _BUILD_SCRIPT_KEYS for s in scripts_detected)
    needs_build_to_run = bool(uncompiled_refs or bare_imports or (not entry_html and (has_build_script or bundler_configs or uncompiled_files)))
    if phaser_detected:
        profile = "phaser"
    elif three_detected:
        profile = "three"
    elif has_portable_port:
        profile = "portable2d"
    elif needs_build_to_run or (custom_scripts and not entry_html):
        profile = "custom_build"
    elif entry_html:
        profile = "static_html"
    else:
        profile = "unknown"

    # Determine expectedBuildStep
    if uncompiled_refs:
        expected_build_step = "compile_typescript"
    elif bare_imports:
        expected_build_step = "bundle_bare_modules"
    elif has_build_script and not entry_html:
        build_cmd = next((s for s in scripts_detected if s.lower() == "build"), scripts_detected[0])
        expected_build_step = f"npm run {build_cmd} (requires user approval)"
    elif bundler_configs and not entry_html:
        expected_build_step = "run_bundler (requires user approval)"
    elif not entry_html:
        expected_build_step = "create_index_html" if profile != "unknown" else "unknown_entry"
    else:
        expected_build_step = "none"

    requires_user_approval = bool(custom_scripts or lifecycle_scripts or (bare_imports and pkg_obj is not None))
    runtime_available = bool(
        entry_html
        and not uncompiled_refs
        and not missing_refs
        and not bare_imports
    )
    runtime_assets = [p.relative_to(root).as_posix() for p in runtime_paths]

    return {
        "profile": profile,
        "moduleFormat": module_format,
        "runtimeAssets": runtime_assets[:200],
        "runtimeAssetCount": len(runtime_assets),
        "unsupported": unsupported,
        "expectedBuildStep": expected_build_step,
        "requiresUserApproval": requires_user_approval,
        "runtimeAvailable": runtime_available,
        "uncompiledFiles": uncompiled_files[:40],
        "scriptsDetected": scripts_detected,
        "customScriptsDetected": custom_scripts,
        "bareImports": sorted(bare_imports),
        "bundlerConfigs": bundler_configs,
        "missingRefs": missing_refs,
    }


def _is_runtime_asset(rel_path: Path, *, explicit_refs: set[str] | None = None) -> bool:
    if set(rel_path.parts[:-1]) & _SKIP_DIRS:
        return False
    if any(part.startswith(".") for part in rel_path.parts):
        return False
    name = rel_path.name.lower()
    if name.endswith(".d.ts"):
        return False
    rel_posix = rel_path.as_posix()
    if explicit_refs and rel_posix in explicit_refs:
        return True
    suffix = rel_path.suffix.lower()
    if suffix == ".json":
        # Exclude arbitrary unreferenced root JSON files (e.g. personal notes.json)
        if len(rel_path.parts) == 1:
            return name in ("manifest.json", "gamecraft.web.json")
        return rel_path.parts[0].lower() in ("src", "assets", "data", "levels", "config", "public")
    return suffix in _RUNTIME_EXTS


def collect_web_runtime_assets(root: Path) -> dict[str, Any]:
    """Single source of truth for runtime files, explicit asset refs, and missing/uncompiled dependencies."""
    root = root.resolve()
    missing_refs: list[str] = []
    uncompiled_ts: list[str] = []
    explicit_refs: set[str] = set()
    js_queue: list[Path] = []
    js_seen: set[Path] = set()

    def _record_target(ref_raw: str, base_dir: Path) -> None:
        ref_clean = ref_raw.split("?", 1)[0].split("#", 1)[0].strip()
        if not ref_clean or _EXTERNAL_URL_RE.match(ref_clean):
            return
        # A static server neither probes other directories nor infers extensions.
        base = root if ref_clean.startswith("/") else base_dir
        cand = (base / ref_clean.lstrip("/")).resolve()
        try:
            rel_ref = cand.relative_to(root).as_posix()
        except ValueError:
            if ref_clean not in missing_refs:
                missing_refs.append(ref_clean)
            return
        if not cand.is_file():
            if ref_clean not in missing_refs:
                missing_refs.append(ref_clean)
            return
        if cand.suffix.lower() in (".ts", ".tsx"):
            if rel_ref not in uncompiled_ts:
                uncompiled_ts.append(rel_ref)
            return
        explicit_refs.add(rel_ref)
        if cand.suffix.lower() in (".js", ".mjs", ".cjs") and cand not in js_seen:
            js_queue.append(cand)

    entry_file = root / "index.html"
    if entry_file.is_file():
        html_text = entry_file.read_text(encoding="utf-8", errors="replace")
        for ref in _LOCAL_REF_RE.findall(html_text):
            _record_target(ref, root)
        for ref in _FETCH_REF_RE.findall(html_text):
            _record_target(ref, root)

    # Seed JS scan with all base runtime JS files too
    if root.is_dir():
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            rel_path = p.relative_to(root)
            if _is_runtime_asset(rel_path) and p.suffix.lower() in (".js", ".mjs", ".cjs"):
                if p not in js_seen:
                    js_queue.append(p)

    while js_queue:
        cur = js_queue.pop(0)
        if cur in js_seen:
            continue
        js_seen.add(cur)
        try:
            code_txt = cur.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in _JS_IMPORT_RE.finditer(code_txt):
            spec = m.group(1) or m.group(2) or m.group(3) or ""
            if spec:
                _record_target(spec, cur.parent)
        for ref in _FETCH_REF_RE.findall(code_txt):
            # Browser fetch('./levels.json') resolves relative to document root (index.html)
            _record_target(ref, root)
        for ref in _NEW_URL_RE.findall(code_txt):
            _record_target(ref, cur.parent)

    files: list[Path] = []
    if root.is_dir():
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            rel_path = p.relative_to(root)
            if _is_runtime_asset(rel_path, explicit_refs=explicit_refs):
                files.append(p)

    return {
        "files": files,
        "explicitRefs": explicit_refs,
        "missingRefs": missing_refs,
        "uncompiledTs": uncompiled_ts,
    }


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _compute_source_revision_from_collected(root: Path, manifest: dict[str, Any]) -> str:
    h = hashlib.sha256()
    for p in manifest["files"]:
        rel_path = p.relative_to(root.resolve())
        h.update(rel_path.as_posix().encode("utf-8"))
        h.update(b"\0")
        try:
            h.update(p.read_bytes())
        except OSError:
            pass
        h.update(b"\n")
    return h.hexdigest()[:16]


def _compute_source_revision(root: Path) -> str:
    manifest = collect_web_runtime_assets(root)
    return _compute_source_revision_from_collected(root, manifest)


def inspect_web_project(project_root: str | Path, *, project_id: str = "") -> dict[str, Any]:
    root = Path(project_root).resolve()
    exists = root.exists() and root.is_dir()
    files: list[str] = []
    if exists:
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            if set(p.relative_to(root).parts[:-1]) & _SKIP_DIRS:
                continue
            files.append(p.relative_to(root).as_posix())

    entry_html = "index.html" if "index.html" in files else ""
    has_package_json = "package.json" in files
    has_portable_port = "src/ports/browserPort.js" in files or "src/ports/portablePort.d.ts" in files
    if exists and not has_portable_port and "gamecraft.web.json" in files:
        try:
            gc_cfg = json.loads((root / "gamecraft.web.json").read_text(encoding="utf-8", errors="replace"))
            if isinstance(gc_cfg, dict) and gc_cfg.get("portableContract"):
                has_portable_port = True
        except Exception:
            pass
    collected = collect_web_runtime_assets(root) if exists else {"files": [], "explicitRefs": set(), "missingRefs": [], "uncompiledTs": []}
    source_rev = _compute_source_revision_from_collected(root, collected) if exists else ""
    portable = inspect_portable_compatibility(root) if exists else {"ok": False, "portableReady": False, "blockers": []}
    profile_info = _detect_web_profile(
        root,
        files,
        collected,
        entry_html=entry_html,
        has_portable_port=has_portable_port,
    ) if exists else {
        "profile": "unknown",
        "moduleFormat": "unknown",
        "runtimeAssets": [],
        "runtimeAssetCount": 0,
        "unsupported": ["project_root_missing"],
        "expectedBuildStep": "unknown_entry",
        "requiresUserApproval": False,
        "runtimeAvailable": False,
        "uncompiledFiles": [],
        "scriptsDetected": [],
        "customScriptsDetected": [],
        "bareImports": [],
        "bundlerConfigs": [],
        "missingRefs": [],
    }

    return {
        "ok": True,
        "projectId": str(project_id or root.name),
        "engineKind": "web",
        "root": str(root),
        "exists": exists,
        "initialized": bool(entry_html),
        "entry": entry_html,
        "hasPackageJson": has_package_json,
        "hasPortablePort": has_portable_port,
        "sourceRevision": source_rev,
        "fileCount": len(files),
        "files": files[:120],
        "portableCompatibility": portable,
        **profile_info,
    }


# Neutral empty shell only: zero preset gameplay, zero fixed controls/scoring/HUD rules.
_NEUTRAL_INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <link rel="icon" href="data:," />
  <title>__TITLE__</title>
  <style>
    html, body { margin: 0; padding: 0; width: 100%; height: 100%; background: #0b1020; overflow: hidden; display: flex; align-items: center; justify-content: center; }
    canvas { display: block; max-width: 100%; max-height: 100%; }
  </style>
</head>
<body>
  <canvas id="game-canvas" width="800" height="450"></canvas>
  <script type="module" src="./src/ports/browserEntry.js"></script>
</body>
</html>
"""

_NEUTRAL_GAME_JS = """// Neutral GameCraft Web entry — AI model owns all gameplay, visuals, and controls.
export function createGame(port) {
  const canvas = port.getCanvas();
  const ctx = canvas ? canvas.getContext("2d") : null;
  let running = true;
  let rafId = 0;

  function render() {
    if (!ctx) return;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
  }

  function step() {
    if (!running) return;
    render();
    rafId = port.requestFrame(step);
  }
  rafId = port.requestFrame(step);

  return {
    getState: () => ({ initialized: true, running }),
    stop: () => {
      running = false;
      port.cancelFrame(rafId);
    },
  };
}
"""

_NEUTRAL_MAIN_JS = """// Pure portable game entry — zero direct browser DOM calls.
import { createGame } from "./game.js";

export function bootGame(port) {
  return createGame(port);
}
"""

_NEUTRAL_BROWSER_ENTRY_JS = """// Browser-specific entry adapter (isolated under src/ports/).
import { createBrowserPort } from "./browserPort.js";
import { bootGame } from "../main.js";

const port = createBrowserPort("game-canvas");
const game = bootGame(port);

window.__GAMECRAFT_WEB_STATE__ = () => (game && typeof game.getState === "function" ? game.getState() : null);
"""


def initialize_web_project(
    project_root: str | Path,
    *,
    title: str = "GameCraft Web Project",
    project_id: str = "",
    overwrite: bool = False,
) -> dict[str, Any]:
    if not isinstance(overwrite, bool):
        raise TypeError("overwrite must be an explicit boolean (True or False), not a string or truthy value.")

    root = Path(project_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    (root / "src" / "ports").mkdir(parents=True, exist_ok=True)

    files_to_write = {
        "index.html": _NEUTRAL_INDEX_HTML.replace("__TITLE__", str(title or "GameCraft Web Project")),
        "src/ports/portablePort.d.ts": PORTABLE_PORT_DTS,
        "src/ports/browserPort.js": BROWSER_PORT_JS,
        "src/ports/browserEntry.js": _NEUTRAL_BROWSER_ENTRY_JS,
        "src/game.js": _NEUTRAL_GAME_JS,
        "src/main.js": _NEUTRAL_MAIN_JS,
        "gamecraft.web.json": json.dumps(
            {
                "schemaVersion": "1.0",
                "engineKind": "web",
                "title": str(title or "GameCraft Web Project"),
                "entry": "index.html",
                "portableContract": "PortablePort-1.0",
            },
            indent=2,
            ensure_ascii=False,
        ),
    }

    written: list[str] = []
    skipped: list[str] = []
    for rel, content in files_to_write.items():
        dst = root / rel
        if dst.exists() and not overwrite:
            skipped.append(rel)
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(content, encoding="utf-8")
        written.append(rel)

    info = inspect_web_project(root, project_id=project_id)
    info["writtenFiles"] = written
    info["skippedFiles"] = skipped
    return info


# Apply Windows device-name restrictions on every platform.
_ARTIFACT_ID = re.compile(r"(?!(?:con|prn|aux|nul|com\d|lpt\d)\Z)[a-z0-9_-]{1,128}", re.ASCII | re.IGNORECASE)


class ArtifactError(ValueError):
    """A rejected build reference, with a code usable by preview/export callers."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _project_path(root: Path, *parts: str) -> Path:
    """Require the exact project-relative location, including for not-yet-created paths."""
    candidate = root.joinpath(*parts)
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError("Cannot resolve Web project path.") from exc
    if resolved != candidate or not resolved.is_relative_to(root):
        raise ValueError("Web project path is redirected or outside the project.")
    return resolved


def _read_build_manifest(snap_dir: Path) -> dict[str, Any]:
    try:
        manifest_path = _project_path(snap_dir, ".build_manifest.json")
        if not manifest_path.is_file():
            raise ValueError("Build manifest is missing.")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise ArtifactError("STALE_REVISION", "Build manifest is missing or invalid.") from exc
    if not isinstance(manifest, dict) or manifest.get("artifactId") != snap_dir.name:
        raise ArtifactError("STALE_REVISION", "Build manifest does not match the artifact ID.")
    return manifest


def resolve_artifact_dir(project_root: str | Path, artifact_id: str, *, project_id: str = "") -> Path:
    """Resolve an existing, project-owned snapshot. Verify file integrity separately before use."""
    if not isinstance(artifact_id, str) or not _ARTIFACT_ID.fullmatch(artifact_id):
        raise ArtifactError("INVALID_ARGUMENT", "Invalid Web artifactId.")
    try:
        root = Path(project_root).resolve()
        builds = _project_path(root, ".gamecraft", "builds")
        snap_dir = _project_path(builds, artifact_id)
        exists = snap_dir.is_dir()
    except (OSError, RuntimeError, ValueError) as exc:
        raise ArtifactError("SCOPE_CHANGED", "Build path is outside the expected location.") from exc
    if not exists:
        raise ArtifactError("TARGET_UNAVAILABLE", f"Build artifact {artifact_id} not found.")
    manifest = _read_build_manifest(snap_dir)
    if manifest.get("projectId") != (project_id or root.name):
        raise ArtifactError("SCOPE_CHANGED", "Build artifact does not belong to this project.")
    return snap_dir


def build_web_project(
    project_root: str | Path,
    *,
    project_id: str = "",
    build_request_id: str = "",
    expected_source_revision: str = "",
    cancel_event: Any = None,
) -> dict[str, Any]:
    """Validate local web project and emit an immutable runtime-only snapshot under `.gamecraft/builds/<artifact_id>`."""
    root = Path(project_root).resolve()
    pid = str(project_id or root.name)
    breq_id = str(build_request_id or f"breq_{uuid.uuid4().hex[:10]}")
    entry_file = root / "index.html"
    if not entry_file.is_file():
        return {
            "ok": False,
            "code": "BUILD_FAILED",
            "stage": "web.build",
            "error": "Entry file index.html is missing.",
            "buildPassed": False,
            "buildRequestId": breq_id,
            "projectId": pid,
        }

    collected = collect_web_runtime_assets(root)
    uncompiled_ts = collected["uncompiledTs"]
    missing_refs = collected["missingRefs"]

    if uncompiled_ts:
        return {
            "ok": False,
            "code": "BUILD_FAILED",
            "stage": "web.build",
            "error": f"Uncompiled TypeScript entry referenced ({', '.join(uncompiled_ts)}); compile to JavaScript before building.",
            "uncompiledEntries": uncompiled_ts,
            "buildPassed": False,
            "buildRequestId": breq_id,
            "projectId": pid,
        }

    if missing_refs:
        return {
            "ok": False,
            "code": "BUILD_FAILED",
            "stage": "web.build",
            "error": f"Broken local runtime references: {', '.join(missing_refs)}",
            "missingRefs": missing_refs,
            "buildPassed": False,
            "buildRequestId": breq_id,
            "projectId": pid,
        }

    source_rev = _compute_source_revision_from_collected(root, collected)
    if expected_source_revision and source_rev != expected_source_revision:
        return {
            "ok": False,
            "code": "STALE_REVISION",
            "stage": "web.build",
            "error": f"Source revision changed before build (expected {expected_source_revision}, actual {source_rev}).",
            "expectedSourceRevision": expected_source_revision,
            "sourceRevision": source_rev,
            "buildPassed": False,
            "buildRequestId": breq_id,
            "projectId": pid,
        }

    artifact_id = f"web_{int(time.time())}_{uuid.uuid4().hex[:8]}"
    try:
        builds = _project_path(root, ".gamecraft", "builds")
        snapshot_dir = _project_path(builds, artifact_id)
        staging_dir = _project_path(builds, f".staging_{artifact_id}")
        staging_dir.mkdir(parents=True, exist_ok=False)
    except (ValueError, OSError):
        return {
            "ok": False, "code": "BUILD_FAILED", "stage": "web.build",
            "error": "Cannot create a private build directory inside this project.",
            "buildPassed": False, "buildRequestId": breq_id, "projectId": pid,
        }

    digest_hash = hashlib.sha256()
    copied_files: list[str] = []
    file_hashes: dict[str, str] = {}
    try:
        for p in collected["files"]:
            if cancel_event is not None and callable(getattr(cancel_event, "is_set", None)) and cancel_event.is_set():
                shutil.rmtree(staging_dir, ignore_errors=True)
                return {
                    "ok": False,
                    "code": "CANCELLED",
                    "stage": "web.build",
                    "error": "Build cancelled before publish; staging discarded.",
                    "buildPassed": False,
                    "buildRequestId": breq_id,
                    "projectId": pid,
                }
            rel_path = p.relative_to(root)
            rel = rel_path.as_posix()
            raw = p.read_bytes()
            dst = staging_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(raw)
            copied_files.append(rel)
            fh = _sha256_bytes(raw)
            file_hashes[rel] = fh
            digest_hash.update(rel.encode("utf-8"))
            digest_hash.update(b"\0")
            digest_hash.update(raw)

        # Ensure source did not mutate mid-build (T40: never publish partial/staging artifacts).
        post_rev = _compute_source_revision(root)
        if post_rev != source_rev:
            shutil.rmtree(staging_dir, ignore_errors=True)
            return {
                "ok": False,
                "code": "STALE_REVISION",
                "stage": "web.build",
                "error": f"Source revision changed during build ({source_rev} -> {post_rev}); staging discarded.",
                "sourceRevision": post_rev,
                "buildPassed": False,
                "buildRequestId": breq_id,
                "projectId": pid,
            }

        artifact_digest = digest_hash.hexdigest()[:24]
        manifest = {
            "artifactId": artifact_id,
            "artifactDigest": artifact_digest,
            "buildRequestId": breq_id,
            "projectId": pid,
            "sourceRevision": source_rev,
            "entry": "index.html",
            "fileCount": len(copied_files),
            "files": copied_files,
            "fileHashes": file_hashes,
            "builtAt": time.time(),
        }
        (staging_dir / ".build_manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(staging_dir, snapshot_dir)
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    return {
        "ok": True,
        "projectId": pid,
        "buildRequestId": breq_id,
        "sourceRevision": source_rev,
        "artifactId": artifact_id,
        "artifactDigest": artifact_digest,
        "snapshotDir": str(snapshot_dir),
        "entry": "index.html",
        "fileCount": len(copied_files),
        "buildPassed": True,
    }


def verify_artifact_integrity(snap_dir: Path) -> tuple[bool, dict[str, Any], str]:
    """Re-verify every file in a build snapshot against `.build_manifest.json`."""
    try:
        if ".." in snap_dir.parts or not _ARTIFACT_ID.fullmatch(snap_dir.name):
            return False, {}, "Invalid build snapshot path."
        snap_dir = snap_dir.absolute()
        manifest = _read_build_manifest(snap_dir)
        return _verify_snapshot_files(snap_dir, manifest)
    except (OSError, ValueError, RuntimeError) as exc:
        return False, {}, f"Cannot verify build snapshot: {exc}"


def _verify_snapshot_files(snap_dir: Path, manifest: dict[str, Any]) -> tuple[bool, dict[str, Any], str]:
    expected_hashes = manifest.get("fileHashes")
    if not isinstance(expected_hashes, dict) or not expected_hashes:
        return False, manifest, "Build manifest lacks per-file integrity hashes."

    # Check directories before descending, including Windows junctions. Never trust a
    # separate manifest "files" list to select unverified paths for the ZIP.
    actual_files: set[str] = set()
    pending = [snap_dir]
    while pending:
        for child in pending.pop().iterdir():
            if child.is_symlink() or child.resolve() != child:
                return False, manifest, "Build snapshot contains a redirected path."
            if child.is_dir():
                pending.append(child)
            elif child.is_file() and child != snap_dir / ".build_manifest.json":
                actual_files.add(child.relative_to(snap_dir).as_posix())
    expected_files = set(expected_hashes.keys())
    listed = manifest.get("files")
    if (
        actual_files != expected_files
        or not isinstance(listed, list)
        or not all(isinstance(name, str) for name in listed)
        or len(listed) != len(expected_files)
        or set(listed) != expected_files
    ):
        return False, manifest, "Build snapshot file set differs from manifest."

    digest_hash = hashlib.sha256()
    for rel in sorted(expected_files):
        fp = snap_dir / rel
        if not fp.is_file():
            return False, manifest, f"Missing snapshot file: {rel}"
        raw = fp.read_bytes()
        if _sha256_bytes(raw) != expected_hashes[rel]:
            return False, manifest, f"Snapshot file integrity mismatch: {rel}"
        digest_hash.update(rel.encode("utf-8"))
        digest_hash.update(b"\0")
        digest_hash.update(raw)

    if digest_hash.hexdigest()[:24] != str(manifest.get("artifactDigest") or ""):
        return False, manifest, "Aggregate artifact digest mismatch."
    return True, manifest, ""


def verify_export_zip_integrity(
    zip_path: Path,
    *,
    expected_manifest: dict[str, Any] | None = None,
    expected_sha256: str = "",
) -> tuple[bool, str, str]:
    """Verify an exported ZIP is readable, passes CRC check, matches manifest/hashes, and return its sha256."""
    try:
        if not zip_path or zip_path.is_symlink() or not zip_path.is_file():
            return False, "", "Export ZIP file is missing or invalid."
        with zip_path.open("rb") as stream:
            actual_sha = hashlib.file_digest(stream, "sha256").hexdigest()
        if expected_sha256 and actual_sha != expected_sha256:
            return False, actual_sha, "Export ZIP digest changed after creation."
        if not zipfile.is_zipfile(zip_path):
            return False, actual_sha, "Export file is not a valid ZIP archive."
        with zipfile.ZipFile(zip_path, "r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                return False, actual_sha, f"Corrupted ZIP entry: {bad_member}"
            actual_names = sorted(n for n in zf.namelist() if not n.endswith("/"))
            if not actual_names:
                return False, actual_sha, "Export ZIP archive is empty."
            if isinstance(expected_manifest, dict):
                expected_hashes = expected_manifest.get("fileHashes")
                expected_files = sorted(expected_manifest.get("files") or [])
                if expected_files and actual_names != expected_files:
                    return False, actual_sha, "Export ZIP file list differs from build manifest."
                if isinstance(expected_hashes, dict) and expected_hashes:
                    for rel in actual_names:
                        exp_h = expected_hashes.get(rel)
                        if not exp_h:
                            return False, actual_sha, f"Unexpected ZIP entry: {rel}"
                        if _sha256_bytes(zf.read(rel)) != exp_h:
                            return False, actual_sha, f"Export ZIP content hash mismatch: {rel}"
        return True, actual_sha, ""
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError) as exc:
        return False, "", f"Export ZIP verification failed: {exc}"


_HARDLINK_UNSUPPORTED_ERRNOS = {
    code
    for code in (
        getattr(errno, "EPERM", None),
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EXDEV", None),
        getattr(errno, "EMLINK", None),
        getattr(errno, "EINVAL", None),
    )
    if code is not None
}
_HARDLINK_UNSUPPORTED_WINERRORS = {1, 5, 50, 1142}


def _is_hardlink_unsupported_error(exc: OSError) -> bool:
    return (exc.errno in _HARDLINK_UNSUPPORTED_ERRNOS) or (
        getattr(exc, "winerror", None) in _HARDLINK_UNSUPPORTED_WINERRORS
    )


def _publish_verified_default_export(
    tmp_zip: Path,
    exports_dir: Path,
    pid: str,
    artifact_id: str,
) -> tuple[Path | None, str]:
    """Publish a verified temporary ZIP into exports_dir without ever overwriting an existing file.

    1) Prefer atomic sibling hardlink (os.link) with unique filename retry on FileExistsError.
    2) If the underlying volume does not support hardlinks (e.g. FAT32/exFAT/SMB/restricted Windows),
       atomically claim an exclusive new subdirectory via os.mkdir and move the verified archive there.
    3) Never fall back to os.replace onto a pre-existing destination path.
    """
    zip_path = exports_dir / f"{pid}-{artifact_id}.zip"
    try:
        for attempt in range(8):
            try:
                os.link(tmp_zip, zip_path)
                return zip_path, ""
            except FileExistsError:
                if attempt == 7:
                    raise
                zip_path = exports_dir / f"{pid}-{uuid.uuid4().hex[:10]}-{artifact_id}.zip"
    except OSError as exc:
        if not _is_hardlink_unsupported_error(exc):
            return None, str(exc)

    # Hardlinks unsupported on this volume: publish into a brand-new exclusive directory (atomic os.mkdir).
    try:
        for attempt in range(8):
            unique_dir = exports_dir / f"{pid}-{uuid.uuid4().hex[:10]}-{artifact_id}"
            try:
                os.mkdir(unique_dir)
            except FileExistsError:
                if attempt == 7:
                    raise
                continue
            target_path = unique_dir / f"{pid}-{artifact_id}.zip"
            try:
                if target_path.exists() or target_path.is_symlink():
                    raise FileExistsError(f"Unexpected existing file in export directory: {target_path}")
                os.replace(tmp_zip, target_path)
                return target_path, ""
            except OSError:
                try:
                    unique_dir.rmdir()
                except OSError:
                    pass
                raise
    except OSError as exc:
        return None, str(exc)
    return None, "Exhausted unique export target attempts"


def export_web_project(
    project_root: str | Path,
    *,
    artifact_id: str = "",
    project_id: str = "",
    output_zip: str | Path | None = None,
) -> dict[str, Any]:
    """Export a clean static runtime ZIP from a verified immutable snapshot (or fresh build)."""
    root = Path(project_root).resolve()
    pid = str(project_id or root.name)

    def rejected(code: str, message: str) -> dict[str, Any]:
        return {
            "ok": False, "code": code, "stage": "web.export", "error": message,
            "projectId": pid, "artifactId": artifact_id,
        }

    if not pid or re.search(r"[/\\:\x00]", pid) or pid in {".", ".."}:
        return rejected("INVALID_ARGUMENT", "Invalid project ID for Web export.")
    if artifact_id in ("", None):
        built = build_web_project(root, project_id=pid)
        if not built.get("ok"):
            return built
        artifact_id = str(built["artifactId"])
    try:
        snap_dir = resolve_artifact_dir(root, artifact_id, project_id=pid)
    except ArtifactError as exc:
        return rejected(exc.code, str(exc))
    intact, manifest, err_msg = verify_artifact_integrity(snap_dir)
    if not intact:
        return rejected("STALE_REVISION", f"Build snapshot {artifact_id} failed integrity check: {err_msg}")
    if manifest.get("projectId") != pid:
        return rejected("SCOPE_CHANGED", "Build artifact does not belong to this project.")

    try:
        if output_zip:
            zip_path = Path(output_zip).resolve()
        else:
            exports_dir = _project_path(root, "exports")
            zip_path = exports_dir / f"{pid}-{artifact_id}.zip"
        zip_path.parent.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError, RuntimeError):
        return rejected("EXPORT_PUBLISH_FAILED", "Cannot create the Web export directory.")

    # Publish verified default exports without replacing an existing user file.
    tmp_zip = zip_path.parent / f".{zip_path.name}.{uuid.uuid4().hex[:8]}.tmp"
    exported_files: list[str] = []
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel in sorted(manifest["fileHashes"]):
                p = snap_dir / rel
                if not p.is_file():
                    continue
                zf.write(p, arcname=rel)
                exported_files.append(rel)
        zip_ok, zip_sha, zip_err = verify_export_zip_integrity(tmp_zip, expected_manifest=manifest)
        if not zip_ok:
            return {
                "ok": False,
                "code": "EXPORT_CORRUPTED",
                "stage": "web.export",
                "error": f"Export archive failed integrity check before publish: {zip_err}",
                "projectId": pid,
                "artifactId": artifact_id,
            }
        if output_zip:
            os.replace(tmp_zip, zip_path)
        else:
            published_path, pub_err = _publish_verified_default_export(tmp_zip, exports_dir, pid, artifact_id)
            if published_path is None:
                return {
                    "ok": False,
                    "stage": "web.export",
                    "code": "EXPORT_PUBLISH_FAILED",
                    "projectId": pid,
                    "artifactId": artifact_id,
                    "error": pub_err or "Failed to publish export archive without overwriting existing files.",
                }
            zip_path = published_path
    finally:
        if tmp_zip.exists():
            try:
                tmp_zip.unlink()
            except OSError:
                pass

    return {
        "ok": True,
        "projectId": pid,
        "artifactId": artifact_id,
        "artifactDigest": str(manifest.get("artifactDigest") or ""),
        "sourceRevision": str(manifest.get("sourceRevision") or ""),
        "exportZipPath": str(zip_path),
        "exportDirPath": str(zip_path.parent),
        "zipSha256": zip_sha,
        "snapshotDir": str(snap_dir),
        "fileCount": len(exported_files),
        "files": exported_files,
        "sizeBytes": zip_path.stat().st_size,
    }
