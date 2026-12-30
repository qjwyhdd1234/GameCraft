"""Sculta 3D modeling runner (formerly Forma; architectural kits, landmarks, hard-surface props)."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from typing import Any
import uuid

from .workspace_exec.runner import WindowsProcessJob, resolve_host_tool, scrub_secret_env


def find_sculta_command(*, project_root: Path | None = None) -> tuple[list[str], str]:
    """Locate a native CLI or its npm entrypoint, preserving legacy Forma fallback."""
    kinds = {"sculta": ("sculta-3d", "sculta"), "forma": ("forma-3d", "forma")}
    for kind, names in kinds.items():
        value = os.environ.get(f"{kind.upper()}_EXE")
        if value:
            # An explicit but unsafe override must not silently select a different installation.
            override = Path(value)
            name = override.stem.lower()
            return resolve_host_tool(
                name, project_root=project_root, override=override, packages=names if name in names else (),
            ), kind

    appdata = os.environ.get("APPDATA")
    if os.name == "nt":
        extra_dirs = (Path(appdata) / "npm",) if appdata else ()
    else:
        home = Path.home()
        extra_dirs = (Path("/opt/homebrew/bin"), Path("/usr/local/bin"), home / ".npm-global/bin", home / ".local/bin")
    for kind, names in kinds.items():
        for name in names:
            try:
                return resolve_host_tool(name, project_root=project_root, packages=names, extra_dirs=extra_dirs), kind
            except FileNotFoundError:
                continue
    raise FileNotFoundError("Sculta CLI (sculta-3d) not found. Install with npm install -g sculta-3d.")


def find_forma_command() -> list[str]:
    """Backward-compatible wrapper returning Sculta/Forma CLI command."""
    cmd, _ = find_sculta_command()
    return cmd


def _subproc_kwargs() -> dict[str, Any]:
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}


def run_sculta_eval(
    project_root: Path,
    *,
    code: str | None = None,
    script_path: str | None = None,
    out_mesh: str | None = None,
    render_png: str | None = None,
    draw_svg: str | None = None,
    view: str = "quad",
    size: int = 768,
    scene: bool = True,
    strict: bool = True,
    timeout: int = 90,
) -> dict[str, Any]:
    """Run Sculta-Pipe (or legacy Forma-Pipe) script/code, returning GLB export & 4-view studio PNG."""
    if not code and not script_path:
        raise ValueError("Either code or script_path is required.")

    root_res = project_root.resolve()
    base_cmd, engine_name = find_sculta_command(project_root=root_res)
    program = Path(base_cmd[0])
    if not program.is_absolute() or program.suffix.lower() in {".bat", ".cmd", ".ps1"}:
        raise PermissionError("Sculta requires a directly executable host program.")
    cmd = [*base_cmd, "eval"]
    if scene:
        cmd.append("--scene")
    cmd.append("--strict" if strict else "--no-strict")

    temp_file: Path | None = None

    def _safe_under_root(rel: str) -> Path:
        cand = (root_res / rel).resolve()
        if cand != root_res and root_res not in cand.parents:
            raise PermissionError(f"Path escapes project root: {rel}")
        return cand

    try:
        if script_path:
            src = _safe_under_root(script_path)
            script_arg = str(src)
        else:
            fd, tname = tempfile.mkstemp(prefix="gas_sculta_", suffix=f".{engine_name}")
            os.close(fd)
            temp_file = Path(tname)
            temp_file.write_text(code or "", encoding="utf-8")
            script_arg = str(temp_file)

        resolved_mesh: Path | None = None
        if out_mesh:
            resolved_mesh = _safe_under_root(out_mesh)
            resolved_mesh.parent.mkdir(parents=True, exist_ok=True)
            cmd.extend(["--out", str(resolved_mesh)])

        resolved_png: Path | None = None
        if render_png:
            resolved_png = _safe_under_root(render_png)
        else:
            resolved_png = _safe_under_root(f"docs/proof/{engine_name}/{engine_name}_{uuid.uuid4().hex[:8]}.png")
        resolved_png.parent.mkdir(parents=True, exist_ok=True)
        cmd.extend(["--render", str(resolved_png), "--view", view, "--size", str(int(size))])

        resolved_svg: Path | None = None
        if draw_svg:
            resolved_svg = _safe_under_root(draw_svg)
            resolved_svg.parent.mkdir(parents=True, exist_ok=True)
            cmd.extend(["--draw", str(resolved_svg)])

        cmd.append(script_arg)

        from .op_registry import (
            OperationCancelledError,
            is_current_op_cancelled,
            raise_if_cancelled,
            register_subprocess,
            terminate_process_tree,
            unregister_subprocess,
        )

        raise_if_cancelled()
        proc = subprocess.Popen(
            cmd,
            cwd=str(root_res),
            shell=False,
            env=scrub_secret_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **_subproc_kwargs(),
        )
        job = WindowsProcessJob(proc)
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

        t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
        t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
        timed_out = False
        try:
            register_subprocess(proc)
            t_out.start()
            t_err.start()
            deadline = time.monotonic() + max(5, int(timeout))
            while proc.poll() is None:
                if is_current_op_cancelled():
                    raise OperationCancelledError("Sculta 建模任务已手动停止")
                if time.monotonic() >= deadline:
                    err_chunks.append(f"\nTimeoutExpired: {engine_name} timed out after {timeout}s")
                    timed_out = True
                    break
                time.sleep(0.08)
            raise_if_cancelled()
        finally:
            stopped = job.close()
            if proc.poll() is None:
                if not stopped:
                    terminate_process_tree(proc, timeout=2.0)
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
            unregister_subprocess(proc)
            for reader, st in ((t_out, proc.stdout), (t_err, proc.stderr)):
                if reader.ident is not None:
                    reader.join(timeout=2.5)
                try:
                    if st is not None and not reader.is_alive():
                        st.close()
                except Exception:
                    pass
        stdout_txt = "".join(out_chunks)
        stderr_txt = "".join(err_chunks)
        from .glb_preflight import classify_modeling_error, inspect_glb_preflight
        expected_outs = [p for p in (resolved_mesh, resolved_png, resolved_svg) if p is not None]
        glb_summary = None
        if resolved_mesh and resolved_mesh.is_file() and resolved_mesh.suffix.lower() == ".glb":
            try:
                glb_summary = inspect_glb_preflight(resolved_mesh)
            except Exception:
                glb_summary = None
        rc = 124 if timed_out else int(proc.returncode or 0)
        diag = classify_modeling_error(
            rc,
            stdout_txt,
            stderr_txt,
            engine=engine_name,
            expected_outputs=expected_outs or None,
        )
        ok_flag = (not timed_out) and rc == 0 and diag.get("errorKind") != "empty_output"
        return {
            "ok": ok_flag,
            "engine": engine_name,
            "returncode": rc,
            "stdout": stdout_txt[-4000:],
            "stderr": stderr_txt[-2500:],
            "out_mesh": str(resolved_mesh) if resolved_mesh and resolved_mesh.is_file() else None,
            "render_png": str(resolved_png) if resolved_png and resolved_png.is_file() else None,
            "draw_svg": str(resolved_svg) if resolved_svg and resolved_svg.is_file() else None,
            "glb_preflight": glb_summary,
            "diagnosis": diag if diag.get("errorKind") else None,
        }
    finally:
        if temp_file:
            temp_file.unlink(missing_ok=True)


# Backward-compatible alias
run_forma_eval = run_sculta_eval
