from typing import Any, Callable, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..agent.runtime import planner_pool
from ..config import ConfigStore
from ..db import StudioDB
from ..engines.mcp_gateway import GameCraftMcpGateway


GameEngine = Literal["roblox", "web", "mini_wx", "mini_tt", "godot"]


class SessionCreateReq(BaseModel):
    expectedKind: GameEngine | None = None
    project_id: str | None = None
    title: str = "新对话"
    provider: str | None = None


class SessionUpdateReq(BaseModel):
    title: str | None = None
    provider: str | None = None
    gemini_web_url: str | None = None


def create_router(
    cfg_store: ConfigStore,
    store_db: StudioDB,
    orchestrator: Any,
    mcp_gateway: GameCraftMcpGateway,
    *,
    _decorate_snapshot: Callable,
    _decorate_pick: Callable,
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/sessions")
    async def list_sessions(project_id: str | None = None):
        return {"sessions": store_db.list_sessions(project_id)}

    @router.post("/api/sessions")
    async def create_session(req: SessionCreateReq):
        cfg = cfg_store.load()
        pid = req.project_id or cfg["activeProjectId"]
        if req.expectedKind is not None:
            active = next((p for p in cfg["projects"] if p.get("id") == pid), None)
            if not req.project_id or pid != cfg["activeProjectId"] or not active or (
                str(active.get("kind") or "roblox").strip().lower() != req.expectedKind
            ):
                raise HTTPException(status_code=409, detail="工程或引擎已切换，请重新选择。")
            if getattr(orchestrator, "running", None):
                raise HTTPException(status_code=409, detail="请等待当前任务结束。")
        provider = req.provider or cfg["engine"].get("provider") or "cli_agy"
        return store_db.create_session(pid, title=req.title, provider=provider)

    @router.patch("/api/sessions/{session_id}")
    async def update_session(session_id: str, req: SessionUpdateReq):
        updated = store_db.update_session(
            session_id,
            title=req.title,
            provider=req.provider,
            gemini_web_url=req.gemini_web_url,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Session not found")
        mcp_gateway.set_active_session(session_id)
        return updated

    @router.delete("/api/sessions/{session_id}")
    async def delete_session(session_id: str):
        await planner_pool.invalidate(session_id=session_id)
        store_db.delete_session(session_id)
        return {"ok": True}

    @router.get("/api/sessions/{session_id}/messages")
    async def list_messages(session_id: str):
        msgs = store_db.list_messages(session_id)
        snap_cache: dict[str, Any] = {}
        pick_cache: dict[str, Any] = {}
        for m in msgs:
            sid = m.get("snapshot_id")
            if sid:
                if sid not in snap_cache:
                    snap_cache[sid] = _decorate_snapshot(store_db.get_snapshot(sid))
                m["snapshot"] = snap_cache[sid]
            picks_out = []
            for pid in m.get("pick_ids") or []:
                if pid not in pick_cache:
                    pick_cache[pid] = _decorate_pick(store_db.get_pick(pid))
                if pick_cache[pid]:
                    picks_out.append(pick_cache[pid])
            m["picks"] = picks_out
        return {"messages": msgs}

    return router
