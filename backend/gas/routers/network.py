from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..config import ConfigStore
from ..engines.clash_ctl import ClashControllerClient
from ..engines.proxy import resolve_proxy_settings


class ProxySelectReq(BaseModel):
    group: str
    node: str


class ProxyDelayReq(BaseModel):
    group: str = ""
    nodes: list[str] | None = None
    timeout_ms: int = Field(default=3500, ge=500, le=10000)


def create_router(cfg_store: ConfigStore) -> APIRouter:
    router = APIRouter()

    @router.get("/api/network/proxy")
    async def network_proxy_status():
        cfg = cfg_store.load()
        net = cfg.get("network") or {}
        st = resolve_proxy_settings(net)
        ctl = ClashControllerClient(net)
        summary = await ctl.list_selector_groups(preferred_group=str(net.get("clashGroup") or ""))
        return {
            "ok": True,
            **cfg_store.mask_for_ui(st),
            "controllerConnected": bool(summary.get("connected")),
            "activeGroup": summary.get("activeGroup") or "",
            "activeNode": summary.get("activeNode") or "",
            "activeDelayMs": summary.get("activeDelayMs") or 0,
        }

    @router.get("/api/network/proxy/nodes")
    async def network_proxy_nodes():
        cfg = cfg_store.load()
        net = cfg.get("network") or {}
        ctl = ClashControllerClient(net)
        res = await ctl.list_selector_groups(preferred_group=str(net.get("clashGroup") or ""))
        return {"ok": True, **res}

    @router.post("/api/network/proxy/select")
    async def network_proxy_select(req: ProxySelectReq):
        cfg = cfg_store.load()
        net = cfg.get("network") or {}
        ctl = ClashControllerClient(net)
        res = await ctl.select_node(req.group, req.node)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error") or "切换代理节点失败")
        cfg_store.update({"network": {"clashGroup": req.group}})
        return res

    @router.post("/api/network/proxy/test-delay")
    async def network_proxy_test_delay(req: ProxyDelayReq):
        cfg = cfg_store.load()
        net = cfg.get("network") or {}
        ctl = ClashControllerClient(net)
        return await ctl.test_group_delays(req.group, nodes=req.nodes, timeout_ms=req.timeout_ms)

    return router
