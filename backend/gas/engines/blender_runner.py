"""Blender 5.2 headless runner with factory-startup isolation, serialization lock, and Mesh QA audit."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any

from ..config import bundle_root
from .op_registry import (
    terminate_process_tree,
    OperationCancelledError,
    is_current_op_cancelled,
    raise_if_cancelled,
    register_subprocess,
    unregister_subprocess,
)

# Serialize headless Blender processes so concurrent workers/audits never fight over GPU/unified RAM
_BLENDER_PROC_LOCK = threading.Lock()


def find_blender_exe() -> str:
    env_bin = os.environ.get("BLENDER_EXE")
    if env_bin and os.path.isfile(env_bin):
        return env_bin
    candidates: list[str] = [
        r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe",
        r"C:\Program Files\Blender Foundation\Blender 5.1\blender.exe",
        r"C:\Program Files\Blender Foundation\Blender 5.0\blender.exe",
        r"C:\Program Files\Blender Foundation\Blender 4.4\blender.exe",
        "/Applications/Blender.app/Contents/MacOS/Blender",
        str(Path.home() / "Applications" / "Blender.app" / "Contents" / "MacOS" / "Blender"),
    ]
    # Auto-discover versioned macOS bundles such as /Applications/Blender 5.2.app
    for app_root in (Path("/Applications"), Path.home() / "Applications"):
        if app_root.is_dir():
            try:
                for app_dir in sorted(app_root.glob("Blender*.app"), reverse=True):
                    cand = app_dir / "Contents" / "MacOS" / "Blender"
                    if cand.is_file():
                        candidates.append(str(cand))
            except OSError:
                pass
    for cand in candidates:
        if os.path.isfile(cand):
            return cand
    found = shutil.which("blender")
    if found:
        return found
    raise FileNotFoundError("Blender 5.2 executable not found. Set BLENDER_EXE environment variable.")


def find_mesh_qa_script() -> Path | None:
    """Locate bundled headless Blender mesh_qa_audit.py script."""
    candidates = [
        bundle_root() / "knowledge" / "scripts" / "mesh_qa_audit.py",
        Path(__file__).resolve().parents[3] / "knowledge" / "scripts" / "mesh_qa_audit.py",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _run_blender_popen(
    cmd: list[str],
    *,
    cwd: Path,
    timeout: int,
) -> tuple[int, str, str]:
    """Run a single serialized, cancellable headless Blender subprocess."""
    raise_if_cancelled()
    kwargs: dict[str, Any] = {
        "cwd": str(cwd),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    with _BLENDER_PROC_LOCK:
        raise_if_cancelled()
        proc = subprocess.Popen(cmd, **kwargs)
        register_subprocess(proc)
        out_chunks: list[str] = []
        err_chunks: list[str] = []

        def _drain(stream: Any, sink: list[str]) -> None:
            if stream is None:
                return
            try:
                while True:
                    chunk = stream.read(4096)
                    if not chunk:
                        break
                    sink.append(chunk)
            except Exception:
                pass

        # Drain stdout & stderr concurrently so Blender output >4KB (Windows pipe buffer) never deadlocks!
        t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
        t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
        t_out.start()
        t_err.start()
        try:
            deadline = time.monotonic() + max(5, int(timeout))
            while proc.poll() is None:
                if is_current_op_cancelled():
                    terminate_process_tree(proc, timeout=3.0)
                    raise OperationCancelledError("Blender 后台任务已手动停止")
                if time.monotonic() >= deadline:
                    terminate_process_tree(proc, timeout=3.0)
                    t_out.join(timeout=1.5)
                    t_err.join(timeout=1.5)
                    return 124, "".join(out_chunks), ("".join(err_chunks) + f"\nTimeoutExpired: Blender timed out after {timeout}s").strip()
                time.sleep(0.1)
            t_out.join(timeout=3.0)
            t_err.join(timeout=3.0)
            return int(proc.returncode or 0), "".join(out_chunks), "".join(err_chunks)
        finally:
            unregister_subprocess(proc)
            for st in (proc.stdout, proc.stderr):
                try:
                    if st is not None:
                        st.close()
                except Exception:
                    pass


BLENDER_SPATIAL_HOOK = r'''
# --- Game Agent Studio automatic object projection metadata helper ---
def _gas_export_spatial_meta(meta_path):
    import json, bpy
    from mathutils import Vector
    from bpy_extras.object_utils import world_to_camera_view
    scene = bpy.context.scene
    cam = scene.camera
    if not cam:
        return
    objs = []
    for obj in scene.objects:
        if obj.type != 'MESH' or obj.hide_render:
            continue
        corners = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
        pts = [world_to_camera_view(scene, cam, p) for p in corners]
        xs = [p.x for p in pts if p.z > 0]
        ys = [1.0 - p.y for p in pts if p.z > 0]
        if not xs or not ys:
            continue
        u1, v1 = max(0.0, min(xs)), max(0.0, min(ys))
        u2, v2 = min(1.0, max(xs)), min(1.0, max(ys))
        if (u2 - u1) < 0.01 or (v2 - v1) < 0.01:
            continue
        mats = [m.name for m in obj.data.materials if m]
        center = sum(corners, Vector()) / 8.0
        dims = obj.dimensions
        objs.append({
            "name": obj.name,
            "fullName": obj.name,
            "className": "BlenderMesh",
            "box": [round(u1, 4), round(v1, 4), round(u2, 4), round(v2, 4)],
            "worldPos": [round(center.x, 4), round(center.y, 4), round(center.z, 4)],
            "worldSize": [round(dims.x, 4), round(dims.y, 4), round(dims.z, 4)],
            "materials": mats,
            "polyCount": len(obj.data.polygons),
        })
    with open(meta_path, "w", encoding="utf-8") as fh:
        json.dump({"ok": True, "source": "blender", "cameraName": cam.name, "objects": objs}, fh, ensure_ascii=False, indent=2)
'''


def _resolve_contained_path(project_root: Path, raw_path: str) -> Path:
    """Resolve raw_path inside project_root and reject traversal or symlink escapes."""
    root_res = project_root.resolve()
    candidate = Path(raw_path)
    if candidate.is_absolute():
        resolved = candidate.resolve()
    else:
        resolved = (root_res / candidate).resolve()
    if resolved != root_res and root_res not in resolved.parents:
        raise PermissionError(f"Path escapes project root: {raw_path}")
    return resolved


def run_blender_script(
    project_root: Path,
    *,
    script_path: str | None = None,
    code: str | None = None,
    blend_file: str | None = None,
    factory_startup: bool = True,
    export_meta_to: Path | None = None,
    timeout: int = 240,
) -> dict[str, Any]:
    """Run a headless Blender 5.2 Python script inside project_root."""
    if not script_path and not code:
        raise ValueError("Either script_path or code is required.")
    blender = find_blender_exe()
    temp_script: Path | None = None
    temp_meta_owned = export_meta_to is None
    if export_meta_to is not None:
        meta_file = export_meta_to
    else:
        mfd, mname = tempfile.mkstemp(prefix="gas_bpy_meta_", suffix=".json")
        os.close(mfd)
        meta_file = Path(mname)
        meta_file.unlink(missing_ok=True)
    try:
        if script_path:
            target = _resolve_contained_path(project_root, script_path)
            if target.is_file():
                script_text = target.read_text(encoding="utf-8")
            elif code:
                # Tolerate models passing both inline `code` and a target `script_path` before creating the file
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(code, encoding="utf-8")
                except OSError:
                    pass
                script_text = code
            else:
                raise FileNotFoundError(f"Blender script not found: {target}")
        else:
            script_text = code or ""

        meta_file.parent.mkdir(parents=True, exist_ok=True)
        wrapped = (
            script_text
            + "\n\n"
            + BLENDER_SPATIAL_HOOK
            + f"\ntry:\n    _gas_export_spatial_meta({json.dumps(str(meta_file))})\nexcept Exception:\n    pass\n"
        )
        fd, tname = tempfile.mkstemp(prefix="gas_bpy_", suffix=".py")
        os.close(fd)
        temp_script = Path(tname)
        temp_script.write_text(wrapped, encoding="utf-8")

        cmd = [blender, "-b"]
        if blend_file:
            bf = _resolve_contained_path(project_root, blend_file)
            cmd.append(str(bf))
        if factory_startup:
            cmd.append("--factory-startup")
        cmd.extend(["--python-exit-code", "1", "--python", str(temp_script)])

        rc, stdout, stderr = _run_blender_popen(cmd, cwd=project_root, timeout=timeout)
        spatial_meta = None
        if meta_file.is_file():
            try:
                spatial_meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                spatial_meta = None
        from .glb_preflight import classify_modeling_error
        diag = classify_modeling_error(rc, stdout, stderr, engine="blender")
        return {
            "ok": rc == 0,
            "returncode": rc,
            "stdout": stdout[-4500:],
            "stderr": stderr[-2500:],
            "spatial_meta": spatial_meta,
            "meta_path": str(meta_file) if (not temp_meta_owned and meta_file.is_file()) else None,
            "diagnosis": diag if diag.get("errorKind") else None,
        }
    finally:
        if temp_script:
            temp_script.unlink(missing_ok=True)
        if temp_meta_owned:
            meta_file.unlink(missing_ok=True)


def run_blender_mesh_qa(
    project_root: Path,
    *,
    model_path: Path | None = None,
    blend_file: Path | None = None,
    profile: str = "roblox",
    accessory: bool = False,
    max_tris: int | None = None,
    ground_z: float | None = None,
    timeout: int = 180,
) -> dict[str, Any]:
    """Run bundled deterministic BMesh/BVHTree mesh QA audit in a clean --factory-startup Blender process."""
    qa_script = find_mesh_qa_script()
    if qa_script is None:
        return {"ok": False, "available": False, "error": "Bundled mesh_qa_audit.py script not found."}
    try:
        blender = find_blender_exe()
    except FileNotFoundError as exc:
        return {"ok": False, "available": False, "error": str(exc)}

    if model_path is None and blend_file is None:
        raise ValueError("Either model_path or blend_file is required for run_blender_mesh_qa.")

    prof = profile if profile in ("game", "roblox", "render", "print") else "game"
    fd, json_name = tempfile.mkstemp(prefix="gas_mesh_qa_", suffix=".json")
    os.close(fd)
    json_path = Path(json_name)
    json_path.unlink(missing_ok=True)
    try:
        cmd = [blender, "-b"]
        if blend_file is not None:
            cmd.append(str(blend_file.resolve()))
        cmd.extend(
            [
                "--factory-startup",
                "--python-exit-code",
                "1",
                "--python",
                str(qa_script),
                "--",
                "--profile",
                prof,
                "--json",
                str(json_path),
            ]
        )
        if model_path is not None:
            cmd.extend(["--import", str(model_path.resolve())])
        if accessory:
            cmd.append("--accessory")
        if max_tris is not None and int(max_tris) > 0:
            cmd.extend(["--max-tris", str(int(max_tris))])
        if ground_z is not None:
            cmd.extend(["--ground", str(float(ground_z))])

        rc, stdout, stderr = _run_blender_popen(cmd, cwd=project_root, timeout=timeout)
        report: dict[str, Any] | None = None
        if json_path.is_file():
            try:
                loaded = json.loads(json_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    report = loaded
            except (OSError, ValueError):
                report = None

        if report is not None and rc in (0, 2):
            return {
                "ok": True,
                "available": True,
                "passed": bool(report.get("pass", False)),
                "returncode": rc,
                "report": report,
            }
        return {
            "ok": False,
            "available": True,
            "passed": False,
            "returncode": rc,
            "error": (stderr or stdout or f"Blender mesh QA failed (exit {rc})")[-1200:],
        }
    finally:
        json_path.unlink(missing_ok=True)
