"""Stage 4A Godot 4 FastAPI router: project inspect, scene read/patch, and headless verify."""

from __future__ import annotations

import asyncio
import os
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .engines.godot4.cli_runner import (
    detect_godot4_cli,
    detect_godot_mcp_integration,
    run_godot4_headless_check,
)
from .engines.godot4.project_io import (
    inspect_godot_project,
    patch_tscn_scene,
    read_tscn_scene,
)

_WIN_ABS_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'`,;)]*")
_UNIX_ABS_RE = re.compile(
    r"(?<!\w)/(?:Users|home|private|var|tmp|opt|Volumes|mnt|root|Applications|Library)/[^\s\"'`,;)]*"
)


class ScenePatchReq(BaseModel):
    project_id: str | None = None
    path: str
    expectedVersion: str | None = None
    ops: list[dict[str, Any]] = Field(default_factory=list)


class GodotVerifyReq(BaseModel):
    project_id: str | None = None


def _relativize_or_scrub_str(value: str, project_root: Path) -> str:
    if not value:
        return value
    if value.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", value):
        try:
            return Path(value).resolve().relative_to(project_root).as_posix()
        except (OSError, ValueError):
            pass
    out = value
    for variant in (str(project_root), project_root.as_posix()):
        if variant:
            out = out.replace(variant, ".")
    out = _WIN_ABS_RE.sub("<path>", out)
    out = _UNIX_ABS_RE.sub("<path>", out)
    return out


def _scrub_abs_paths(value: Any, project_root: Path) -> Any:
    if isinstance(value, str):
        return _relativize_or_scrub_str(value, project_root)
    if isinstance(value, list):
        return [_scrub_abs_paths(item, project_root) for item in value]
    if isinstance(value, dict):
        return {str(k): _scrub_abs_paths(v, project_root) for k, v in value.items()}
    return value


def _public_cli_summary(cli: dict[str, Any]) -> dict[str, Any]:
    raw_path = str(cli.get("path") or "")
    return {
        "installed": bool(cli.get("installed")),
        "version": cli.get("version"),
        "major": cli.get("major"),
        "isGodot4": bool(cli.get("isGodot4")),
        "binaryName": os.path.basename(raw_path) if raw_path else "",
    }


def _status_for_error_code(code: str) -> int:
    if code == "VERSION_CONFLICT":
        return 409
    if code == "NOT_FOUND":
        return 404
    return 400


def create_stage4_godot_router(cfg_store: Any, *, data_dir: Path) -> APIRouter:
    """Create the FastAPI router exposing Stage 4A Godot 4 inspection, scene patching, and verification."""
    router = APIRouter()
    data_dir_path = Path(data_dir)

    def _resolve_project(project_id: str | None) -> tuple[str, Path]:
        proj = cfg_store.get_project(project_id or None)
        if not proj:
            raise HTTPException(status_code=404, detail=f"Project not found: {project_id or ''}")
        pid = str(proj.get("id") or "").strip()
        raw_root = str(proj.get("root") or "").strip()
        if not pid or not raw_root:
            raise HTTPException(status_code=404, detail="Project is missing id or root path.")
        return pid, Path(raw_root).resolve()

    @router.get("/api/stage4/godot/inspect")
    async def stage4_godot_inspect(project_id: str | None = Query(default=None)) -> dict[str, Any]:
        pid, root = await asyncio.to_thread(_resolve_project, project_id)
        info = await asyncio.to_thread(inspect_godot_project, root)
        cli = _public_cli_summary(await asyncio.to_thread(detect_godot4_cli))
        mcp_bridge = await asyncio.to_thread(detect_godot_mcp_integration, data_dir=data_dir_path, project_root=root)
        payload = {
            "ok": True,
            "projectId": pid,
            "isGodotProject": info["isGodotProject"],
            "project": info["project"],
            "scenes": info["scenes"],
            "scripts": info["scripts"],
            "cli": cli,
            "mcpBridge": mcp_bridge,
        }
        return _scrub_abs_paths(payload, root)

    @router.get("/api/stage4/godot/scene")
    async def stage4_godot_scene_read(
        project_id: str | None = Query(default=None),
        path: str = Query(...),
    ) -> Any:
        _, root = await asyncio.to_thread(_resolve_project, project_id)
        res = await asyncio.to_thread(read_tscn_scene, root, path)
        scrubbed = _scrub_abs_paths(res, root)
        if not res.get("ok"):
            return JSONResponse(status_code=_status_for_error_code(str(res.get("code") or "")), content=scrubbed)
        return scrubbed

    @router.post("/api/stage4/godot/scene/patch")
    async def stage4_godot_scene_patch(req: ScenePatchReq) -> Any:
        _, root = await asyncio.to_thread(_resolve_project, req.project_id)
        res = await asyncio.to_thread(
            patch_tscn_scene,
            root,
            req.path,
            expected_version=req.expectedVersion,
            ops=req.ops,
        )
        scrubbed = _scrub_abs_paths(res, root)
        if not res.get("ok"):
            return JSONResponse(status_code=_status_for_error_code(str(res.get("code") or "")), content=scrubbed)
        return scrubbed

    @router.post("/api/stage4/godot/verify")
    async def stage4_godot_verify(req: GodotVerifyReq | None = None) -> dict[str, Any]:
        project_id = req.project_id if req is not None else None
        _, root = await asyncio.to_thread(_resolve_project, project_id)
        res = await asyncio.to_thread(run_godot4_headless_check, root)
        return _scrub_abs_paths(res, root)

    return router
