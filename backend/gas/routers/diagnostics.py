from fastapi import APIRouter, Query

from ..agent.diagnostics import (
    get_diagnostic_for_message,
    list_recent_diagnostics,
    load_latest_diagnostic,
)


def create_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/diagnostics/latest")
    async def diagnostics_latest():
        return load_latest_diagnostic()

    @router.get("/api/diagnostics/turns")
    async def diagnostics_turns(limit: int = Query(default=20, ge=1, le=100)):
        latest_meta = load_latest_diagnostic()
        return {
            "ok": True,
            "reportPath": latest_meta["reportPath"],
            "jsonlPath": latest_meta["jsonlPath"],
            "turns": list_recent_diagnostics(limit=limit),
        }

    @router.get("/api/diagnostics/message/{message_id}")
    async def diagnostics_for_message(message_id: str):
        found = get_diagnostic_for_message(message_id)
        if not found:
            return {"ok": True, "found": False, "record": None, "reportMarkdown": ""}
        return {"ok": True, "found": True, **found}

    return router
