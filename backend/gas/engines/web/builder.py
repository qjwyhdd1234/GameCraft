"""Batch 4.0 W1/W2/W3/W6: Web project inspect, initialize, immutable snapshot build, and static export."""

from __future__ import annotations

import hashlib
import json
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
_LOCAL_REF_RE = re.compile(r"""(?:src|href)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_EXTERNAL_URL_RE = re.compile(r"^(?:https?:|data:|mailto:|javascript:|#)", re.IGNORECASE)


def _compute_source_revision(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel_parts = set(p.relative_to(root).parts[:-1])
        if rel_parts & _SKIP_DIRS:
            continue
        rel = p.relative_to(root).as_posix()
        h.update(rel.encode("utf-8"))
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


_DEFAULT_INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <link rel="icon" href="data:," />
  <title>__TITLE__</title>
  <style>
    html, body { margin: 0; padding: 0; background: #0f172a; color: #f8fafc; font-family: system-ui, sans-serif; height: 100%; display: flex; flex-direction: column; align-items: center; justify-content: center; }
    canvas { border: 2px solid #38bdf8; border-radius: 8px; background: #1e293b; display: block; }
    #hud { margin-bottom: 10px; font-size: 15px; letter-spacing: 0.5px; }
  </style>
</head>
<body>
  <div id="hud">Score: <span id="score">0</span> | Press ArrowRight / Space or Click Canvas</div>
  <canvas id="game-canvas" width="640" height="400"></canvas>
  <script type="module" src="./src/ports/browserEntry.js"></script>
</body>
</html>
"""

_DEFAULT_GAME_JS = """// Pure portable 2D game loop — zero direct DOM/window calls.
export function createGame(port, onHudUpdate) {
  const canvas = port.getCanvas();
  const ctx = canvas.getContext("2d");
  const state = {
    x: 80,
    y: 200,
    vx: 0,
    score: 0,
    ticks: 0,
    inputCount: 0,
    running: true,
  };

  const unsub = port.onInput((ev) => {
    if (ev.type === "keydown") {
      state.inputCount += 1;
      if (ev.key === "ArrowRight" || ev.key === "d" || ev.key === " ") {
        state.x = Math.min(canvas.width - 32, state.x + 28);
        state.score += 10;
      } else if (ev.key === "ArrowLeft" || ev.key === "a") {
        state.x = Math.max(32, state.x - 28);
      }
      if (onHudUpdate) onHudUpdate(state);
    } else if (ev.type === "pointerdown") {
      state.inputCount += 1;
      if (typeof ev.x === "number") state.x = ev.x;
      if (typeof ev.y === "number") state.y = ev.y;
      state.score += 5;
      if (onHudUpdate) onHudUpdate(state);
    }
  });

  function render() {
    if (!ctx) return;
    ctx.fillStyle = "#1e293b";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = "#38bdf8";
    ctx.beginPath();
    ctx.arc(state.x, state.y, 22, 0, Math.PI * 2);
    ctx.fill();
  }

  let rafId = 0;
  function step(dtMs) {
    if (!state.running) return;
    state.ticks += 1;
    render();
    rafId = port.requestFrame(step);
  }
  rafId = port.requestFrame(step);

  return {
    getState: () => ({ ...state }),
    stop: () => {
      state.running = false;
      port.cancelFrame(rafId);
      unsub();
    },
  };
}
"""

_DEFAULT_MAIN_JS = """// Pure portable game entry — zero direct browser DOM calls.
import { createGame } from "./game.js";

export function bootGame(port, onHudUpdate) {
  return createGame(port, onHudUpdate);
}
"""

_DEFAULT_BROWSER_ENTRY_JS = """// Browser-specific entry adapter (isolated under src/ports/).
import { createBrowserPort } from "./browserPort.js";
import { bootGame } from "../main.js";

const port = createBrowserPort("game-canvas");
const scoreEl = document.getElementById("score");
const game = bootGame(port, (st) => {
  if (scoreEl) scoreEl.textContent = String(st.score);
});

window.__GAMECRAFT_WEB_STATE__ = () => game.getState();
"""


def initialize_web_project(
    project_root: str | Path,
    *,
    title: str = "GameCraft Web Game",
    project_id: str = "",
    overwrite: bool = False,
) -> dict[str, Any]:
    root = Path(project_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    (root / "src" / "ports").mkdir(parents=True, exist_ok=True)

    files_to_write = {
        "index.html": _DEFAULT_INDEX_HTML.replace("__TITLE__", str(title or "GameCraft Web Game")),
        "src/ports/portablePort.d.ts": PORTABLE_PORT_DTS,
        "src/ports/browserPort.js": BROWSER_PORT_JS,
        "src/ports/browserEntry.js": _DEFAULT_BROWSER_ENTRY_JS,
        "src/game.js": _DEFAULT_GAME_JS,
        "src/main.js": _DEFAULT_MAIN_JS,
        "gamecraft.web.json": json.dumps(
            {
                "schemaVersion": "1.0",
                "engineKind": "web",
                "title": str(title or "GameCraft Web Game"),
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
    """Validate local web project and emit an immutable build snapshot under `.gamecraft/builds/<artifact_id>`."""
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

    html_text = entry_file.read_text(encoding="utf-8", errors="replace")
    missing_refs: list[str] = []
    for ref in _LOCAL_REF_RE.findall(html_text):
        ref_clean = ref.split("?", 1)[0].split("#", 1)[0].strip()
        if not ref_clean or _EXTERNAL_URL_RE.match(ref_clean):
            continue
        target = (root / ref_clean.lstrip("/")).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            missing_refs.append(ref_clean)
            continue
        if not target.exists():
            missing_refs.append(ref_clean)

    if missing_refs:
        return {
            "ok": False,
            "code": "BUILD_FAILED",
            "stage": "web.build",
            "error": f"Broken local references in index.html: {', '.join(missing_refs)}",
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
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if set(p.relative_to(root).parts[:-1]) & _SKIP_DIRS:
            continue
        rel = p.relative_to(root).as_posix()
        dst = snapshot_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
        copied_files.append(rel)
        digest_hash.update(rel.encode("utf-8"))
        digest_hash.update(p.read_bytes())

    artifact_digest = digest_hash.hexdigest()[:24]
    manifest = {
        "artifactId": artifact_id,
        "artifactDigest": artifact_digest,
        "projectId": pid,
        "sourceRevision": source_rev,
        "entry": "index.html",
        "fileCount": len(copied_files),
        "files": copied_files,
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


def export_web_project(
    project_root: str | Path,
    *,
    artifact_id: str = "",
    project_id: str = "",
    output_zip: str | Path | None = None,
) -> dict[str, Any]:
    """Export a clean static directory and ZIP from a built immutable snapshot (or fresh build)."""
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
        manifest_path = snap_dir / ".build_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    else:
        built = build_web_project(root, project_id=pid)
        if not built.get("ok"):
            return built
        artifact_id = str(built["artifactId"])
        snap_dir = Path(built["snapshotDir"])
        manifest = built

    exports_dir = root / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    zip_path = Path(output_zip).resolve() if output_zip else (exports_dir / f"{pid}-{artifact_id}.zip")
    zip_path.parent.mkdir(parents=True, exist_ok=True)

    exported_files: list[str] = []
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(snap_dir.rglob("*")):
            if not p.is_file() or p.name == ".build_manifest.json":
                continue
            rel = p.relative_to(snap_dir).as_posix()
            zf.write(p, arcname=rel)
            exported_files.append(rel)

    return {
        "ok": True,
        "projectId": pid,
        "artifactId": artifact_id,
        "artifactDigest": str(manifest.get("artifactDigest") or ""),
        "sourceRevision": str(manifest.get("sourceRevision") or ""),
        "exportZipPath": str(zip_path),
        "exportDirPath": str(snap_dir),
        "fileCount": len(exported_files),
        "files": exported_files,
        "sizeBytes": zip_path.stat().st_size,
    }
