"""Phase 2 Track D-03: Phaser lifecycle leak & Three.js/GLB resource diagnostics (offline, zero-dependency)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..glb_preflight import inspect_glb_preflight

_SKIP_DIRS = {".git", "node_modules", ".gamecraft", "dist", "exports", "__pycache__"}
_CODE_EXTS = {".js", ".mjs", ".cjs", ".ts", ".tsx"}
_MAX_READ_BYTES = 256 * 1024

_EXTERNAL_URL_RE = re.compile(r"^(?:https?:|data:|blob:|//)", re.IGNORECASE)

# Phaser patterns
_PHASER_IMPORT_RE = re.compile(
    r"""(?:from\s+["']phaser(?:\/[^"']*)?["']|require\(\s*["']phaser(?:\/[^"']*)?["']\)|new\s+Phaser\.Game\b)""",
    re.IGNORECASE,
)
_PHASER_ON_RE = re.compile(
    r"""(?:this\.input(?:\.keyboard)?|this\.events|this\.game\.events|this\.scale|scene\.events)\.on\s*\(\s*["']([^"']+)["']"""
)
_PHASER_OFF_RE = re.compile(
    r"""(?:this\.input(?:\.keyboard)?|this\.events|this\.game\.events|this\.scale|scene\.events)\.(?:off|removeListener|removeAllListeners)\s*\("""
)
_PHASER_WINDOW_ON_RE = re.compile(r"""(?:window|document)\.addEventListener\s*\(\s*["']([^"']+)["']""")
_PHASER_WINDOW_OFF_RE = re.compile(r"""(?:window|document)\.removeEventListener\s*\(""")
_PHASER_SHUTDOWN_HOOK_RE = re.compile(r"""(?:["']shutdown["']|["']destroy["']|\bshutdown\s*\(\s*\)|\bdestroy\s*\(\s*\))""")
_PHASER_TIMER_RE = re.compile(r"""this\.time\.addEvent\s*\(""")
_PHASER_SCENE_TRANSITION_RE = re.compile(
    r"""this\.scene\.(start|switch|launch|restart)\s*\(\s*["']([^"']+)["']"""
)
_PHASER_PIXEL_ART_RE = re.compile(r"""\b(?:pixelArt|roundPixels)\s*:\s*true\b""")
_PHASER_ANTIALIAS_FALSE_RE = re.compile(r"""\bantialias\s*:\s*false\b""")
_PHASER_TOUCH_RE = re.compile(r"""\b(?:pointerdown|pointerup|pointermove|addPointer|touch)\b""", re.IGNORECASE)

# Three.js patterns
_THREE_IMPORT_RE = re.compile(
    r"""(?:from\s+["']three(?:\/[^"']*)?["']|require\(\s*["']three(?:\/[^"']*)?["']\)|\bTHREE\.(?:Scene|WebGLRenderer|PerspectiveCamera|OrthographicCamera)\b)""",
    re.IGNORECASE,
)
_THREE_GLTF_LOAD_RE = re.compile(r"""\.load(?:Async)?\s*\(\s*["']([^"']+\.(?:glb|gltf))["']""", re.IGNORECASE)
_THREE_TEX_LOAD_RE = re.compile(
    r"""(?:TextureLoader|RGBELoader|EXRLoader|CubeTextureLoader)[\s\S]{0,120}?\.load(?:Async)?\s*\(\s*["']([^"']+)["']""",
    re.IGNORECASE,
)
_THREE_DECODER_PATH_RE = re.compile(r"""setDecoderPath\s*\(\s*["']([^"']+)["']""")
_THREE_DISPOSE_RE = {
    "renderer": re.compile(r"""\b(?:renderer|webglRenderer)\.dispose\s*\("""),
    "geometry": re.compile(r"""\.geometry\.dispose\s*\(|\bgeom(?:etry)?\.dispose\s*\("""),
    "material": re.compile(r"""\.material\.dispose\s*\(|\bmat(?:erial)?\.dispose\s*\("""),
    "texture": re.compile(r"""\.texture\.dispose\s*\(|\btex(?:ture)?\.dispose\s*\("""),
    "cancelRaf": re.compile(r"""\bcancelAnimationFrame\s*\("""),
    "removeEventListener": re.compile(r"""\bremoveEventListener\s*\("""),
}
_THREE_RAF_RE = re.compile(r"""\brequestAnimationFrame\s*\(""")
_THREE_CTX_LOST_RE = re.compile(r"""webglcontextlost""", re.IGNORECASE)
_THREE_CTX_RESTORED_RE = re.compile(r"""webglcontextrestored""", re.IGNORECASE)
_THREE_WEBGL2_FALLBACK_RE = re.compile(
    r"""(?:webgl2|WebGL2RenderingContext|isWebGL2|WEBGL\.isWebGL2Available|fallback|CanvasRenderer|software)""",
    re.IGNORECASE,
)
_THREE_RAYCASTER_RE = re.compile(r"""\bRaycaster\b""")
_THREE_CAMERA_RE = re.compile(r"""\b(?:PerspectiveCamera|OrthographicCamera)\b""")
_THREE_DRACO_RE = re.compile(r"""\bDRACOLoader\b""")
_THREE_KTX2_RE = re.compile(r"""\bKTX2Loader\b""")


def _iter_project_files(root: Path, exts: set[str]) -> list[Path]:
    if not root.is_dir():
        return []
    out: list[Path] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if set(rel.parts[:-1]) & _SKIP_DIRS:
            continue
        if p.suffix.lower() in exts:
            out.append(p)
    return out


def _read_bounded(p: Path) -> str:
    try:
        with p.open("rb") as fh:
            return fh.read(_MAX_READ_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _resolve_local_asset(root: Path, ref_raw: str, base_dir: Path) -> tuple[bool, bool, str]:
    """Return (is_external, exists_locally, normalized_ref)."""
    clean = str(ref_raw or "").split("?", 1)[0].split("#", 1)[0].strip()
    if not clean:
        return False, False, ""
    if _EXTERNAL_URL_RE.match(clean):
        return True, False, clean
    base = root if clean.startswith("/") else base_dir
    cand = (base / clean.lstrip("/")).resolve()
    try:
        cand.relative_to(root.resolve())
    except ValueError:
        return False, False, clean
    return False, cand.exists(), clean


def inspect_phaser_lifecycle_leaks(source_text: str, *, file_label: str = "") -> dict[str, Any]:
    """Detect potential Phaser scene restart listener leaks in a single JS/TS source file."""
    on_events = _PHASER_ON_RE.findall(source_text)
    window_events = _PHASER_WINDOW_ON_RE.findall(source_text)
    has_off = bool(_PHASER_OFF_RE.search(source_text))
    has_window_off = bool(_PHASER_WINDOW_OFF_RE.search(source_text))
    has_shutdown = bool(_PHASER_SHUTDOWN_HOOK_RE.search(source_text))
    has_timer = bool(_PHASER_TIMER_RE.search(source_text))
    scene_transitions = [
        {"op": op, "target": tgt} for op, tgt in _PHASER_SCENE_TRANSITION_RE.findall(source_text)
    ]

    findings: list[dict[str, Any]] = []
    if on_events and not (has_off and has_shutdown):
        findings.append(
            {
                "kind": "phaser_listener_leak_risk",
                "file": file_label,
                "events": sorted(set(on_events)),
                "hasOff": has_off,
                "hasShutdownCleanup": has_shutdown,
                "message": (
                    "Registered Phaser event listener(s) without matching off()/removeListener() "
                    "in a shutdown/destroy handler; scene restarts may duplicate callbacks."
                ),
            }
        )
    if window_events and not has_window_off:
        findings.append(
            {
                "kind": "window_listener_leak_risk",
                "file": file_label,
                "events": sorted(set(window_events)),
                "hasRemoveEventListener": has_window_off,
                "message": (
                    "Registered window/document event listener(s) without removeEventListener(); "
                    "restarting or pausing scenes may stack listeners."
                ),
            }
        )
    if has_timer and not has_shutdown:
        findings.append(
            {
                "kind": "timer_cleanup_missing",
                "file": file_label,
                "message": "this.time.addEvent() detected without an explicit shutdown/destroy hook.",
            }
        )

    return {
        "file": file_label,
        "phaserListenerCount": len(on_events),
        "windowListenerCount": len(window_events),
        "hasOff": has_off,
        "hasWindowOff": has_window_off,
        "hasShutdownHook": has_shutdown,
        "hasPixelArt": bool(_PHASER_PIXEL_ART_RE.search(source_text)),
        "hasAntialiasFalse": bool(_PHASER_ANTIALIAS_FALSE_RE.search(source_text)),
        "hasTouchOrPointer": bool(_PHASER_TOUCH_RE.search(source_text)),
        "sceneTransitions": scene_transitions,
        "findings": findings,
    }


def diagnose_phaser_project(project_root: str | Path) -> dict[str, Any]:
    """Offline diagnostic for Phaser projects (T52): scene restart listener leaks, pixel scaling, touch."""
    root = Path(project_root).resolve()
    code_files = _iter_project_files(root, _CODE_EXTS)
    uses_phaser = False
    file_reports: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    scene_transitions: list[dict[str, Any]] = []
    has_pixel_art = False
    has_touch = False

    for fp in code_files:
        text = _read_bounded(fp)
        if not text:
            continue
        rel = fp.relative_to(root).as_posix()
        if _PHASER_IMPORT_RE.search(text) or "phaser" in fp.name.lower():
            uses_phaser = True
        rep = inspect_phaser_lifecycle_leaks(text, file_label=rel)
        if rep["phaserListenerCount"] or rep["windowListenerCount"] or rep["sceneTransitions"] or rep["findings"]:
            file_reports.append(rep)
        findings.extend(rep["findings"])
        scene_transitions.extend(rep["sceneTransitions"])
        has_pixel_art = has_pixel_art or rep["hasPixelArt"] or rep["hasAntialiasFalse"]
        has_touch = has_touch or rep["hasTouchOrPointer"]

    warnings: list[str] = [f["message"] for f in findings]
    if uses_phaser and not has_pixel_art:
        warnings.append("No explicit pixelArt/roundPixels/antialias:false configuration detected.")

    return {
        "ok": len(findings) == 0,
        "engine": "phaser",
        "root": str(root),
        "usesPhaser": uses_phaser,
        "hasPixelArtConfig": has_pixel_art,
        "hasTouchOrPointer": has_touch,
        "sceneTransitionCount": len(scene_transitions),
        "sceneTransitions": scene_transitions[:40],
        "leakRiskCount": len(findings),
        "findings": findings,
        "warnings": warnings,
        "filesChecked": len(code_files),
        "fileReports": file_reports[:40],
    }


def check_phaser_restart_cycles(cycles: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate Phaser listener/trigger stability across repeated scene restart/pause cycles (e.g. 10x)."""
    if not isinstance(cycles, list) or not cycles:
        return {
            "ok": False,
            "code": "INVALID_ARGUMENT",
            "reason": "empty_cycle_samples",
            "cycleCount": 0,
            "listenerGrowth": 0,
            "duplicateInputDetected": False,
        }
    listener_counts: list[int] = []
    duplicate_inputs: list[int] = []
    for idx, row in enumerate(cycles):
        if not isinstance(row, dict):
            continue
        lc = int(row.get("listenerCount", 0))
        listener_counts.append(lc)
        tpi = row.get("triggersPerInput")
        if isinstance(tpi, (int, float)) and tpi > 1:
            duplicate_inputs.append(idx)

    growth = (listener_counts[-1] - listener_counts[0]) if len(listener_counts) >= 2 else 0
    leaked = growth > 0
    dup = len(duplicate_inputs) > 0
    ok = not leaked and not dup
    return {
        "ok": ok,
        "code": "" if ok else "PROBE_FAILED",
        "reason": "" if ok else ("listener_leak_detected" if leaked else "duplicate_input_trigger"),
        "cycleCount": len(listener_counts),
        "listenerCounts": listener_counts,
        "listenerGrowth": growth,
        "duplicateInputDetected": dup,
        "duplicateInputCycles": duplicate_inputs,
    }


def _inspect_gltf_json(gltf_path: Path, root: Path) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    missing_uris: list[str] = []
    external_uris: list[str] = []
    try:
        data = json.loads(gltf_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"passed": False, "errors": [f"glTF JSON parse failed: {exc}"], "warnings": [], "missingUris": [], "externalUris": []}
    if not isinstance(data, dict):
        return {"passed": False, "errors": ["glTF root must be a JSON object"], "warnings": [], "missingUris": [], "externalUris": []}
    for section in ("buffers", "images"):
        for item in data.get(section) or []:
            if not isinstance(item, dict):
                continue
            uri = str(item.get("uri") or "").strip()
            if not uri:
                continue
            if uri.startswith("data:"):
                continue
            is_ext, exists, norm = _resolve_local_asset(root, uri, gltf_path.parent)
            if is_ext:
                external_uris.append(norm)
                warnings.append(f"External {section[:-1]} URI: {norm}")
            elif not exists:
                missing_uris.append(norm)
                errors.append(f"Missing local {section[:-1]} URI: {norm}")
    return {
        "passed": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "missingUris": missing_uris,
        "externalUris": external_uris,
        "metrics": {
            "meshCount": len(data.get("meshes") or []),
            "materialCount": len(data.get("materials") or []),
            "textureCount": len(data.get("textures") or []),
            "animationCount": len(data.get("animations") or []),
        },
    }


def diagnose_three_project(
    project_root: str | Path,
    *,
    max_glb_triangles: int = 200000,
    max_glb_file_mb: float = 50.0,
) -> dict[str, Any]:
    """Offline diagnostic for Three.js / GLB projects (T53/T54), reusing glb_preflight.inspect_glb_preflight."""
    root = Path(project_root).resolve()
    code_files = _iter_project_files(root, _CODE_EXTS)
    glb_files = _iter_project_files(root, {".glb"})
    gltf_files = _iter_project_files(root, {".gltf"})

    uses_three = False
    has_camera = False
    has_raycaster = False
    has_raf = False
    has_ctx_lost = False
    has_ctx_restored = False
    has_webgl2_fallback = False
    uses_draco = False
    uses_ktx2 = False
    dispose_hits = {k: False for k in _THREE_DISPOSE_RE}
    missing_assets: list[str] = []
    external_assets: list[str] = []
    missing_decoders: list[str] = []

    for fp in code_files:
        text = _read_bounded(fp)
        if not text:
            continue
        if _THREE_IMPORT_RE.search(text) or "three" in fp.name.lower():
            uses_three = True
        if _THREE_CAMERA_RE.search(text):
            has_camera = True
        if _THREE_RAYCASTER_RE.search(text):
            has_raycaster = True
        if _THREE_RAF_RE.search(text):
            has_raf = True
        if _THREE_CTX_LOST_RE.search(text):
            has_ctx_lost = True
        if _THREE_CTX_RESTORED_RE.search(text):
            has_ctx_restored = True
        if _THREE_WEBGL2_FALLBACK_RE.search(text):
            has_webgl2_fallback = True
        if _THREE_DRACO_RE.search(text):
            uses_draco = True
        if _THREE_KTX2_RE.search(text):
            uses_ktx2 = True
        for k, pat in _THREE_DISPOSE_RE.items():
            if pat.search(text):
                dispose_hits[k] = True

        for ref in _THREE_GLTF_LOAD_RE.findall(text):
            is_ext, exists, norm = _resolve_local_asset(root, ref, root)
            if is_ext:
                if norm not in external_assets:
                    external_assets.append(norm)
            elif not exists and norm not in missing_assets:
                missing_assets.append(norm)

        for ref in _THREE_TEX_LOAD_RE.findall(text):
            is_ext, exists, norm = _resolve_local_asset(root, ref, root)
            if is_ext:
                if norm not in external_assets:
                    external_assets.append(norm)
            elif not exists and norm not in missing_assets:
                missing_assets.append(norm)

        for dec in _THREE_DECODER_PATH_RE.findall(text):
            is_ext, exists, norm = _resolve_local_asset(root, dec, root)
            if is_ext:
                if norm not in external_assets:
                    external_assets.append(norm)
            elif not exists and norm not in missing_decoders:
                missing_decoders.append(norm)

    glb_reports: list[dict[str, Any]] = []
    glb_errors: list[str] = []
    for gp in glb_files:
        rel = gp.relative_to(root).as_posix()
        rep = inspect_glb_preflight(
            gp,
            max_triangles=max_glb_triangles,
            max_file_mb=max_glb_file_mb,
            max_origin_distance=100.0,
        )
        rep["path"] = rel
        glb_reports.append(rep)
        if not rep.get("passed"):
            glb_errors.extend(f"{rel}: {e}" for e in (rep.get("errors") or []))

    gltf_reports: list[dict[str, Any]] = []
    for gp in gltf_files:
        rel = gp.relative_to(root).as_posix()
        rep = _inspect_gltf_json(gp, root)
        rep["path"] = rel
        gltf_reports.append(rep)
        if not rep.get("passed"):
            missing_assets.extend(m for m in rep.get("missingUris") or [] if m not in missing_assets)

    warnings: list[str] = []
    errors: list[str] = list(glb_errors)
    if missing_assets:
        errors.append(f"Missing local 3D assets/textures: {', '.join(missing_assets)}")
    if missing_decoders:
        errors.append(f"Missing local decoder assets: {', '.join(missing_decoders)}")
    if uses_draco and not missing_decoders:
        # Check if any draco decoder file exists locally
        has_local_draco = any("draco" in p.name.lower() for p in _iter_project_files(root, {".wasm", ".js"}))
        if not has_local_draco:
            warnings.append("DRACOLoader referenced without local decoder wasm/js assets.")
    if uses_ktx2 and not missing_decoders:
        has_local_basis = any("basis" in p.name.lower() for p in _iter_project_files(root, {".wasm", ".js"}))
        if not has_local_basis:
            warnings.append("KTX2Loader referenced without local Basis transcoder wasm/js assets.")
    if uses_three:
        if not has_ctx_lost:
            warnings.append("Missing webglcontextlost handler (T54 context recovery risk).")
        if not has_ctx_restored:
            warnings.append("Missing webglcontextrestored handler (T54 context recovery risk).")
        if not has_webgl2_fallback:
            warnings.append("No explicit WebGL2 availability check or fallback path detected.")
        if not dispose_hits["renderer"]:
            warnings.append("No renderer.dispose() call detected.")
        if has_raf and not dispose_hits["cancelRaf"]:
            warnings.append("requestAnimationFrame used without cancelAnimationFrame cleanup.")

    return {
        "ok": len(errors) == 0,
        "engine": "three",
        "root": str(root),
        "usesThree": uses_three,
        "hasCamera": has_camera,
        "hasRaycaster": has_raycaster,
        "webgl2Fallback": {
            "hasContextLostHandler": has_ctx_lost,
            "hasContextRestoredHandler": has_ctx_restored,
            "hasWebgl2CheckOrFallback": has_webgl2_fallback,
        },
        "disposalCoverage": dispose_hits,
        "glbCount": len(glb_files),
        "gltfCount": len(gltf_files),
        "glbReports": glb_reports,
        "gltfReports": gltf_reports,
        "missingAssets": missing_assets,
        "missingDecoders": missing_decoders,
        "externalAssets": external_assets,
        "errors": errors,
        "warnings": warnings,
    }


def check_three_disposal_trend(snapshots: list[dict[str, Any]]) -> dict[str, Any]:
    """Analyze repeated reload resource snapshots (e.g. 10 refreshes) for renderer/GPU/listener leaks (T54)."""
    tracked_keys = ("geometries", "textures", "materials", "renderers", "listeners", "rafHandles")
    if not isinstance(snapshots, list) or len(snapshots) < 2:
        return {
            "ok": False,
            "code": "INVALID_ARGUMENT",
            "reason": "insufficient_snapshots",
            "sampleCount": len(snapshots) if isinstance(snapshots, list) else 0,
            "leakedResources": [],
            "trends": {},
        }

    trends: dict[str, dict[str, Any]] = {}
    leaked: list[str] = []
    for key in tracked_keys:
        vals: list[int] = []
        for s in snapshots:
            if isinstance(s, dict) and isinstance(s.get(key), (int, float)):
                vals.append(int(s[key]))
        if len(vals) < 2:
            continue
        delta = vals[-1] - vals[0]
        positive_steps = sum(1 for i in range(1, len(vals)) if vals[i] > vals[i - 1])
        is_leaking = delta > 0 and positive_steps >= max(1, (len(vals) - 1) // 2)
        if is_leaking:
            leaked.append(key)
        trends[key] = {
            "first": vals[0],
            "last": vals[-1],
            "min": min(vals),
            "max": max(vals),
            "delta": delta,
            "positiveSteps": positive_steps,
            "leaking": is_leaking,
        }

    ok = len(leaked) == 0
    return {
        "ok": ok,
        "code": "" if ok else "UNVERIFIED",
        "reason": "" if ok else "resource_leak_detected",
        "sampleCount": len(snapshots),
        "leakedResources": leaked,
        "trends": trends,
    }
