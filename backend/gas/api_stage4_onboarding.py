"""Stage 4B onboarding & diagnostics router: 8-dimension health checks and redacted ZIP export."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import Response
from pydantic import BaseModel

from .engines.diagnostics_bundle import (
    build_redacted_diagnostics_zip,
    collect_environment_health,
)


class DiagnosticsExportReq(BaseModel):
    project_id: str | None = None


def create_stage4_onboarding_router(cfg_store: Any, *, data_dir: Path) -> APIRouter:
    """Create the FastAPI router exposing Stage 4B environment health and redacted diagnostics export."""
    router = APIRouter()
    dd = Path(data_dir)

    @router.get("/api/stage4/health/environment")
    async def stage4_environment_health(
        project_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            collect_environment_health,
            cfg_store,
            dd,
            project_id=(project_id or None),
        )

    @router.post("/api/stage4/diagnostics/export")
    async def stage4_diagnostics_export(req: DiagnosticsExportReq | None = None) -> Response:
        pid = (req.project_id if req is not None else None) or None
        zip_bytes, _manifest = await asyncio.to_thread(
            build_redacted_diagnostics_zip,
            cfg_store,
            dd,
            project_id=pid,
        )
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        filename = f"gamecraft-diagnostics-{stamp}.zip"
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-GameCraft-Redacted": "true",
            },
        )

    return router
