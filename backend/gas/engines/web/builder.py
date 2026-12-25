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


def _compute_source_revision(root: Path) -> str:
    manifest = collect_web_runtime_assets(root)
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
    source_rev = _compute_source_revision(root) if exists else ""
    portable = inspect_portable_compatibility(root) if exists else {"ok": False, "portableReady": False, "blockers": []}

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


def build_web_project(project_root: str | Path, *, project_id: str = "") -> dict[str, Any]:
    """Validate local web project and emit an immutable runtime-only snapshot under `.gamecraft/builds/<artifact_id>`."""
    root = Path(project_root).resolve()
    pid = str(project_id or root.name)
    entry_file = root / "index.html"
    if not entry_file.is_file():
        return {
            "ok": False,
            "code": "BUILD_FAILED",
            "stage": "web.build",
            "error": "Entry file index.html is missing.",
            "buildPassed": False,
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
            "projectId": pid,
        }

    source_rev = _compute_source_revision(root)
    artifact_id = f"web_{int(time.time())}_{uuid.uuid4().hex[:8]}"
    snapshot_dir = root / ".gamecraft" / "builds" / artifact_id
    snapshot_dir.mkdir(parents=True, exist_ok=True)

    digest_hash = hashlib.sha256()
    copied_files: list[str] = []
    file_hashes: dict[str, str] = {}
    for p in collected["files"]:
        rel_path = p.relative_to(root)
        rel = rel_path.as_posix()
        raw = p.read_bytes()
        dst = snapshot_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw)
        copied_files.append(rel)
        fh = _sha256_bytes(raw)
        file_hashes[rel] = fh
        digest_hash.update(rel.encode("utf-8"))
        digest_hash.update(b"\0")
        digest_hash.update(raw)

    artifact_digest = digest_hash.hexdigest()[:24]
    manifest = {
        "artifactId": artifact_id,
        "artifactDigest": artifact_digest,
        "projectId": pid,
        "sourceRevision": source_rev,
        "entry": "index.html",
        "fileCount": len(copied_files),
        "files": copied_files,
        "fileHashes": file_hashes,
        "builtAt": time.time(),
    }
    (snapshot_dir / ".build_manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    return {
        "ok": True,
        "projectId": pid,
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
    manifest_path = snap_dir / ".build_manifest.json"
    if not manifest_path.is_file():
        return False, {}, "Build manifest is missing."
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, {}, f"Corrupted build manifest: {exc}"
    expected_hashes = manifest.get("fileHashes")
    if not isinstance(expected_hashes, dict) or not expected_hashes:
        return False, manifest, "Build manifest lacks per-file integrity hashes."

    actual_files = {
        p.relative_to(snap_dir).as_posix()
        for p in snap_dir.rglob("*")
        if p.is_file() and p.name != ".build_manifest.json"
    }
    expected_files = set(expected_hashes.keys())
    if actual_files != expected_files:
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
    builds_root = root / ".gamecraft" / "builds"

    if artifact_id:
        snap_dir = builds_root / artifact_id
        if not snap_dir.is_dir():
            return {
                "ok": False,
                "code": "TARGET_UNAVAILABLE",
                "stage": "web.export",
                "error": f"Build artifact {artifact_id} not found.",
                "projectId": pid,
            }
        intact, manifest, err_msg = verify_artifact_integrity(snap_dir)
        if not intact:
            return {
                "ok": False,
                "code": "STALE_REVISION",
                "stage": "web.export",
                "error": f"Build snapshot {artifact_id} failed integrity check: {err_msg}",
                "projectId": pid,
                "artifactId": artifact_id,
            }
    else:
        built = build_web_project(root, project_id=pid)
        if not built.get("ok"):
            return built
        artifact_id = str(built["artifactId"])
        snap_dir = Path(built["snapshotDir"])
        intact, manifest, err_msg = verify_artifact_integrity(snap_dir)
        if not intact:
            return {
                "ok": False,
                "code": "STALE_REVISION",
                "stage": "web.export",
                "error": f"Fresh build snapshot failed integrity check: {err_msg}",
                "projectId": pid,
                "artifactId": artifact_id,
            }

    exports_dir = root / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    zip_path = Path(output_zip).resolve() if output_zip else (exports_dir / f"{pid}-{artifact_id}.zip")
    zip_path.parent.mkdir(parents=True, exist_ok=True)

    # Publish verified default exports without replacing an existing user file.
    tmp_zip = zip_path.parent / f".{zip_path.name}.{uuid.uuid4().hex[:8]}.tmp"
    exported_files: list[str] = []
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel in sorted(manifest.get("files") or []):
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
