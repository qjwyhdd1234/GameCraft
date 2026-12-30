from typing import Any, Callable

from fastapi import APIRouter

from ..engines.multi_engine_adapter import MultiEngineCommandRouter, check_engine_capability
from .errors import JSONResponse


def create_router(multi_engine_router: MultiEngineCommandRouter, _safe_studio_call: Callable) -> APIRouter:
    router = APIRouter()

    @router.get("/api/multi-engine/capabilities")
    async def api_multi_engine_capabilities():
        return await multi_engine_router.probe_adapters()

    @router.get("/api/multi-engine/probe")
    async def api_multi_engine_probe():
        return await multi_engine_router.probe_adapters()

    @router.post("/api/multi-engine/check")
    async def api_multi_engine_check(payload: dict[str, Any]):
        return check_engine_capability(
            str(payload.get("engine") or "godot"),
            str(payload.get("operation") or ""),
        )

    @router.post("/api/multi-engine/godot/fixture")
    async def api_multi_engine_godot_fixture():
        path = multi_engine_router.reset_godot_fixture()
        return {"ok": True, "engine": "godot", "scenePath": str(path), "objects": multi_engine_router.godot.list_objects()}

    async def _list_me_scene(eng_id: str):
        return {"ok": True, "engine": eng_id, "objects": await multi_engine_router.list_scene_objects(eng_id)}

    @router.get("/api/multi-engine/scene/{engine_id}")
    async def api_multi_engine_scene(engine_id: str):
        return await _safe_studio_call(_list_me_scene(engine_id))

    return router


def create_execute_endpoint(multi_engine_router: MultiEngineCommandRouter, _safe_studio_call: Callable) -> Callable:
    async def api_multi_engine_execute(payload: dict[str, Any]):
        action = str(payload.get("action") or "").strip().lower()
        raw_utterance = payload.get("utterance")
        if action == "execute_spoken" or (raw_utterance is not None and str(raw_utterance).strip() != ""):
            return JSONResponse(
                status_code=410,
                content={
                    "ok": False,
                    "error": "AI_NATIVE_STRUCTURED_ONLY",
                    "code": "AI_NATIVE_STRUCTURED_ONLY",
                    "structuredRequired": True,
                    "message": "POST /api/multi-engine/execute no longer accepts natural-language utterance or execute_spoken. Pass structured action (select, move, undo) with explicit objectId, delta, and expectedPosition.",
                },
            )
        if action not in ("select", "move", "undo"):
            return JSONResponse(
                status_code=400,
                content={
                    "ok": False,
                    "error": "AI_NATIVE_STRUCTURED_ONLY",
                    "code": "AI_NATIVE_STRUCTURED_ONLY",
                    "structuredRequired": True,
                    "message": "Structured action (select, move, undo) is required.",
                },
            )
        nested = payload.get("args") if isinstance(payload.get("args"), dict) else {}
        return await _safe_studio_call(
            multi_engine_router.execute_structured_command(
                engine_id=str(payload.get("engine") or payload.get("engineId") or "godot"),
                action=action,
                object_id=str(payload.get("objectId") or payload.get("object_id") or nested.get("objectId") or nested.get("object_id") or ""),
                delta=payload.get("delta") if "delta" in payload else nested.get("delta"),
                expected_position=payload.get("expectedPosition") if "expectedPosition" in payload else (payload.get("expected_position") if "expected_position" in payload else (nested.get("expectedPosition") if "expectedPosition" in nested else nested.get("expected_position"))),
                expected_version=payload.get("expectedVersion") or payload.get("expected_version") or nested.get("expectedVersion") or nested.get("expected_version"),
                session_id=str(payload.get("sessionId") or payload.get("session_id") or "default"),
                force_undo=bool(payload.get("forceUndo", payload.get("force_undo", False))),
                operation=payload.get("operation") or nested.get("operation"),
                reason=str(payload.get("reason") or nested.get("reason") or ""),
            )
        )

    return api_multi_engine_execute
