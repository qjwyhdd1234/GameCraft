"""Sculta 3D modeling runner (formerly Forma; architectural kits, landmarks, hard-surface props)."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any
import uuid


def find_sculta_command() -> tuple[list[str], str]:
    """Locate Sculta CLI first (sculta-3d.cmd/sculta.cmd), falling back cleanly to Forma CLI."""
    for env_key, kind in (("SCULTA_EXE", "sculta"), ("FORMA_EXE", "forma")):
        env_bin = os.environ.get(env_key)
        if env_bin and os.path.isfile(env_bin):
            return [env_bin], kind

    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            for cand_name in ("sculta-3d.cmd", "sculta.cmd", "sculta-3d.exe", "sculta.exe"):
                cand = Path(appdata) / "npm" / cand_name
                if cand.is_file():
                    return [str(cand)], "sculta"
            for cand_name in ("forma-3d.cmd", "forma.cmd", "forma-3d.exe", "forma.exe"):
                cand = Path(appdata) / "npm" / cand_name
                if cand.is_file():
                    return [str(cand)], "forma"

    for name, kind in (("sculta-3d", "sculta"), ("sculta", "sculta"), ("forma-3d", "forma"), ("forma", "forma")):
        hit = shutil.which(name)
        if hit:
            return [hit], kind

    if os.name != "nt":
        home = Path.home()
        for base in (Path("/opt/homebrew/bin"), Path("/usr/local/bin"), home / ".npm-global" / "bin", home / ".local" / "bin"):
            for name, kind in (("sculta-3d", "sculta"), ("sculta", "sculta"), ("forma-3d", "forma"), ("forma", "forma")):
                cand = base / name
                if cand.is_file():
                    return [str(cand)], kind

    raise FileNotFoundError("Sculta CLI (sculta-3d) not found. Install with `npm install -g sculta-3d`.")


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

    base_cmd, engine_name = find_sculta_command()
    cmd = [*base_cmd, "eval"]
    if scene:
        cmd.append("--scene")
    cmd.append("--strict" if strict else "--no-strict")

    temp_file: Path | None = None
    try:
        if script_path:
            src = (project_root / script_path).resolve()
            script_arg = str(src)
        else:
            fd, tname = tempfile.mkstemp(prefix="gas_sculta_", suffix=f".{engine_name}")
            os.close(fd)
            temp_file = Path(tname)
            temp_file.write_text(code or "", encoding="utf-8")
            script_arg = str(temp_file)

        resolved_mesh: Path | None = None
        if out_mesh:
            resolved_mesh = (project_root / out_mesh).resolve()
            resolved_mesh.parent.mkdir(parents=True, exist_ok=True)
            cmd.extend(["--out", str(resolved_mesh)])

        resolved_png: Path | None = None
        if render_png:
            resolved_png = (project_root / render_png).resolve()
        else:
            cap_dir = project_root / "docs" / "proof" / engine_name
            cap_dir.mkdir(parents=True, exist_ok=True)
            resolved_png = cap_dir / f"{engine_name}_{uuid.uuid4().hex[:8]}.png"
        resolved_png.parent.mkdir(parents=True, exist_ok=True)
        cmd.extend(["--render", str(resolved_png), "--view", view, "--size", str(int(size))])

        resolved_svg: Path | None = None
        if draw_svg:
            resolved_svg = (project_root / draw_svg).resolve()
            resolved_svg.parent.mkdir(parents=True, exist_ok=True)
            cmd.extend(["--draw", str(resolved_svg)])

        cmd.append(script_arg)

        proc = subprocess.run(
            cmd,
            cwd=str(project_root),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            text=True,
            encoding="utf-8",
            errors="replace",
            **_subproc_kwargs(),
        )
        return {
            "ok": proc.returncode == 0,
            "engine": engine_name,
            "returncode": proc.returncode,
            "stdout": proc.stdout[-4000:],
            "stderr": proc.stderr[-2500:],
            "out_mesh": str(resolved_mesh) if resolved_mesh and resolved_mesh.is_file() else None,
            "render_png": str(resolved_png) if resolved_png and resolved_png.is_file() else None,
            "draw_svg": str(resolved_svg) if resolved_svg and resolved_svg.is_file() else None,
        }
    finally:
        if temp_file:
            temp_file.unlink(missing_ok=True)


# Backward-compatible alias
run_forma_eval = run_sculta_eval
