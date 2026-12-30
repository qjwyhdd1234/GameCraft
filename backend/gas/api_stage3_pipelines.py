"""Stage 3B pipelines router: Mini-Game 4MB package budget audit and export + post-export audit."""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .engines.portable2d.budget_audit import audit_minigame_package
from .engines.portable2d.contracts import export_minigame_project

_VALID_PLATFORMS: frozenset[str] = frozenset({"mini_wx", "mini_tt"})
_WIN_ABS_RE = re.compile(r"[A-Za-z]:[\\/][^\s\"'`,;)]*")
_UNIX_ABS_RE = re.compile(
    r"(?<!\w)/(?:Users|home|private|var|tmp|opt|Volumes|mnt|root|Applications|Library)/[^\s\"'`,;)]*"
)


class MinigameExportReq(BaseModel):
    project_id: str | None = None
    platform: str | None = None


def _relativize_or_scrub_str(value: str, project_root: Path) -> str:
    if not value:
        return value
    # Exact path string pointing inside project_root -> relative POSIX path
    if value.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", value):
        try:
            rel = Path(value).resolve().relative_to(project_root).as_posix()
            return rel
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


def create_stage3_pipelines_router(cfg_store: Any) -> APIRouter:
    """Create the FastAPI router exposing Stage 3B mini-game budget audit and export pipelines."""
    router = APIRouter()

    def _resolve_project(project_id: str | None) -> tuple[dict[str, Any], Path]:
        proj = cfg_store.get_project(project_id or None)
        if not proj:
            raise HTTPException(status_code=404, detail=f"Project not found: {project_id or ''}")
        pid = str(proj.get("id") or "").strip()
        raw_root = str(proj.get("root") or "").strip()
        if not pid or not raw_root:
            raise HTTPException(status_code=404, detail="Project is missing id or root path.")
        return proj, Path(raw_root).resolve()

    def _resolve_platform(proj: dict[str, Any], explicit_platform: str | None) -> str:
        if explicit_platform is not None and str(explicit_platform).strip():
            plat = str(explicit_platform).strip().lower()
            if plat not in _VALID_PLATFORMS:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unsupported mini-game platform: {explicit_platform}. Expected 'mini_wx' or 'mini_tt'.",
                )
            return plat
        proj_kind = str(proj.get("kind") or "").strip().lower()
        if proj_kind in _VALID_PLATFORMS:
            return proj_kind
        return "mini_wx"

    @router.get("/api/stage3/minigame/audit")
    async def stage3_minigame_audit(
        project_id: str | None = Query(default=None),
        platform: str | None = Query(default=None),
        export_dir: str | None = Query(default=None),
    ) -> Any:
        proj, root = await asyncio.to_thread(_resolve_project, project_id)
        plat = _resolve_platform(proj, platform)
        result = await asyncio.to_thread(audit_minigame_package, root, plat, export_dir=export_dir)
        scrubbed = _scrub_abs_paths(result, root)
        if not result.get("ok"):
            return JSONResponse(status_code=400, content=scrubbed)
        return scrubbed

    @router.post("/api/stage3/minigame/export")
    async def stage3_minigame_export(req: MinigameExportReq) -> dict[str, Any]:
        proj, root = await asyncio.to_thread(_resolve_project, req.project_id)
        plat = _resolve_platform(proj, req.platform)
        pid = str(proj.get("id") or root.name)

        export_res = await asyncio.to_thread(export_minigame_project, root, platform=plat, project_id=pid)
        export_rel: str | None = None
        if export_res.get("ok") and export_res.get("exportDir"):
            try:
                export_rel = Path(str(export_res["exportDir"])).resolve().relative_to(root).as_posix()
            except (OSError, ValueError):
                export_rel = None

        audit_res = await asyncio.to_thread(audit_minigame_package, root, plat, export_dir=export_rel)
        scrubbed_export = _scrub_abs_paths(export_res, root)
        scrubbed_audit = _scrub_abs_paths(audit_res, root)

        if export_res.get("ok"):
            return {
                "ok": True,
                "export": scrubbed_export,
                "audit": scrubbed_audit,
            }

        blockers = list(
            scrubbed_export.get("blockers")
            or (scrubbed_audit.get("compatibility") or {}).get("blockers")
            or []
        )
        return {
            "ok": False,
            "code": str(scrubbed_export.get("code") or "EXPORT_FAILED"),
            "error": str(scrubbed_export.get("error") or "Mini-game export failed."),
            "blockers": blockers,
            "audit": scrubbed_audit,
        }

    return router
