"""GameCraft Phase 1 — Agent-Native Voice Control Plane (Backdoor Bus & Routes)."""
from __future__ import annotations

import asyncio, time, uuid
from typing import Any
from fastapi import FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect

from gas.engines.evolution_runner import EXECUTOR_PRIORITY
from gas.engines.evolution_watchdog import EvolutionWatchdog, IntentSpec, classify_change_risk
from gas.engines.local_fleet import LocalFleetManager
from gas.engines.voice_navigation import VOICE_MUTATING_WORKBENCH_ACTIONS


def _validate_control_ws(ws: WebSocket) -> tuple[bool, str]:
    try:
        from gas.config import validate_ws_connection
        port = None
        try:
            scope_server = ws.scope.get("server")
            if scope_server and len(scope_server) >= 2 and scope_server[1]:
                port = int(scope_server[1])
        except Exception:
            port = None
        return validate_ws_connection(ws, server_port=port)
    except ImportError:
        origin = (ws.headers.get("origin") or "").strip()
        if origin:
            from urllib.parse import urlparse
            parsed = urlparse(origin)
            if parsed.scheme not in ("http", "https") or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
                return False, "forbidden_origin"
        return True, "fallback_ok"


class ControlPlaneHub:
    def __init__(self, watchdog: EvolutionWatchdog, fleet: LocalFleetManager) -> None:
        self.watchdog = watchdog
        self.fleet = fleet
        self._clients: set[WebSocket] = set()
        self._pending_acks: dict[str, asyncio.Future] = {}
        self.ui_state: dict[str, Any] = {
            "connected": False, "updatedAt": None, "projectId": None,
            "activeView": "chat", "theme": "dark", "openPanels": [], "recentErrors": [],
        }
        self.command_history: list[dict[str, Any]] = []

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)
        self.ui_state["connected"] = True
        await ws.send_json({
            "type": "control_ready",
            "watchdog": self.watchdog.get_status(),
            "authorization": self.fleet.get_authorization(),
        })

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)
        self.ui_state["connected"] = len(self._clients) > 0

    def handle_client_message(self, msg: dict[str, Any]) -> None:
        mtype = msg.get("type")
        if mtype == "ui_state":
            state = msg.get("state") or {}
            if isinstance(state, dict):
                self.ui_state.update(state)
                self.ui_state["connected"] = True
                self.ui_state["updatedAt"] = time.time()
        elif mtype == "cmd_ack":
            cid = str(msg.get("commandId") or "")
            fut = self._pending_acks.pop(cid, None)
            if fut and not fut.done():
                fut.set_result(msg.get("result"))
        elif mtype == "ui_error":
            errs = list(self.ui_state.get("recentErrors") or [])
            errs.append({"at": time.time(), "message": str(msg.get("message") or "")[:500]})
            self.ui_state["recentErrors"] = errs[-10:]

    async def dispatch_command(
        self, action: str, payload: dict[str, Any] | None = None,
        wait_ack: bool = True, timeout: float = 5.0, source: str = "voice",
    ) -> dict[str, Any]:
        cmd_id = f"cmd_{uuid.uuid4().hex[:10]}"
        packet = {"type": "control_cmd", "commandId": cmd_id, "action": action, "payload": payload or {}, "source": source}
        self.command_history.append({"at": time.time(), "commandId": cmd_id, "action": action, "source": source})
        self.command_history = self.command_history[-50:]
        if not self._clients:
            return {"ok": False, "commandId": cmd_id, "error": "No frontend UI connected to /ws/control"}
        loop = asyncio.get_running_loop()
        fut: asyncio.Future | None = loop.create_future() if wait_ack else None
        if fut is not None:
            self._pending_acks[cmd_id] = fut
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_json(packet)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)
        if fut is None:
            return {"ok": True, "commandId": cmd_id, "dispatched": True}
        try:
            res = await asyncio.wait_for(fut, timeout=timeout)
            if not isinstance(res, dict) or res.get("ok") is not True:
                error = res.get("error") if isinstance(res, dict) else None
                return {"ok": False, "commandId": cmd_id, "result": res, "error": error or "UI did not confirm command"}
            return {"ok": True, "commandId": cmd_id, "result": res}
        except asyncio.TimeoutError:
            return {"ok": False, "commandId": cmd_id, "dispatched": True, "ackTimeout": True, "error": "UI ACK timeout"}
        finally:
            self._pending_acks.pop(cmd_id, None)

    def get_full_state(self, scan_fleet: bool = False) -> dict[str, Any]:
        return {
            "ui": self.ui_state,
            "watchdog": self.watchdog.get_status(),
            "fleet": self.fleet.discover(force=scan_fleet),
            "recentCommands": self.command_history[-15:],
        }


def _executor_id(payload: dict[str, Any]) -> str:
    # Only an omitted or empty string ID means "use the default".
    executor_id = payload.get("executorId", "")
    if not isinstance(executor_id, str):
        raise HTTPException(status_code=400, detail="executorId must be a string")
    return executor_id


def register_control_plane_routes(app: FastAPI, hub: ControlPlaneHub) -> None:
    @app.get("/api/control/state")
    async def api_control_state(scan_fleet: bool = False):
        return await asyncio.to_thread(hub.get_full_state, scan_fleet)

    @app.post("/api/control/command")
    async def api_control_command(payload: dict[str, Any]):
        action = str(payload.get("action") or "").strip()
        sub_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
        if action.startswith("agent.") or payload.get("source") == "editor_agent":
            raise HTTPException(status_code=403, detail="Reserved editor command")
        if not action:
            raise HTTPException(status_code=400, detail="Missing action")
        if action == "ui.workbench_action" and str(sub_payload.get("action") or "").strip() in VOICE_MUTATING_WORKBENCH_ACTIONS:
            raise HTTPException(
                status_code=403,
                detail="内容变更类工作台动作不能直接通过 /api/control/command 调用，请使用 gamecraft_voice_dispatch 或统一任务通道。",
            )
        return await hub.dispatch_command(
            action=action,
            payload=sub_payload,
            wait_ack=bool(payload.get("waitAck", True)),
            timeout=float(payload.get("timeout", 5.0)),
            source=str(payload.get("source") or "voice"),
        )

    @app.post("/api/control/heartbeat")
    async def api_control_heartbeat(payload: dict[str, Any] | None = None):
        if bool(getattr(app.state, "degraded_mode", False)):
            st = await asyncio.to_thread(hub.watchdog.get_status)
            return {"ok": False, "degradedMode": True, "skipped": True, **st}
        body = payload or {}
        info = body.get("clientInfo") if isinstance(body.get("clientInfo"), dict) else {}
        snapshot_id = str(body.get("snapshotId") or "")
        if not snapshot_id:
            return await asyncio.to_thread(hub.watchdog.get_status)
        runner = getattr(app.state, "evolution_runner", None)
        if runner:
            return await runner.confirm_frontend(snapshot_id, info)
        return await asyncio.to_thread(hub.watchdog.confirm_frontend, snapshot_id, info)

    @app.post("/api/control/fatal-error")
    async def api_control_fatal_error(payload: dict[str, Any]):
        error = str(payload.get("error") or "Unknown fatal error")
        stack = str(payload.get("stack") or "")
        snapshot_id = str(payload.get("snapshotId") or "")
        runner = getattr(app.state, "evolution_runner", None)
        if runner:
            return await runner.report_fatal_error(error, stack, snapshot_id)
        return await asyncio.to_thread(hub.watchdog.report_fatal_error, error, stack, snapshot_id)

    @app.websocket("/ws/control")
    async def ws_control_plane(ws: WebSocket):
        ok, reason = _validate_control_ws(ws)
        if not ok:
            await ws.close(code=1008, reason=reason)
            return
        await hub.connect(ws)
        try:
            while True:
                msg = await ws.receive_json()
                if isinstance(msg, dict):
                    hub.handle_client_message(msg)
        except WebSocketDisconnect:
            hub.disconnect(ws)
        except Exception:
            hub.disconnect(ws)

    @app.get("/api/evolution/status")
    async def api_evolution_status(limit: int = 30):
        st = await asyncio.to_thread(hub.watchdog.get_status)
        st["logs"] = await asyncio.to_thread(hub.watchdog.list_logs, limit=limit)
        return st

    @app.post("/api/evolution/classify")
    async def api_evolution_classify(payload: dict[str, Any]):
        files = payload.get("touchedFiles") if isinstance(payload.get("touchedFiles"), list) else []
        return classify_change_risk(files, str(payload.get("description") or ""))

    @app.post("/api/evolution/snapshot")
    async def api_evolution_snapshot(payload: dict[str, Any]):
        title = str(payload.get("title") or "").strip()
        files = payload.get("touchedFiles") if isinstance(payload.get("touchedFiles"), list) else []
        if not title:
            raise HTTPException(status_code=400, detail="Missing title")
        try:
            intent_raw = payload.get("intent")
            intent = intent_raw if isinstance(intent_raw, dict) else IntentSpec(goal=title, user_request=str(payload.get("userRequest") or ""))
            return hub.watchdog.create_snapshot(
                title=title, touched_files=files, intent=intent,
                tier=payload.get("tier"), executor=str(payload.get("executor") or "voice-control-plane"),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))

    @app.post("/api/evolution/rollback")
    async def api_evolution_rollback(payload: dict[str, Any]):
        snap_id = str(payload.get("snapshotId") or "").strip()
        if not snap_id:
            raise HTTPException(status_code=400, detail="Missing snapshotId")
        try:
            runner = getattr(app.state, "evolution_runner", None)
            reason = str(payload.get("reason") or "用户手动撤回")
            if runner:
                return await runner.undo_last(reason=reason, snapshot_id=snap_id)
            return await asyncio.to_thread(hub.watchdog.rollback, snap_id, reason=reason)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/evolution/recovery/ack")
    async def api_evolution_recovery_ack():
        hub.watchdog.clear_recovery_report()
        return {"ok": True}

    @app.get("/api/fleet/discover")
    async def api_fleet_discover(force: bool = False):
        return await asyncio.to_thread(hub.fleet.discover, force=force)

    @app.post("/api/fleet/authorize")
    async def api_fleet_authorize(payload: dict[str, Any]):
        if "authorized" in payload and not isinstance(payload["authorized"], bool):
            raise HTTPException(status_code=400, detail="authorized must be a boolean")
        allowed = payload.get("allowedExecutors")
        if "allowedExecutors" in payload and (
            not isinstance(allowed, list) or any(eid not in EXECUTOR_PRIORITY for eid in allowed)
        ):
            raise HTTPException(status_code=400, detail="allowedExecutors must list supported executor IDs")
        return hub.fleet.update_authorization(
            authorized=payload.get("authorized"),
            policy=payload.get("policy"),
            allowed_executors=allowed,
        )


    @app.get("/api/evolution/proposals")
    async def api_evolution_proposals(limit: int = 20):
        runner = getattr(app.state, "evolution_runner", None)
        return {"proposals": runner.list_proposals(limit=limit) if runner else []}

    @app.post("/api/evolution/propose")
    async def api_evolution_propose(payload: dict[str, Any]):
        runner = getattr(app.state, "evolution_runner", None)
        if not runner:
            raise HTTPException(status_code=503, detail="EvolutionRunner not initialized")
        return await runner.propose(
            request=str(payload.get("request") or ""),
            touched_files=payload.get("touchedFiles") if isinstance(payload.get("touchedFiles"), list) else [],
            title=str(payload.get("title") or ""),
            executor_id=_executor_id(payload),
            source=str(payload.get("source") or "voice"),
            auto_execute_if_allowed=bool(payload.get("autoExecuteIfAllowed", True)),
        )

    @app.post("/api/evolution/proposals/{proposal_id}/confirm")
    async def api_evolution_confirm(proposal_id: str, payload: dict[str, Any] | None = None):
        runner = getattr(app.state, "evolution_runner", None)
        if not runner:
            raise HTTPException(status_code=503, detail="EvolutionRunner not initialized")
        body = payload or {}
        return await runner.confirm(
            proposal_id=proposal_id,
            executor_id=_executor_id(body),
            wait=bool(body.get("wait", False)),
        )

    @app.post("/api/evolution/proposals/{proposal_id}/cancel")
    async def api_evolution_cancel(proposal_id: str):
        runner = getattr(app.state, "evolution_runner", None)
        if not runner:
            raise HTTPException(status_code=503, detail="EvolutionRunner not initialized")
        return runner.cancel(proposal_id)

    @app.post("/api/evolution/undo")
    async def api_evolution_undo(payload: dict[str, Any] | None = None):
        runner = getattr(app.state, "evolution_runner", None)
        if not runner:
            raise HTTPException(status_code=503, detail="EvolutionRunner not initialized")
        body = payload or {}
        return await runner.undo_last(reason=str(body.get("reason") or "用户一键撤回"))


    @app.get("/api/evolution/overlays")
    async def api_evolution_overlays():
        mgr = getattr(app.state, "overlay_manager", None)
        return {"overlays": mgr.list_overlays() if mgr else []}

    @app.post("/api/evolution/overlays")
    async def api_evolution_save_overlay(payload: dict[str, Any]):
        mgr = getattr(app.state, "overlay_manager", None)
        if not mgr:
            raise HTTPException(status_code=503, detail="OverlayManager not initialized")
        try:
            entry = mgr.save_overlay(
                overlay_id=str(payload.get("id") or ""), kind=str(payload.get("kind") or "css"),
                content=str(payload.get("content") or ""), title=str(payload.get("title") or ""),
                enabled=bool(payload.get("enabled", True)),
                intent=payload.get("intent") if isinstance(payload.get("intent"), dict) else None,
            )
            if entry.get("kind") == "css":
                await hub.dispatch_command("ui.reload_overlays", {}, wait_ack=False, source="evolution")
            return {"ok": True, "overlay": entry}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/evolution/overlays/{overlay_id}/toggle")
    async def api_evolution_toggle_overlay(overlay_id: str, payload: dict[str, Any]):
        mgr = getattr(app.state, "overlay_manager", None)
        if not mgr:
            raise HTTPException(status_code=503, detail="OverlayManager not initialized")
        try:
            entry = mgr.toggle_overlay(overlay_id, bool(payload.get("enabled", True)))
            await hub.dispatch_command("ui.reload_overlays", {}, wait_ack=False, source="evolution")
            return {"ok": True, "overlay": entry}
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc))


    @app.delete("/api/evolution/overlays/{overlay_id}")
    async def api_evolution_delete_overlay(overlay_id: str):
        mgr = getattr(app.state, "overlay_manager", None)
        if not mgr:
            raise HTTPException(status_code=503, detail="OverlayManager not initialized")
        try:
            res = mgr.delete_overlay(overlay_id)
            await hub.dispatch_command("ui.reload_overlays", {}, wait_ack=False, source="evolution")
            return res
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.get("/api/evolution/overlays/combined.css")
    async def api_evolution_combined_css():
        mgr = getattr(app.state, "overlay_manager", None)
        css = mgr.get_combined_css() if mgr else ""
        return Response(content=css, media_type="text/css", headers={"Cache-Control": "no-store"})

    @app.post("/api/evolution/base/plan")
    async def api_evolution_base_plan(payload: dict[str, Any]):
        upg = getattr(app.state, "base_upgrader", None)
        if not upg:
            raise HTTPException(status_code=503, detail="BaseUpgrader not initialized")
        return upg.plan_upgrade(str(payload.get("targetRef") or "github/main"))

    @app.post("/api/evolution/base/upgrade")
    async def api_evolution_base_upgrade(payload: dict[str, Any]):
        upg = getattr(app.state, "base_upgrader", None)
        if not upg:
            raise HTTPException(status_code=503, detail="BaseUpgrader not initialized")
        return await asyncio.to_thread(
            upg.upgrade_base,
            str(payload.get("targetRef") or "github/main"),
            bool(payload.get("autoResolveConflicts", True)),
        )
