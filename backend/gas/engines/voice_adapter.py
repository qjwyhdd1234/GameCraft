"""Voice navigation, user approval and delivery of background Agent receipts."""

from __future__ import annotations

import asyncio
import base64
from collections import deque
import json
from pathlib import Path
import sys
import time
from typing import Any, Awaitable, Callable
import uuid

from ..agent.editor_tasks import EDITORS, read_stage
from .voice_navigation import (
    VOICE_PURE_VIEW_ACTIONS,
    VOICE_UI_ACTIONS,
    match_editor_prefix,
    match_navigation,
)
from .intent_resolution import resolve_intent
from ..config import APP_DATA_DIR, ConfigStore
from ..db import StudioDB
from .scene_transaction import SceneTransactionManager
from .live_tuning import READ_LIGHTING_LUAU, compress_quick_frame_to_data_url, scan_project_configs
from .op_registry import OperationCancelledError, get_op_registry
from .studio_bridge import StudioBridge
from .voice_intent_engine import sanitize_spoken_summary

BroadcastFn = Callable[[dict[str, Any]], Awaitable[None]]

CLIENT_HEARTBEAT_TTL_SEC = 90.0
VALID_POLICIES = ("copilot_safe", "copilot_auto", "strict_ask")


CREATIVE_TOOLS = {
    "gamecraft_voice_dispatch", "gamecraft_voice_tune_live",
    "gamecraft_voice_explore_intent", "gamecraft_voice_refine_or_commit",
}

VOICE_MCP_INSTRUCTIONS = (
    "你只负责界面导航、查看状态和转达请求。打开建模编辑器使用 ui.toggle_panel，panel=creator_workbench，tab=workbench。"
    "所有编辑、建模、写代码和内容生成必须调用 gamecraft_voice_dispatch，instruction 保留用户原话，禁止代写代码或构造部件参数。"
    "组合指令、方案选择、撤销和跨编辑器转交都只派发一次完整原话，导航由适配器处理。禁止代替用户确认。只按回执说明待确认、执行中、失败或完成。"
)

VOICE_MCP_TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "gamecraft_voice_observe",
        "description": "Fast situational snapshot of active project, Studio status, running jobs, open proposals, pending approvals, current lighting and top tunable configs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "detail": {"type": "string", "enum": ["compact", "full"], "default": "compact"},
                "include_snapshot": {"type": "boolean", "default": False, "description": "Attach latest 768px Studio JPEG image block."},
                "client_name": {"type": "string", "description": "Optional caller name (e.g. Freefall, Opensky, Skydive)."},
            },
        },
    },
    {
        "name": "gamecraft_voice_dispatch",
        "description": "Forward the complete original utterance once, including constraints, proposals and navigation. Poll for the actual outcome.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "instruction": {"type": "string", "description": "Verbatim user instruction."},
                "client_name": {"type": "string"},
            },
            "required": ["instruction"],
        },
    },
    {
        "name": "gamecraft_voice_direct_view",
        "description": "Direct GameCraft's UI & live 3D Studio camera without mouse clicking: toggle live 3D stream or zen mode, orbit/zoom/pan/turntable camera, locate any building/part across the map (e.g. '酒馆里的吧台'), or auto-focus an anatomical/structural sub-region of the current model (e.g. '腿部细节', '头部', '背面').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pane": {"type": "string", "enum": ["spatial", "canvas"]},
                "live_stream": {"type": "boolean", "description": "Turn real-time 30-60 FPS Studio 3D viewport stream on/off."},
                "zen_mode": {"type": "boolean", "description": "Toggle full-screen pure 3D canvas zen mode (hides chat sidebar)."},
                "camera_action": {
                    "type": "string",
                    "enum": ["orbit", "zoom", "pan", "preset", "focus_selected", "turntable_start", "turntable_stop"],
                    "description": "Live Studio camera movement.",
                },
                "yaw_deg": {"type": "number", "description": "Horizontal orbit angle in degrees (+right, -left) or turntable deg/sec."},
                "pitch_deg": {"type": "number", "description": "Vertical orbit angle in degrees (+up, -down)."},
                "delta": {"type": "number", "description": "Zoom distance in studs (+closer, -farther)."},
                "camera_preset": {"type": "string", "description": "hero_34, overview_45, top_down, front, back, side_left, side_right, closeup, first_person, reset."},
                "turntable": {"type": "boolean", "description": "Start/stop smooth 360-degree turntable showcase around focused object."},
                "locate_query": {"type": "string", "description": "Semantic search across the whole map to fly camera smoothly to a building/part (e.g. '酒馆二楼的吧台', '喷泉')."},
                "focus_region": {"type": "string", "description": "Anatomical/structural sub-region of current or located model to focus (e.g. '腿部细节', '头部', '底座', '背面')."},
                "candidate_index": {"type": "integer", "description": "1, 2, or 3 to jump to a numbered disambiguation candidate."},
                "segment_action": {"type": "string", "enum": ["select", "expand", "shrink", "merge", "exclude", "clear"], "description": "Voice-driven fluorescent contour selection on live 3D viewport via local MobileSAM."},
                "merge_indices": {"type": "array", "items": {"type": "integer"}, "description": "Candidate numbers to merge into one locked selection, e.g. [1, 2]."},
                "bookmark_action": {"type": "string", "enum": ["save", "goto", "list", "delete"]},
                "bookmark_slot": {"type": "integer"},
                "bookmark_label": {"type": "string"},
                "focus_previous": {"type": "boolean", "description": "Fly back to the previously focused object ('刚才那个 / 回到上一个')."},
                "capture_preset": {"type": "string", "description": "Optional camera preset to capture fresh snapshot: current, hero_34, overview_45, closeup."},
                "focus_proposal_id": {"type": "string"},
                "focus_snapshot_id": {"type": "string"},
                "show_compare": {"type": "boolean"},
                "highlight_label": {"type": "string"},
                "client_name": {"type": "string"},
            },
        },
    },
    {
        "name": "gamecraft_voice_steer_or_stop",
        "description": "Mid-turn live steer, hard emergency stop, request undo via the Agent, or voice approve/reject of a pending confirmation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["steer", "stop", "undo", "approve", "reject"]},
                "message": {"type": "string", "description": "Steering instruction when action='steer'."},
                "approval_id": {"type": "string", "description": "Optional approval ID (defaults to latest pending)."},
                "client_name": {"type": "string"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "gamecraft_voice_request_human",
        "description": "Hand off precision action to human (e.g. contour pick, fine slider tweak, option click) and wait for completion receipt.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["pick_contour", "pick_option", "fine_tune", "confirm_action"], "default": "pick_contour"},
                "prompt": {"type": "string", "description": "Short guidance displayed on GameCraft Dynamic Island."},
                "target_pane": {"type": "string", "enum": ["spatial", "canvas"], "default": "spatial"},
                "client_name": {"type": "string"},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "gamecraft_voice_poll_status",
        "description": "Pull new events since `cursor` (job progress, user canvas clicks, human action receipts) with optional short long-poll up to 4000ms.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cursor": {"type": "integer", "default": 0},
                "wait_ms": {"type": "integer", "default": 0, "description": "0..4000 ms long-poll timeout."},
                "client_name": {"type": "string"},
            },
        },
    },
    {
        "name": "gamecraft_voice_control_ui",
        "description": "Inspect or navigate the UI only. For all edits use gamecraft_voice_dispatch.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": sorted(VOICE_UI_ACTIONS),
                    "description": "Control action to execute on the GameCraft app.",
                },
                "payload": {"type": "object", "description": "ui.toggle_panel: panel=creator_workbench, open=true, tab=map/workbench/entity/vfx. ui.workbench_action: action=" + ",".join(sorted(VOICE_PURE_VIEW_ACTIONS))},
            },
            "required": ["action"],
        },
    },
]


ENGINE_NEUTRAL_TOOLS = CREATIVE_TOOLS | {
    "gamecraft_voice_observe", "gamecraft_voice_poll_status", "gamecraft_voice_request_human",
    "gamecraft_voice_control_ui", "gamecraft_voice_steer_or_stop",
}


class VoiceAdapterEngine:
    """Central coordinator for external and built-in voice control inside GameCraft."""

    def __init__(
        self,
        *,
        db: StudioDB,
        config_store: ConfigStore,
        studio_bridge: StudioBridge,
        orchestrator: Any,
        broadcast: BroadcastFn,
        get_mcp_info: Callable[[], dict[str, Any]] | None = None,
        get_active_session: Callable[[], str] | None = None,
        viewport_stream: Any = None,
    ) -> None:
        self.db = db
        self.config_store = config_store
        self.studio_bridge = studio_bridge
        self.orchestrator = orchestrator
        self._broadcast = broadcast
        self._get_mcp_info = get_mcp_info
        self._get_active_session = get_active_session
        self.viewport_stream = viewport_stream
        self.control_plane: Any = None
        self.evolution_runner: Any = None

        self._clients: dict[str, dict[str, Any]] = {}
        self._ws_subscribers: set[Any] = set()
        self._proposals: dict[str, dict[str, Any]] = {}
        self._active_proposal_id: str = ""
        self.map_editor = None
        self.m4_builder: Any = None
        self._checkpoint_context = None
        self._approvals: dict[str, dict[str, Any]] = {}
        self._human_actions: dict[str, dict[str, Any]] = {}
        self._jobs: dict[str, dict[str, Any]] = {}
        self._job_tasks: dict[str, asyncio.Task[Any]] = {}
        self._submit_lock = asyncio.Lock()
        self._stop_epoch = 0
        self._requests: dict[tuple[str, str], dict[str, Any]] = {}
        self._recent_calls: deque[dict[str, Any]] = deque(maxlen=24)
        self._handoff_turns: deque[dict[str, Any]] = deque(maxlen=16)
        self._onboarding_state: dict[str, Any] = {"active": False, "step": "", "hostedByExternal": False, "suggestedScript": "", "availableActions": []}

        self._scene_tx: SceneTransactionManager | None = SceneTransactionManager(APP_DATA_DIR)
        self._last_auto_checkpoint_id = ""


        # Event ring buffer for cursor-based polling + WS push
        self._event_cursor: int = 0
        self._events: deque[dict[str, Any]] = deque(maxlen=120)
        self._event_cond = asyncio.Condition()

    # ------------------------------------------------------------------
    # Settings & Policy
    # ------------------------------------------------------------------
    def _get_scene_tx(self) -> SceneTransactionManager:
        mgr = getattr(self, "_scene_tx", None)
        if mgr is None:
            mgr = SceneTransactionManager(APP_DATA_DIR)
            self._scene_tx = mgr
        mgr.context = self._scene_context
        return mgr

    def _scene_context(self):
        project, session = self._active_project_and_session()
        return [str(project["id"]), str(session)]

    def _visible_context(self):
        # Reading the status must not create a chat when switching projects.
        project = self.config_store.get_project(None)
        pid = str(project["id"])
        sid = self._get_active_session() if self._get_active_session else ""
        if not sid:
            sessions = self.db.list_sessions(pid, limit=1)
            sid = sessions[0]["id"] if sessions else ""
        return [pid, str(sid)]

    def _voice_cfg(self) -> dict[str, Any]:
        if getattr(self, 'config_store', None) is None: return {}
        cfg = self.config_store.load()
        vc = cfg.get("voiceAgent") if isinstance(cfg, dict) else None
        return dict(vc) if isinstance(vc, dict) else {}

    def get_policy(self) -> str:
        pol = str(self._voice_cfg().get("policy") or "copilot_safe").strip()
        return pol if pol in VALID_POLICIES else "copilot_safe"

    async def set_policy(self, policy: str) -> dict[str, Any]:
        pol = str(policy or "").strip()
        if pol not in VALID_POLICIES:
            raise ValueError(f"Unsupported voice safety policy: {pol}")
        self.config_store.update({"voiceAgent": {"policy": pol}})
        st = self.status()
        await self._emit_ui({"type": "voice_status", "voice": st})
        await self._push_voice_event("policy_changed", {"policy": pol})
        return st

    def _active_project_and_session(self) -> tuple[dict[str, Any], str]:
        proj = self.config_store.get_project(None)
        pid = str(proj["id"])
        sid = self._get_active_session() if self._get_active_session else ""
        current = self.db.get_session(sid) if sid else None
        if not current or str(current.get("project_id", current.get("projectId", pid))) != pid:
            slist = self.db.list_sessions(pid, limit=1)
            if slist:
                sid = str(slist[0]["id"])
            else:
                sess = self.db.create_session(pid, title="语音共驾会话")
                sid = str(sess["id"])
        return proj, sid

    # ------------------------------------------------------------------
    # Client Heartbeat & External-Voice Mutual Exclusion
    # ------------------------------------------------------------------
    def _prune_stale_clients(self) -> None:
        now = time.time()
        stale = [
            cid
            for cid, c in self._clients.items()
            if not c.get("wsConnected") and (now - float(c.get("lastSeen") or 0)) > CLIENT_HEARTBEAT_TTL_SEC
        ]
        for cid in stale:
            self._clients.pop(cid, None)

    def touch_client(
        self,
        *,
        client_name: str = "External Voice",
        transport: str = "mcp",
        client_id: str = "",
        ws_connected: bool | None = None,
        builtin: bool = False,
    ) -> dict[str, Any]:
        self._prune_stale_clients()
        clean_name = (client_name or "External Voice").strip()[:40]
        cid = (client_id or f"{transport}:{clean_name.lower()}").strip()[:64]
        now = time.time()
        rec = self._clients.get(cid)
        if rec is None:
            rec = {
                "id": cid,
                "name": clean_name,
                "transport": transport,
                "builtin": bool(builtin),
                "connectedAt": int(now),
                "lastSeen": now,
                "callCount": 0,
                "lastTool": "",
                "lastLatencyMs": 0,
                "wsConnected": bool(ws_connected),
            }
            self._clients[cid] = rec
        else:
            rec["name"] = clean_name
            rec["lastSeen"] = now
            if ws_connected is not None:
                rec["wsConnected"] = bool(ws_connected)
        return rec

    async def disconnect_client(self, client_id: str = "") -> dict[str, Any]:
        if client_id:
            self._clients.pop(client_id, None)
        else:
            self._clients.clear()
        await self._push_voice_event("user_took_over", {"reason": "user_disconnected"})
        st = self.status()
        await self._emit_ui({"type": "voice_status", "voice": st})
        return st

    def update_onboarding_state(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            return dict(getattr(self, '_onboarding_state', {}))
        self._onboarding_state = {
            "active": bool(patch.get("active", False)),
            "step": str(patch.get("step") or ""),
            "hostedByExternal": bool(patch.get("hostedByExternal", False)),
            "suggestedScript": str(patch.get("suggestedScript") or "")[:360],
            "availableActions": list(patch.get("availableActions") or []),
            "updatedAt": int(time.time()),
        }
        return dict(getattr(self, '_onboarding_state', {}))

    def get_onboarding_state(self) -> dict[str, Any]:
        return dict(getattr(self, '_onboarding_state', {}))

    def record_handoff_turn(self, *, agent: str, role: str, text: str) -> None:
        clean = " ".join((text or "").strip().split())[:220]
        if not clean:
            return
        self._handoff_turns.append({
            "at": int(time.time()),
            "agent": (agent or "builtin").strip()[:48],
            "role": (role or "assistant").strip()[:16],
            "text": clean,
        })

    def build_handoff_packet(self, *, for_agent: str = "") -> dict[str, Any]:
        proj, _ = self._active_project_and_session()
        turns = list(getattr(self, '_handoff_turns', []))[-8:]
        active_jobs = [
            {"id": jid, "goal": str(j.get("title") or "")[:80], "status": j.get("status")}
            for jid, j in getattr(self, '_jobs', {}).items() if j.get("status") in ("queued", "running")
        ]
        pending_approvals = [
            {"id": aid, "summary": str(a.get("detail") or "")[:80]}
            for aid, a in getattr(self, '_approvals', {}).items() if a.get("status") == "pending"
        ]
        lines = []
        if turns:
            lines.append("最近语音对话交接：" + " | ".join(f"[{t['agent']}/{t['role']}] {t['text']}" for t in turns[-5:]))
        if active_jobs:
            lines.append("进行中任务：" + "；".join(j["goal"] for j in active_jobs[:3]))
        if pending_approvals:
            lines.append("待确认操作：" + "；".join(a["summary"] for a in pending_approvals[:2]))
        return {
            "activeProject": proj.get("name") or proj.get("id") or "",
            "forAgent": for_agent,
            "recentTurns": turns,
            "activeJobs": active_jobs,
            "pendingApprovals": pending_approvals,
            "summaryText": "\n".join(lines),
        }

    def external_voice_active(self) -> bool:
        """True when an external voice agent is connected — signals built-in mic to auto-yield."""
        self._prune_stale_clients()
        return any(not c.get("builtin") for c in self._clients.values())

    def register_ws(self, ws: Any, client_name: str = "Voice WS") -> str:
        self._ws_subscribers.add(ws)
        cid = f"ws:{uuid.uuid4().hex[:8]}"
        self.touch_client(client_name=client_name, transport="ws", client_id=cid, ws_connected=True)
        return cid

    async def unregister_ws(self, ws: Any, client_id: str) -> None:
        self._ws_subscribers.discard(ws)
        rec = self._clients.get(client_id)
        if rec:
            rec["wsConnected"] = False
            self._clients.pop(client_id, None)
        await self._emit_ui({"type": "voice_status", "voice": self.status()})

    # ------------------------------------------------------------------
    # Event Bus Helpers (Frontend /ws/events + Voice /ws/voice-agent + Ring Buffer)
    # ------------------------------------------------------------------
    async def _emit_ui(self, event: dict[str, Any]) -> None:
        try:
            await self._broadcast(event)
        except Exception:
            pass

    async def _push_voice_event(self, kind: str, payload: dict[str, Any]) -> int:
        async with self._event_cond:
            self._event_cursor += 1
            ev = {
                "cursor": self._event_cursor,
                "type": kind,
                "at": int(time.time()),
                **payload,
            }
            self._events.append(ev)
            self._event_cond.notify_all()

        # Fan-out to connected realtime voice WebSockets
        dead: list[Any] = []
        for ws in list(self._ws_subscribers):
            try:
                await ws.send_json(ev)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._ws_subscribers.discard(ws)
        return self._event_cursor

    def status(self) -> dict[str, Any]:
        self._prune_stale_clients()
        clients = sorted(
            [
                {
                    "id": c["id"],
                    "name": c["name"],
                    "transport": c["transport"],
                    "builtin": bool(c.get("builtin")),
                    "connectedAt": c["connectedAt"],
                    "lastSeen": int(c["lastSeen"]),
                    "callCount": c["callCount"],
                    "lastTool": c["lastTool"],
                    "lastLatencyMs": c["lastLatencyMs"],
                    "wsConnected": bool(c.get("wsConnected")),
                }
                for c in self._clients.values()
            ],
            key=lambda x: x["lastSeen"],
            reverse=True,
        )
        active_prop = getattr(self, '_proposals', {}).get(getattr(self, '_active_proposal_id', ''))
        if active_prop and (active_prop.get("status") == "dismissed" or
                (active_prop.get("projectId") and [active_prop["projectId"], active_prop.get("sessionId")] != self._visible_context())):
            active_prop = None
        pending_approvals = [self._public_approval(item) for item in getattr(self, '_approvals', {}).values()
                             if item.get("status") == "pending" and item.get("_context") == self._visible_context()]
        pending_human = [h for h in self._human_actions.values() if h.get("status") == "pending"]
        active_jobs = [j for j in self._jobs.values() if j.get("status") == "running"]
        ext_active = any(not c["builtin"] for c in clients)
        return {
            "policy": self.get_policy(),
            "externalVoiceActive": ext_active,
            "builtinMicSuppressed": ext_active,
            "clients": clients,
            "primaryClientName": clients[0]["name"] if clients else "",
            "activeProposal": active_prop,
            "pendingApprovals": pending_approvals,
            "pendingHumanActions": pending_human,
            "activeJobs": active_jobs,
            "recentCalls": list(self._recent_calls)[-10:],
            "hasUndoBaseline": bool(self._last_auto_checkpoint_id and self._checkpoint_context == self._visible_context()),
            "cursor": self._event_cursor,
        }

    # ------------------------------------------------------------------
    # Adapter Kit (1-Click Copy Configs & Anti-Click Prompt)
    # ------------------------------------------------------------------
    def build_adapter_kit(self, http_base: str = "http://127.0.0.1:47890") -> dict[str, Any]:
        mcp_info = self._get_mcp_info() if self._get_mcp_info else {}
        voice_mcp_url = str(mcp_info.get("voiceLocalEndpointUrl") or "http://127.0.0.1:47891/mcp-voice/<secret>")
        mcp_running = bool(mcp_info.get("running"))
        ws_url = http_base.replace("http://", "ws://").replace("https://", "wss://") + "/ws/voice-agent"

        # Resolve executable command for stdio MCP config
        if getattr(sys, "frozen", False):
            stdio_cmd = sys.executable
            stdio_args = ["--voice-mcp-stdio"]
        else:
            entry = Path(__file__).resolve().parents[3] / "gamecraft_entry.py"
            stdio_cmd = sys.executable
            stdio_args = [str(entry), "--voice-mcp-stdio"]

        http_mcp_json = json.dumps(
            {
                "mcpServers": {
                    "gamecraft-voice": {
                        "type": "streamable-http",
                        "url": voice_mcp_url,
                    }
                }
            },
            indent=2,
            ensure_ascii=False,
        )
        stdio_mcp_json = json.dumps(
            {
                "mcpServers": {
                    "gamecraft-voice": {
                        "command": stdio_cmd,
                        "args": stdio_args,
                    }
                }
            },
            indent=2,
            ensure_ascii=False,
        )
        anti_click_prompt = VOICE_MCP_INSTRUCTIONS
        return {
            "mcpRunning": mcp_running,
            "voiceMcpUrl": voice_mcp_url,
            "wsUrl": ws_url,
            "httpApiBase": f"{http_base}/api/voice-agent",
            "httpMcpJson": http_mcp_json,
            "stdioMcpJson": stdio_mcp_json,
            "antiClickPrompt": anti_click_prompt,
            "toolCount": len(VOICE_MCP_TOOL_SPECS),
        }

    # ------------------------------------------------------------------
    # Unified Tool Entrypoint (9 Semantic Primitives)
    # ------------------------------------------------------------------
    def _uses_roblox(self) -> bool:
        registry = getattr(self, "engine_registry", None)
        return registry is None or getattr(registry.get_active(), "engine_id", None) == "roblox"

    async def call_tool(
        self,
        tool_name: str,
        args: dict[str, Any] | None = None,
        *,
        client_name: str = "",
        transport: str = "mcp",
        client_id: str = "",
    ) -> dict[str, Any]:
        params = dict(args or {})
        caller = str(params.get("client_name") or client_name or ("Voice MCP" if transport == "mcp" else "Voice Client")).strip()
        c_rec = self.touch_client(client_name=caller, transport=transport, client_id=client_id)

        t0 = time.perf_counter()
        result: dict[str, Any]
        try:
            if not self._uses_roblox() and tool_name not in ENGINE_NEUTRAL_TOOLS:
                result = {"ok": False, "mode": "sync", "spokenSummary": "此操作尚未接入当前引擎，未执行。"}
            elif tool_name == "gamecraft_voice_observe":
                result = await self._tool_observe(params)
            elif tool_name in CREATIVE_TOOLS:
                result = await self._tool_dispatch(params, caller)
            elif tool_name == "gamecraft_voice_direct_view":
                result = await self._tool_direct_view(params)
            elif tool_name == "gamecraft_voice_steer_or_stop":
                result = await self._tool_steer_or_stop(params, caller)
            elif tool_name == "gamecraft_voice_request_human":
                result = await self._tool_request_human(params, caller)
            elif tool_name == "gamecraft_voice_poll_status":
                result = await self._tool_poll_status(params)
            elif tool_name in ("gamecraft_voice_control_ui", "mycraft_voice_control_ui", "gamecraft_app_control"):
                result = await self._tool_control_ui(params, caller)
            elif tool_name in ("gamecraft_voice_evolve", "mycraft_voice_evolve") and params.get("action") == "status":
                result = await self._tool_evolve(params)
            elif tool_name == "gamecraft_voice_workspace" and params.get("action") in ("switch_project", "switch_session"):
                result = await self._tool_workspace(params)
            elif tool_name == "gamecraft_voice_system" and params.get("action") in ("model_status", "updater_status", "updater_check"):
                result = await self._tool_system(params)
            else:
                result = {
                    "ok": False,
                    "mode": "sync",
                    "spokenSummary": f"不支持的语音工具 {tool_name}。",
                    "error": f"Unknown voice tool: {tool_name}",
                }
        except Exception as exc:
            result = {
                "ok": False,
                "mode": "sync",
                "spokenSummary": sanitize_spoken_summary(f"操作遇到异常：{exc}"),
                "error": str(exc),
            }

        latency_ms = int((time.perf_counter() - t0) * 1000)
        c_rec["callCount"] = int(c_rec.get("callCount") or 0) + 1
        c_rec["lastTool"] = tool_name
        c_rec["lastLatencyMs"] = latency_ms
        c_rec["lastSeen"] = time.time()

        result.setdefault("ok", True)
        result.setdefault("mode", "sync")
        result["spokenSummary"] = sanitize_spoken_summary(str(result.get("spokenSummary") or "已完成。"))
        result["cursor"] = self._event_cursor
        result["latencyMs"] = latency_ms

        if tool_name != "gamecraft_voice_poll_status":
            compact_args = {
                str(k): (v[:120] + "…" if isinstance(v, str) and len(v) > 120 else v)
                for k, v in list(params.items())[:10]
                if k not in ("pcmBase64", "imageBase64")
            }
            self._recent_calls.append(
                {
                    "id": f"vc_{uuid.uuid4().hex[:6]}",
                    "tool": tool_name,
                    "args": compact_args,
                    "client": caller,
                    "ok": bool(result.get("ok")),
                    "error": str(result.get("error") or ""),
                    "latencyMs": latency_ms,
                    "spokenSummary": result["spokenSummary"],
                    "at": int(time.time()),
                }
            )
            self.record_handoff_turn(agent=caller, role="assistant", text=str(result.get("spokenSummary") or ""))
            await self._emit_ui({"type": "voice_status", "voice": self.status()})
        return result

    # ------------------------------------------------------------------
    # 1) gamecraft_voice_observe
    # ------------------------------------------------------------------
    async def _tool_observe(self, params: dict[str, Any]) -> dict[str, Any]:
        proj, sid = self._active_project_and_session()
        pid = str(proj["id"])
        root = Path(proj["root"])
        detail = str(params.get("detail") or "compact")
        include_snap = bool(params.get("include_snapshot", False))

        reg = getattr(self, "engine_registry", None)
        active_eng = reg.get_active() if reg is not None else None
        active_eid = active_eng.engine_id if active_eng is not None else "roblox"
        studios: list[Any] = []
        studio_online = False
        lighting: dict[str, Any] | None = None
        if active_eid == "roblox" and getattr(self, "studio_bridge", None) is not None:
            studios = await self.studio_bridge.list_studios(poll_attempts=1, poll_delay=0.08)
            studio_online = bool(studios)
            if studio_online:
                try:
                    lres = await self.studio_bridge.execute_luau(READ_LIGHTING_LUAU, timeout=5.0)
                    if isinstance(lres, dict) and lres.get("ok", True):
                        lighting = lres
                except Exception:
                    lighting = None
        elif active_eng is not None:
            try:
                studio_online = bool((active_eng.detect_status() or {}).get("connected"))
            except Exception:
                studio_online = False

        snaps = getattr(self, 'db', None).list_snapshots(pid, limit=3) if getattr(self, "db", None) is not None else []
        snap_briefs = [
            {"id": s["id"], "title": s.get("title") or "实机快照", "kind": s.get("kind") or "studio"}
            for s in snaps
        ]

        configs = await asyncio.to_thread(scan_project_configs, root, 6)
        top_keys: list[str] = []
        for cfile in configs:
            for p in (cfile.get("params") or []):
                top_keys.append(f"{cfile.get('name')}.{p.get('key')}={p.get('value')}")
                if len(top_keys) >= 8:
                    break
            if len(top_keys) >= 8:
                break

        active_ops = get_op_registry().list_active()
        active_prop = self.status()["activeProposal"]
        pending_approvals = [a for a in getattr(self, '_approvals', {}).values() if a.get("status") == "pending"]
        pending_human = [h for h in getattr(self, '_human_actions', {}).values() if h.get("status") == "pending"]

        image_b64 = ""
        if include_snap and active_eid == "roblox":
            # 0ms zero-latency frame reuse when Milestone 2 live viewport stream is active
            if self.viewport_stream is not None:
                live_got = self.viewport_stream.get_latest_frame_jpeg(max_width=768)
                if live_got:
                    image_b64 = base64.b64encode(live_got[0]).decode("ascii")
            if not image_b64 and snaps:
                img_path = Path(str(snaps[0].get("image_path") or ""))
                if img_path.is_file():
                    try:
                        data_url, _, _ = await asyncio.to_thread(compress_quick_frame_to_data_url, img_path, 768, 78)
                        if "," in data_url:
                            image_b64 = data_url.split(",", 1)[1]
                    except Exception:
                        pass

        vs_status = self.viewport_stream.status() if active_eid == "roblox" and getattr(self, 'viewport_stream', None) is not None else None
        active_focus = (vs_status or {}).get("activeFocus") if isinstance(vs_status, dict) else None
        engine_label = "Roblox Studio" if active_eid == "roblox" else active_eng.display_name
        studio_txt = engine_label + (" 已在线" if studio_online else " 暂未连接")
        busy_txt = f"，正在跑 {len(active_ops)} 项任务" if active_ops else ""
        prop_txt = "，画布正开着方案台" if active_prop else ""
        focus_txt = ""
        if isinstance(active_focus, dict) and active_focus.get("name"):
            rlbl = f"·{active_focus['regionLabel']}" if active_focus.get("regionLabel") else ""
            focus_txt = f"，当前镜头聚焦在「{active_focus['name']}{rlbl}」"
        spoken = f"当前在「{proj.get('name', '游戏项目')}」，{studio_txt}{focus_txt}{busy_txt}{prop_txt}，随时可以开聊或调参。"

        data: dict[str, Any] = {
            "project": {"id": pid, "name": proj.get("name"), "kind": proj.get("kind", active_eid)},
            "engineId": active_eid,
            "sessionId": sid,
            "studioOnline": studio_online,
            "liveStream": {
                "running": bool((vs_status or {}).get("running")),
                "backend": (vs_status or {}).get("backend"),
                "measuredFps": (vs_status or {}).get("measuredFps"),
                "turntableActive": bool((vs_status or {}).get("turntableActive")),
            } if isinstance(vs_status, dict) else None,
            "activeFocus": active_focus,
            "policy": self.get_policy(),
            "activeOpsCount": len(active_ops),
            "activeJobs": [j for j in getattr(self, '_jobs', {}).values() if j.get("status") == "running"],
            "activeProposal": (
                {
                    "id": active_prop["id"],
                    "scope": active_prop.get("scope"),
                    "status": active_prop["status"],
                    "options": [{"key": o["key"], "title": o["title"]} for o in active_prop.get("options") or []],
                }
                if active_prop
                else None
            ),
            "pendingApprovals": [{"id": a["id"], "title": a["title"], "allowVoiceConfirm": a["allowVoiceConfirm"]} for a in pending_approvals],
            "pendingHumanActions": [{"id": h["id"], "kind": h["kind"], "prompt": h["prompt"]} for h in pending_human],
            "recentSnapshots": snap_briefs,
            "lighting": lighting,
            "topTunableKeys": top_keys,
            "handoffContext": self.build_handoff_packet(for_agent="external"),
            "onboardingState": self.get_onboarding_state(),
            "creatorWorkbench": (
                self.control_plane.ui_state.get("creatorWorkbench")
                if getattr(self, "control_plane", None) and isinstance(self.control_plane.ui_state, dict)
                else None
            ),
        }
        if detail == "full":
            data["activeOps"] = active_ops
            data["hasUndoBaseline"] = bool(self._last_auto_checkpoint_id and self._checkpoint_context == self._visible_context())

        wb = data.get("creatorWorkbench")
        if isinstance(wb, dict) and wb.get("open"):
            ed = str(wb.get("activeEditor") or "")
            ed_label = {"map": "地图编辑器", "workbench": "建模编辑器", "vfx": "特效编辑器", "entity": "实体角色配置器"}.get(ed, ed or "创作工作台")
            extra = f"当前打开了{ed_label}"
            if ed == "workbench" and wb.get("stageTitle"):
                parts = wb.get("stageParts") or []
                extra += f"，舞台展示「{wb['stageTitle']}」（共 {len(parts)} 个部件）"
            elif ed == "vfx" and isinstance(wb.get("vfx"), dict):
                extra += f"，特效播放中={bool(wb['vfx'].get('playing'))}"
            elif ed == "entity" and isinstance(wb.get("entity"), dict):
                extra += f"，当前角色「{wb['entity'].get('name') or '实体'}」"
            spoken = f"{spoken.rstrip('。')}；{extra}。"
        out: dict[str, Any] = {
            "ok": True,
            "mode": "sync",
            "spokenSummary": spoken,
            "data": data,
            "uiProjection": {"pane": "unchanged"},
        }
        if image_b64:
            out["_mcpImageBase64"] = image_b64
            out["_mcpImageMime"] = "image/jpeg"
        return out

    @staticmethod
    def _refuse(message):
        return {"ok": False, "mode": "sync", "spokenSummary": message}

    def _visible_editor(self):
        state = getattr(getattr(self, "control_plane", None), "ui_state", {}) or {}
        context = state.get("creatorWorkbench") or {}
        for editor in EDITORS:
            if f"creator_workbench:{editor}" in (state.get("openPanels") or []):
                return editor
        if context.get("open") and context.get("activeEditor") in EDITORS:
            return context["activeEditor"]
        return None

    def _collect_intent_context(self) -> tuple[dict[str, Any], list[str], list[str]]:
        wb_ctx: dict[str, Any] = {}
        if self.control_plane and isinstance(getattr(self.control_plane, "ui_state", None), dict):
            raw_wb = self.control_plane.ui_state.get("creatorWorkbench")
            if isinstance(raw_wb, dict):
                wb_ctx = raw_wb
        must_preserve: list[str] = []
        m4 = getattr(self, "m4_builder", None)
        if m4 is not None and getattr(m4, "cards", None) is not None:
            pid = "default"
            try:
                proj = self.config_store.get_project(None) or {}
                pid = str(proj.get("id") or "default")
            except Exception:
                pid = "default"
            try:
                card = m4.cards.get_card(pid) or m4.cards.get_card("default") or {}
                if isinstance(card, dict):
                    must_preserve = [str(x).strip() for x in (card.get("mustPreserve") or []) if str(x).strip()]
            except Exception:
                must_preserve = []
        locked_objects: list[str] = []
        me = getattr(self, "map_editor", None)
        if me is not None and hasattr(me, "snapshot_state"):
            try:
                snap = me.snapshot_state() or {}
                raw_locked = snap.get("lockedObjects") or {}
                if isinstance(raw_locked, dict):
                    for key, val in raw_locked.items():
                        if isinstance(val, dict):
                            name = str(val.get("name") or val.get("objectId") or key or "").strip()
                        else:
                            name = str(val or key or "").strip()
                        if name:
                            locked_objects.append(name)
                elif isinstance(raw_locked, list):
                    for item in raw_locked:
                        if isinstance(item, dict):
                            name = str(item.get("name") or item.get("objectId") or "").strip()
                        else:
                            name = str(item or "").strip()
                        if name:
                            locked_objects.append(name)
            except Exception:
                locked_objects = []
        return wb_ctx, must_preserve, locked_objects


    async def _tool_dispatch(self, params: dict[str, Any], caller: str) -> dict[str, Any]:
        instruction = (params.get("instruction") or params.get("utterance") or params.get("message")
                       or params.get("tweaks") or params.get("choice"))
        if not isinstance(instruction, str) or not instruction.strip():
            return self._refuse("请提供完整的用户原话。")
        instruction = instruction.strip()
        navigation = match_navigation(instruction)
        if navigation:
            return await self._tool_control_ui({"action": navigation[0], "payload": navigation[1]})

        # Reserve through stage reads, approval creation and checkpointing. Never
        # replay a delivery on a different project after a client reconnects.
        key = (caller, str(params.get("request_id") or params.get("requestId") or ""))
        epoch = self._stop_epoch
        async with self._submit_lock:
            if epoch != self._stop_epoch:
                return self._refuse("提交已取消。")
            if key[1] and key in self._requests:
                return self._requests[key]
            result = await self._submit(instruction, params, caller, epoch)
            if key[1]:
                self._requests[key] = result
                if len(self._requests) > 128:
                    del self._requests[next(iter(self._requests))]
            return result

    async def _submit(self, instruction, params, caller, epoch):
        proj, sid = self._active_project_and_session()
        context = [str(proj["id"]), str(sid)]
        active = next((j for j in self._jobs.values() if j["status"] == "running"), None)
        steer = params.get("action") == "steer"
        if active and (not steer or [active["projectId"], active["sessionId"]] != context):
            return self._refuse("已有任务在执行，请待任务结束后再提交。")
        if steer and not active:
            return self._refuse("当前会话没有可插话的开发任务。")

        # Pre-gate high-risk, constraint conflicts, and explicit missing-target
        # clarifications before any navigation, stage snapshot, or Studio read.
        pre_wb, pre_preserve, pre_locked = self._collect_intent_context()
        pre_res = resolve_intent(instruction, workbench_ctx=pre_wb, must_preserve=pre_preserve, locked_objects=pre_locked)
        pre_strategy = pre_res.get("strategy")
        pre_hard_gate = pre_strategy in ("confirm_constraint_conflict", "confirm_high_risk")
        if pre_strategy == "clarify_target" and not steer:
            await self._emit_ui({"type": "voice_intent_resolution", "resolution": pre_res})
            return {
                "ok": False,
                "mode": "sync",
                "status": "needs_clarification",
                "needsClarification": True,
                "spokenSummary": str(pre_res.get("spokenPlan") or "请先明确要操作的目标对象。"),
                "data": {"intentResolution": pre_res},
            }

        # Only an explicit navigation prefix can change the visible editor.
        # A transfer request must retain the source selection for the Agent.
        if pre_hard_gate:
            editor = self._visible_editor()
            stage = None
            wb, preserve, locked = pre_wb, pre_preserve, pre_locked
            resolution = pre_res
        else:
            editor = match_editor_prefix(instruction)
            if editor and editor != self._visible_editor():
                opened = await self._tool_control_ui({"action": "ui.toggle_panel", "payload": {
                    "panel": "creator_workbench", "open": True, "tab": editor}})
                if not opened.get("ok"):
                    return opened
            editor = editor or self._visible_editor()
            stage = await read_stage(self.control_plane, context, editor) if editor else None
            if epoch != self._stop_epoch or context != self._scene_context():
                return self._refuse("任务已停止或会话已切换，未提交。")
            wb, preserve, locked = self._collect_intent_context()
            if stage:
                wb = {**wb, "open": True, "activeEditor": editor, "selectedPart": stage.get("selectedPartName")}
            resolution = resolve_intent(instruction, workbench_ctx=wb, must_preserve=preserve, locked_objects=locked)
        strategy = resolution.get("strategy")
        hard_gate = strategy in ("confirm_constraint_conflict", "confirm_high_risk")
        if not hard_gate:
            resolution["spokenPlan"] = "等待后台 Agent 处理。"
        await self._emit_ui({"type": "voice_intent_resolution", "resolution": resolution})
        proposal = self.status()["activeProposal"] or {}
        if params.get("proposal_id") and params["proposal_id"] != proposal.get("id"):
            return self._refuse("方案已失效，请重新查看当前方案。")
        if proposal:
            resolution["proposal"] = {k: proposal[k] for k in ("id", "version", "revision", "runId") if k in proposal}
        # Carry explicit client selections as references only. Never resolve an
        # option, infer a preset or treat a caller's user_confirmed flag as consent.
        for k in ("choice", "mode", "optionId", "proposal_id"):
            if isinstance(params.get(k), str) and params[k]:
                resolution.setdefault("proposal", {})[k] = params[k]
        policy = self.get_policy()
        title = instruction.splitlines()[0][:28]
        request = {"instruction": instruction, "title": title, "caller": caller, "context": context,
                   "stage": stage, "resolution": resolution, "adjust": active["id"] if active else "",
                   "epoch": epoch}
        if epoch != self._stop_epoch or context != self._scene_context():
            return self._refuse("任务已停止或会话已切换，未提交。")
        if policy != "copilot_auto" or hard_gate:
            approval = next((a for a in self._approvals.values()
                             if a["status"] == "pending" and a["_request"] == request), None)
            if not approval:
                app_id = f"va_{uuid.uuid4().hex[:12]}"
                approval = {"id": app_id, "title": title, "detail": instruction[:260], "caller": caller,
                            "domain": "auto", "allowVoiceConfirm": policy != "strict_ask",
                            "status": "pending", "createdAt": int(time.time()), "_request": request,
                            "_context": context, "intentResolution": resolution}
                self._approvals[app_id] = approval
                await self._emit_ui({"type": "voice_approval", "approval": self._public_approval(approval)})
                await self._emit_ui({"type": "voice_status", "voice": self.status()})
                await self._push_voice_event("approval_needed", {"approval": self._public_approval(approval)})
            hint = "请在灵动岛点击放行。" if policy == "strict_ask" else "请说确认执行或点击放行。"
            return {"ok": True, "mode": "awaiting_approval",
                    "spokenSummary": (resolution["spokenPlan"] if hard_gate else f"等待确认「{title}」。") + hint,
                    "data": {"approval": self._public_approval(approval), "intentResolution": resolution},
                    "uiProjection": {"pane": "unchanged", "approvalId": approval["id"]}}
        return await self._launch_async_job(**request)

    def _public_approval(self, a: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in a.items() if not k.startswith("_")}


    async def _launch_async_job(self, *, instruction, title, caller, context, stage, resolution,
                                adjust, epoch, confirmed=False):
        pid, sid = context
        if context != self._scene_context() or epoch != self._stop_epoch:
            return self._refuse("任务已停止或项目已切换，未提交。")
        if confirmed:
            if (stage or {}).get("editor") != self._visible_editor():
                return self._refuse("编辑器已切换，原确认已失效。")
            if stage:
                try:
                    current = await read_stage(self.control_plane, context, stage["editor"])
                except ValueError as exc:
                    return self._refuse(str(exc))
                if current != stage:
                    return self._refuse("画面或选中部件已改变，请重新发出指令。")
            prop = self.status()["activeProposal"] or {}
            if any(prop.get(k) != v for k, v in resolution.get("proposal", {}).items()
                   if k in ("id", "revision", "version", "runId")):
                return self._refuse("方案已变化，原确认已失效。")
        if adjust:
            active = self._jobs.get(adjust)
            if (not active or active["status"] != "running" or active.get("cancelRequested")
                    or active.get("revision") != (stage or {}).get("revision")
                    or self._scene_context() != context or epoch != self._stop_epoch):
                return self._refuse("原任务或目标已改变，未追加指令。")
            note = self.orchestrator.steer_broker.push(sid, instruction)
            await self._push_voice_event("steer_injected", {"jobId": adjust, "sessionId": sid, "note": note})
            return {"ok": True, "mode": "sync", "spokenSummary": "已将调整转交给当前任务，等待执行回执。",
                    "data": {"steered": True, "activeJobId": adjust, "note": note}}
        if any(j["status"] == "running" for j in self._jobs.values()):
            return self._refuse("已有任务在执行，未重复提交。")
        cp_id = "" if stage else await self._create_auto_checkpoint(f"语音任务前自动备份 · {title[:24]}")
        if (not stage and not cp_id) or context != self._scene_context() or epoch != self._stop_epoch:
            return self._refuse("检查点未就绪、任务已停止或项目已切换，未提交。")
        job_id = f"vj_{uuid.uuid4().hex}"
        job = {"id": job_id, "title": title, "domain": "auto", "caller": caller,
               "sessionId": sid, "projectId": pid, "checkpointId": cp_id,
               "status": "running", "stage": "等待后台 Agent", "startedAt": int(time.time()),
               "finishedAt": 0, "summary": "", "stageEdit": bool(stage)}
        if stage:
            job.update(editor=stage["editor"], revision=stage["revision"])
        self._jobs[job_id] = job
        await self._emit_ui({"type": "voice_status", "voice": self.status()})
        await self._push_voice_event("job_started", {"job": dict(job)})

        async def progress(ev: dict[str, Any]) -> None:
            if ev.get("type") in ("status", "tool_start", "stage", "progress", "receipt"):
                label = str(ev.get("text") or ev.get("label") or ev.get("tool") or ev.get("message") or "").strip()
                if label:
                    job["stage"] = label[:100]
                if ev.get("receipt"):
                    job.setdefault("receipts", []).append(ev["receipt"])
                await self._emit_ui({"type": "voice_status", "voice": self.status()})
                await self._push_voice_event("job_progress", {"jobId": job_id, "stage": job["stage"]})
            await self._emit_ui({"type": "voice_job_event", "jobId": job_id, "event": ev})

        async def runner() -> None:
            try:
                async with get_op_registry().track(job_id, label=f"🎙 {title}"):
                    if epoch != self._stop_epoch:
                        raise asyncio.CancelledError
                    if context != self._scene_context():
                        raise ValueError("项目或会话已切换，未执行。")
                    result = await self.orchestrator.run_turn(
                        session_id=sid, user_text=instruction, mode="agent",
                        origin="voice", request_id=job_id, model_context=stage,
                        intent_resolution={**resolution, "userConfirmed": confirmed}, emit=progress,
                    )
                self._apply_result(job, result or {})
                proposal = result.get("proposal") if result else None
                if isinstance(proposal, dict) and proposal.get("id") and job["status"] == "waiting_user":
                    prop = {"status": "open", **proposal, "projectId": pid, "sessionId": sid}
                    self._proposals[prop["id"]] = prop
                    self._active_proposal_id = prop["id"]
                    if context == self._visible_context():
                        await self._emit_ui({"type": "voice_proposal", "proposal": prop})
            except (asyncio.CancelledError, OperationCancelledError):
                job.update(status="cancelled", stage="已停止", summary="任务已停止，已发出的修改请核对执行记录。")
            except Exception as exc:
                job.update(status="failed", stage="异常", error=str(exc),
                           summary=sanitize_spoken_summary(f"任务执行受阻：{exc}"))
            finally:
                job["finishedAt"] = int(time.time())
                self._job_tasks.pop(job_id, None)
                await self._push_voice_event("job_done", {
                    "jobId": job_id, "job": job, "status": job["status"], "ok": job["status"] in ("done", "completed"),
                    "cancelled": job["status"] == "cancelled", "spokenSummary": job["summary"],
                    "receipts": job.get("receipts", []), "error": job.get("error", ""),
                })
                await self._emit_ui({"type": "voice_toast", "text": job["summary"]})
                await self._emit_ui({"type": "voice_status", "voice": self.status()})
                await self._emit_ui({"type": "session_updated", "sessionId": sid, "projectId": pid})

        self._job_tasks[job_id] = asyncio.create_task(runner(), name=f"GAS-VoiceJob-{job_id}")
        return {"ok": True, "mode": "async_job", "jobId": job_id,
                "spokenSummary": f"已提交后台 Agent：{title}。正在处理，尚未完成。",
                "data": {"job": job, "intentResolution": resolution}, "uiProjection": {"pane": "unchanged"}}

    @staticmethod
    def _apply_result(job: dict[str, Any], result: dict[str, Any]) -> None:
        workflow = result.get("workflow") or {}
        gate = workflow.get("gate") or {}
        status = result.get("status") or workflow.get("status")
        reply = str(result.get("reply") or result.get("content") or
                    (result.get("assistantMessage") or {}).get("content") or "").strip()
        for key in ("runId", "turnId", "receipts", "error"):
            if key in result:
                job[key] = result[key]
        failed = (result.get("ok") is False or result.get("error")
                  or gate.get("ok") is False or gate.get("passed") is False)
        if failed and status not in ("waiting_user", "partial", "blocked", "cancelled", "unknown"):
            status = "failed"
        if not status:
            if not result or (not workflow and not reply):
                status = "failed"
            else:
                verified = workflow.get("changesRecorded") or (gate.get("passed") is True and gate.get("required") != "none")
                status = "done" if verified and reply else "unverified"
        labels = {"completed": "已完成", "done": "已完成", "waiting_user": "等待用户回复", "blocked": "执行受阻",
                  "partial": "仅部分完成", "cancelled": "已停止", "failed": "执行失败",
                  "unknown": "结果待核对", "unverified": "尚未核实修改"}
        label = labels.get(status, "结果待核对")
        if status in ("completed", "done", "waiting_user"):
            summary = reply or label
        elif status in ("failed", "partial", "blocked", "cancelled"):
            summary = f"{label}。{result.get('error') or reply}"
        else:
            summary = f"{label}，请查看会话记录。"
        job.update(status=status, stage=label, summary=sanitize_spoken_summary(summary))

    async def _tool_direct_view(self, params: dict[str, Any]) -> dict[str, Any]:
        pane = str(params.get("pane") or "").strip()
        capture_preset = str(params.get("capture_preset") or "").strip()
        focus_proposal_id = str(params.get("focus_proposal_id") or "").strip()
        focus_snapshot_id = str(params.get("focus_snapshot_id") or "").strip()
        show_compare = params.get("show_compare")
        highlight_label = str(params.get("highlight_label") or "").strip()
        live_stream = params.get("live_stream")
        zen_mode = params.get("zen_mode")
        camera_action = str(params.get("camera_action") or "").strip().lower()
        camera_preset = str(params.get("camera_preset") or "").strip().lower()
        turntable = params.get("turntable")
        locate_query = str(params.get("locate_query") or "").strip()
        focus_region = str(params.get("focus_region") or "").strip()
        if not locate_query and focus_region:
            locate_query = focus_region
            focus_region = ""
        candidate_index = params.get("candidate_index")
        segment_action = str(params.get("segment_action") or "").strip().lower()
        merge_indices = params.get("merge_indices") if isinstance(params.get("merge_indices"), list) else None
        focus_previous = bool(params.get("focus_previous"))

        bits: list[str] = []
        locate_res: dict[str, Any] | None = None
        camera_res: dict[str, Any] | None = None
        segment_res: dict[str, Any] | None = None

        bm_action = str(params.get("bookmark_action") or "").strip().lower()
        bm_slot = params.get("bookmark_slot")
        bm_label = str(params.get("bookmark_label") or "").strip()

        if self.viewport_stream is not None:
            if bm_action:
                if bm_action == "save":
                    camera_res = await self.viewport_stream.save_bookmark(slot=int(bm_slot) if bm_slot else None, label=bm_label)
                    bm = (camera_res or {}).get("bookmark") or {}
                    bits.append(f"已保存 {bm.get('slot')} 号机位「{bm.get('label')}」" if camera_res.get("ok") else f"保存机位失败：{camera_res.get('error', '')}")
                elif bm_action == "goto":
                    camera_res = await self.viewport_stream.goto_bookmark(slot=int(bm_slot) if bm_slot else None, query=bm_label or locate_query)
                    bm = (camera_res or {}).get("bookmark") or {}
                    bits.append(f"已切到 {bm.get('slot')} 号机位「{bm.get('label')}」" if camera_res.get("ok") else f"切换机位失败：{camera_res.get('error', '')}")
                elif bm_action == "delete" and bm_slot:
                    camera_res = self.viewport_stream.delete_bookmark(int(bm_slot))
                    bits.append(f"已删除 {bm_slot} 号机位" if camera_res.get("ok") else f"{bm_slot} 号机位本来就是空的")
                else:
                    bms = self.viewport_stream.list_bookmarks()
                    camera_res = {"ok": True, "bookmarks": bms}
                    names = [f"{b['slot']}号({b['label']})" for b in bms]
                    bits.append(f"已保存 {len(bms)} 个机位：{', '.join(names)}" if names else "还没有保存任何机位书签")
            if segment_action:
                segment_res = await self.viewport_stream.segment_live_target(
                    action=segment_action,
                    query=locate_query,
                    candidate_index=int(candidate_index) if candidate_index is not None else None,
                    merge_indices=[int(x) for x in merge_indices if str(x).isdigit()] if merge_indices else None,
                )
                if segment_res.get("ok"):
                    cnts = segment_res.get("contours") or []
                    if segment_action == "clear":
                        bits.append("已清除实时画面上的荧光选区轮廓")
                    elif segment_action == "expand":
                        bits.append("已把荧光选区扩大了一圈")
                    elif segment_action == "shrink":
                        bits.append("已把荧光选区收紧了一圈")
                    elif segment_action == "exclude":
                        bits.append("已从选区里剔除了这个部件")
                    elif segment_action == "merge":
                        lbls = "和".join(str(c.get("label") or "") for c in cnts[:3])
                        bits.append(f"已合并锁定「{lbls}」的荧光轮廓")
                    else:
                        lbls = "、".join(str(c.get("label") or "") for c in cnts[:2])
                        bits.append(f"已用荧光轮廓锁定「{lbls or '目标'}」，可以直接说要怎么改")
                    if not pane:
                        pane = "spatial"
                    if live_stream is None:
                        live_stream = True
                else:
                    bits.append(str(segment_res.get("error") or "轮廓选区操作失败"))
            elif focus_previous:
                locate_res = await self.viewport_stream.focus_previous_target()
                if locate_res.get("ok"):
                    fc = locate_res.get("focus") or {}
                    bits.append(f"已切回刚才的「{fc.get('name', '上一个目标')}」")
                    if not pane:
                        pane = "spatial"
                    if live_stream is None:
                        live_stream = True
                else:
                    bits.append(str(locate_res.get("error") or "还没有上一个定位目标"))
            elif locate_query or focus_region or candidate_index is not None:
                locate_res = await self.viewport_stream.locate_and_focus(
                    query=locate_query,
                    region=focus_region,
                    candidate_index=int(candidate_index) if candidate_index is not None else None,
                )
                if locate_res.get("ok"):
                    fc = locate_res.get("focus") or {}
                    rlbl = f"的{fc['regionLabel']}" if fc.get("regionLabel") else ""
                    cands = locate_res.get("candidates") or []
                    if len(cands) > 1 and candidate_index is None:
                        bits.append(f"已把镜头移到「{fc.get('name', '目标')}{rlbl}」，附近还有 {len(cands)-1} 个相似目标，说“2号”可切换")
                    else:
                        bits.append(f"已把镜头平滑移到「{fc.get('name', '目标')}{rlbl}」")
                    if not pane:
                        pane = "spatial"
                    if live_stream is None:
                        live_stream = True
                else:
                    bits.append(str(locate_res.get("error") or "没找到对应场景部件"))
            elif turntable is True:
                camera_res = await self.viewport_stream.control_camera(action="turntable_start", yaw_deg=float(params.get("yaw_deg") or 20.0))
                bits.append("已开启 360 度展台环绕，说“停”可以随时定格")
                if not pane:
                    pane = "spatial"
                if live_stream is None:
                    live_stream = True
            elif turntable is False:
                camera_res = await self.viewport_stream.control_camera(action="turntable_stop")
                bits.append("已定格当前镜头")
            elif camera_action or camera_preset:
                act = camera_action or "preset"
                camera_res = await self.viewport_stream.control_camera(
                    action=act,
                    yaw_deg=float(params.get("yaw_deg") or 0.0),
                    pitch_deg=float(params.get("pitch_deg") or 0.0),
                    delta=float(params.get("delta") or 0.0),
                    preset=camera_preset,
                )
                if camera_res.get("ok"):
                    if act == "orbit":
                        bits.append("已按指令转动镜头")
                    elif act == "zoom":
                        bits.append("已推拉镜头距离")
                    elif act == "focus_selected":
                        bits.append("已聚焦当前选中物体")
                    elif act == "turntable_start":
                        bits.append("已开启 360 度环绕")
                    elif act == "turntable_stop":
                        bits.append("已停止环绕")
                    else:
                        bits.append("已切换镜头视角")
                    if not pane:
                        pane = "spatial"
                    if live_stream is None:
                        live_stream = True

        captured_snap = None
        if capture_preset:
            proj, sid = self._active_project_and_session()
            try:
                from ..agent.tools import LocalToolExecutor

                executor = LocalToolExecutor(
                    project_id=str(proj["id"]),
                    project_root=Path(proj["root"]),
                    studio_bridge=self.studio_bridge,
                    project_kind=str(proj.get("kind") or "roblox"),
                    db=self.db,
                    engine_cfg=(self.config_store.load().get("engine") or {}),
                    allow_studio=True,
                    on_visual_progress=self._emit_ui,
                )
                cap_res = await executor.execute(
                    "studio_capture_snapshot",
                    {"camera_preset": capture_preset, "title": f"语音抓拍 · {capture_preset}"},
                )
                if isinstance(cap_res, dict) and cap_res.get("snapshot"):
                    captured_snap = cap_res["snapshot"]
                    if isinstance(captured_snap, dict) and captured_snap.get("id"):
                        focus_snapshot_id = str(captured_snap["id"])
                        if not pane:
                            pane = "spatial"
            except Exception:
                captured_snap = None

        directive = {
            "pane": pane,
            "focusProposalId": focus_proposal_id,
            "focusSnapshotId": focus_snapshot_id,
            "showCompare": show_compare,
            "highlightLabel": highlight_label,
            "liveStream": live_stream,
            "zenMode": zen_mode,
        }
        await self._emit_ui({"type": "voice_ui_direct", "directive": directive})
        if live_stream is True and not bits:
            bits.append("已打开实时 3D 实机画布")
        elif live_stream is False:
            bits.append("已切回静态快照视图")
        if zen_mode is True:
            bits.append("已进入全屏禅模式")
        elif zen_mode is False:
            bits.append("已退出禅模式")
        if not bits:
            if pane == "spatial":
                bits.append("切到了实机视窗")
            elif pane == "canvas":
                bits.append("切到了画布")
        if captured_snap:
            bits.append("抓拍了最新实机画面")
        if show_compare is True:
            bits.append("打开了前后对比拉杆")
        failed_res = next(
            (r for r in (segment_res, locate_res, camera_res) if isinstance(r, dict) and r.get("ok") is False),
            None,
        )
        action_ok = failed_res is None
        fail_err = str(failed_res.get("error") or "") if isinstance(failed_res, dict) else ""
        if not action_ok and fail_err and not any(fail_err in b for b in bits):
            bits.append(fail_err)
        spoken = "，".join(bits) + "。" if bits else ("已同步更新画布视角。" if action_ok else "视角或定位操作失败。")
        return {
            "ok": action_ok,
            "mode": "sync",
            **({"error": fail_err or "direct_view_failed"} if not action_ok else {}),
            "spokenSummary": spoken,
            "data": {
                "directive": directive,
                "snapshot": captured_snap,
                "locate": locate_res,
                "camera": camera_res,
            },
            "uiProjection": {"pane": pane or "unchanged", "proposalId": focus_proposal_id},
        }

    # ------------------------------------------------------------------
    # 7) gamecraft_voice_steer_or_stop
    # ------------------------------------------------------------------
    async def _tool_steer_or_stop(self, params: dict[str, Any], caller: str) -> dict[str, Any]:
        action = str(params.get("action") or "").strip().lower()
        if action in ("steer", "undo"):
            return await self._tool_dispatch(params, caller)
        if action in ("approve", "reject"):
            return await self.resolve_approval(approval_id=str(params.get("approval_id") or ""),
                                               approved=action == "approve", via="voice")
        if action != "stop":
            return self._refuse("不支持此控制动作。")
        if self.viewport_stream is not None:
            self.viewport_stream.stop_turntable()
        self._stop_epoch += 1
        active = [j for j in self._jobs.values() if j["status"] == "running"]
        for job in active:
            if not job.get("cancelRequested"):
                job.update(cancelRequested=True, stage="正在停止并核对结果")
                get_op_registry().cancel(job["id"])
        rejected = 0
        for app_id, approval in list(self._approvals.items()):
            if approval["status"] == "pending":
                await self.resolve_approval(approval_id=app_id, approved=False, via="voice")
                rejected += 1
        stopped = "已发送停止请求，等待后台核对结果。" if active else (
            "已取消等待确认的操作。" if rejected else "当前没有运行中的后台任务。")
        data = {"cancelled": len(active), "rejectedApprovals": rejected}
        await self._emit_ui({"type": "voice_toast", "text": stopped})
        await self._emit_ui({"type": "voice_status", "voice": self.status()})
        await self._push_voice_event("emergency_stop", data)
        return {"ok": True, "mode": "sync", "spokenSummary": stopped, "data": data}

    async def resolve_approval(self, *, approval_id: str = "", approved: bool = True, via: str = "ui") -> dict[str, Any]:
        target = self._approvals.get(approval_id) if approval_id else None
        if not approval_id:
            pending = [item for item in self._approvals.values() if item.get("status") == "pending"]
            if len(pending) > 1:
                return self._refuse("有多项操作等待确认，请在灵动岛点选具体任务。")
            target = pending[0] if pending else None
        if not target or target.get("status") != "pending":
            return {"ok": False, "mode": "sync", "spokenSummary": "当前没有等待确认的操作。"}

        if via == "voice" and approved and (not target.get("allowVoiceConfirm") or self.get_policy() == "strict_ask"):
            return {
                "ok": False,
                "mode": "awaiting_approval",
                "spokenSummary": "当前处于严格审批模式，请点一下灵动岛上的放行按钮确认。",
                "data": {"approval": self._public_approval(target)},
            }

        request = target["_request"]
        stale = target["_context"] != self._scene_context()
        adjust_job = request["adjust"]
        if approved and not stale and not adjust_job and any(job["status"] == "running" for job in self._jobs.values()):
            return self._refuse("有任务正在执行，审批已保留。")
        if stale:
            approved = False
        target["status"] = "approved" if approved else "rejected"
        target["resolvedAt"] = int(time.time())
        target["resolvedVia"] = via
        await self._emit_ui({"type": "voice_approval_resolved", "approval": self._public_approval(target)})
        await self._push_voice_event("approval_resolved", {"approvalId": target["id"], "approved": approved, "via": via})

        if not approved:
            await self._emit_ui({"type": "voice_status", "voice": self.status()})
            if stale:
                return self._refuse("项目、会话或方案已经变化，原确认已失效。")
            return {
                "ok": True,
                "mode": "sync",
                "spokenSummary": f"好的，已取消「{target['title']}」，没有动你的项目。",
                "data": {"approval": self._public_approval(target)},
            }

        async with self._submit_lock:
            return await self._launch_async_job(**request, confirmed=True)

    # ------------------------------------------------------------------
    # 8) gamecraft_voice_request_human
    # ------------------------------------------------------------------
    async def _tool_request_human(self, params: dict[str, Any], caller: str) -> dict[str, Any]:
        kind = str(params.get("kind") or "pick_contour").strip()
        prompt = str(params.get("prompt") or "请在画面里点选目标位置").strip()[:120]
        target_pane = str(params.get("target_pane") or "spatial").strip()

        act_id = f"vh_{uuid.uuid4().hex[:8]}"
        action = {
            "id": act_id,
            "kind": kind,
            "prompt": prompt,
            "targetPane": target_pane,
            "caller": caller,
            "status": "pending",
            "result": None,
            "createdAt": int(time.time()),
        }
        self._human_actions[act_id] = action
        await self._emit_ui({"type": "voice_human_action", "humanAction": action})
        await self._emit_ui({"type": "voice_ui_direct", "directive": {"pane": target_pane}})
        await self._emit_ui({"type": "voice_status", "voice": self.status()})
        await self._push_voice_event("human_action_requested", {"humanAction": action})

        return {
            "ok": True,
            "mode": "awaiting_human",
            "spokenSummary": sanitize_spoken_summary(f"{prompt}，选好后我立刻接着往下做。"),
            "data": {"humanAction": action},
            "uiProjection": {"pane": target_pane, "humanActionId": act_id},
        }

    async def complete_human_action(self, action_id: str, result: dict[str, Any] | None = None) -> dict[str, Any]:
        act = self._human_actions.get(action_id)
        if not act:
            pending = [h for h in self._human_actions.values() if h.get("status") == "pending"]
            act = pending[-1] if pending else None
        if not act:
            raise KeyError("Human action not found")
        act["status"] = "completed"
        act["result"] = result or {}
        act["completedAt"] = int(time.time())
        await self._emit_ui({"type": "voice_human_action_done", "humanAction": act})
        await self._emit_ui({"type": "voice_status", "voice": self.status()})
        await self._push_voice_event("human_action_done", {"actionId": act["id"], "kind": act["kind"], "result": act["result"]})
        return act

    # ------------------------------------------------------------------
    # 9) gamecraft_voice_poll_status
    # ------------------------------------------------------------------
    async def _tool_poll_status(self, params: dict[str, Any]) -> dict[str, Any]:
        cursor = int(params.get("cursor") or 0)
        wait_ms = max(0, min(4000, int(params.get("wait_ms") or 0)))

        def _collect() -> list[dict[str, Any]]:
            return [e for e in self._events if int(e.get("cursor") or 0) > cursor]

        events = _collect()
        if not events and wait_ms > 0:
            try:
                async with self._event_cond:
                    await asyncio.wait_for(
                        self._event_cond.wait_for(lambda: self._event_cursor > cursor),
                        timeout=wait_ms / 1000.0,
                    )
                events = _collect()
            except asyncio.TimeoutError:
                events = []

        context = self._visible_context()
        running = [j for j in self._jobs.values() if j.get("status") == "running"
                   and [j.get("projectId"), j.get("sessionId")] == context]
        spoken = "当前没有正在执行的语音任务。"
        prop = self._proposals.get(self._active_proposal_id) or {}
        if prop and [prop.get("projectId"), prop.get("sessionId")] != context:
            prop = {}
            events = []
        if running:
            spoken = f"正在执行{running[0]['title']}，{running[0]['stage']}。"
        elif any(item.get("_context") == context and item.get("status") == "pending" for item in self._approvals.values()):
            spoken = "正在等待确认，后台 Agent 尚未开始。"
        elif prop.get("status") == "awaiting_approval":
            spoken = "正在等待确认，尚未开始。"
        elif prop.get("outcome"):
            spoken = prop["outcome"]
        elif events:
            last = events[-1]
            if last.get("spokenSummary"):
                spoken = str(last["spokenSummary"])
            elif last.get("type") == "proposal_user_clicked":
                spoken = f"用户在画布点击了方案 {last.get('choice')}。"
            elif last.get("type") == "human_action_done":
                spoken = "用户已完成手操定位并交回控制权。"
            elif last.get("type") == "job_progress":
                spoken = f"任务进行中：{last.get('stage', '')}。"

        return {
            "ok": True,
            "mode": "sync",
            "spokenSummary": spoken,
            "data": {
                "events": events,
                "activeJobs": running,
                "cursor": self._event_cursor,
            },
            "uiProjection": {"pane": "unchanged"},
        }

    # ------------------------------------------------------------------
    # Human UI Interaction Callbacks (User clicks Proposal Deck on Canvas)
    # ------------------------------------------------------------------
    async def handle_ui_proposal_action(
        self,
        *,
        proposal_id: str,
        action: str,
        choice: str = "",
        tweaks: str = "",
    ) -> dict[str, Any]:
        prop = self._proposals.get(proposal_id)
        if not prop:
            raise KeyError("Proposal not found")

        act = (action or "").strip().lower()
        if prop.get("status") == "running":
            return {"ok": False, "proposal": prop, "result": self._refuse("任务正在执行，请稍后再试。")}
        if act == "dismiss":
            prop["status"] = "dismissed"
            prop["updatedAt"] = int(time.time())
            await self._emit_ui({"type": "voice_proposal", "proposal": prop})
            await self._emit_ui({"type": "voice_status", "voice": self.status()})
            await self._push_voice_event("proposal_dismissed", {"proposalId": proposal_id})
            return {"ok": True, "proposal": prop}

        if act not in ("preview", "commit", "revert", "generate_images"):
            raise ValueError(f"Unsupported proposal action: {action}")
        res = await self._tool_dispatch({"proposal_id": proposal_id, "choice": choice, "mode": act,
                                         "instruction": tweaks or choice or act}, "Canvas UI")
        return {"ok": bool(res.get("ok")), "proposal": prop, "result": res}

    async def reconcile_map_undo(self, result):
        """Relay verified manual undo receipts without executing an undo here."""
        if result.get("ok") and result.get("batchId"):
            await self._push_voice_event("map_undo", {"receipt": result})

    async def _create_auto_checkpoint(self, label: str) -> str:
        try:
            proj, sid = self._active_project_and_session()
            cp = await self.orchestrator.checkpoints.create(
                project_id=str(proj["id"]),
                project_root=Path(proj["root"]),
                session_id=sid,
                label=label,
                save_studio=False,
            )
            cp_id = str((cp or {}).get("id") or "")
            if cp_id:
                self._last_auto_checkpoint_id = cp_id
                self._checkpoint_context = [str(proj["id"]), str(sid)]
            return cp_id
        except Exception:
            return ""

    def bind_evolution(self, control_plane: Any, evolution_runner: Any, overlay_manager: Any = None, base_upgrader: Any = None) -> None:
        self.control_plane = control_plane
        self.evolution_runner = evolution_runner
        self.overlay_manager = overlay_manager
        self.base_upgrader = base_upgrader

    def bind_runtime(self, *, worker_manager: Any = None, rules_store: Any = None, mcp_gateway: Any = None, engine_registry: Any = None) -> None:
        self.worker_manager = worker_manager
        self.rules_store = rules_store
        self.mcp_gateway = mcp_gateway
        self.engine_registry = engine_registry

    async def _confirmed_ui(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not action:
            return {"ok": False, "mode": "sync", "error": "missing_action", "spokenSummary": "缺少要执行的界面操作指令。"}
        res = await self.control_plane.dispatch_command(action, payload, wait_ack=True, source="voice")
        ack = res.get("result")
        needs_clar = isinstance(ack, dict) and bool(ack.get("needsClarification"))
        not_mutated = isinstance(ack, dict) and ack.get("mutated") is False
        ok = (res.get("ok") is True and not res.get("ackTimeout")
              and isinstance(ack, dict) and ack.get("ok") is True
              and not needs_clar and not not_mutated)
        error = res.get("error") or (ack.get("error") if isinstance(ack, dict) else None)
        ack_spoken = str(ack.get("spokenSummary") or ack.get("message") or "").strip() if isinstance(ack, dict) else ""
        if ok:
            if not ack_spoken:
                sub = str(payload.get("view") or payload.get("pane") or payload.get("tab") or payload.get("action") or "").strip()
                ack_spoken = f"已为你完成界面操作 {action}" + (f"（{sub}）" if sub else "") + "。"
            spoken = ack_spoken
        else:
            spoken = ack_spoken or f"界面操作未确认（{action}）：{error or '未收到有效回执'}"
        return {
            "ok": ok, "mode": "sync", "result": res,
            **({"status": "needs_clarification", "needsClarification": True} if needs_clar else {}),
            **({"error": str(error or ("needs_clarification" if needs_clar else "ui_ack_failed"))} if not ok else {}),
            "spokenSummary": spoken,
        }

    async def _tool_control_ui(self, params: dict[str, Any], caller: str = "voice") -> dict[str, Any]:
        cp = self.control_plane
        if cp is None:
            return {"ok": False, "mode": "sync", "spokenSummary": "控制平面尚未就绪。"}
        action = str(params.get("action") or "").strip()
        payload = params.get("payload") if isinstance(params.get("payload"), dict) else {}
        sub_action = str(payload.get("action") or "").strip()
        if action in ("ui.workbench_action", "backend.workbench_action") and sub_action not in VOICE_PURE_VIEW_ACTIONS:
            instruction = params.get("instruction") or payload.get("instruction") or payload.get("utterance")
            if instruction:
                return await self._tool_dispatch({"instruction": instruction}, caller)
        # Allow headless backend-direct read-only workbench queries without requiring an open UI panel
        if action == "backend.workbench_action" and sub_action in (
            "world_state",
            "world_state_snapshot",
            "list_vfx_mounts",
            "find_buildable_areas",
        ):
            return await self._run_backend_direct_workbench_action(sub_action, payload)
        if action not in VOICE_UI_ACTIONS or (action == "ui.workbench_action" and sub_action not in VOICE_PURE_VIEW_ACTIONS):
            return self._refuse("语音只操作界面，请使用 gamecraft_voice_dispatch 将用户原话交给后台 Agent。")
        if not action:
            return {"ok": False, "mode": "sync", "error": "missing_action", "spokenSummary": "未指定界面操作，未执行。"}
        if action == "get_state":
            st = cp.get_full_state(scan_fleet=False)
            st["onboarding"] = self.get_onboarding_state()
            ui = st.get("ui") or {}
            return {
                "ok": True, "mode": "sync", "state": st,
                "spokenSummary": f"当前视图是 {ui.get('activeView') or '主界面'}，控制通道{'已连接' if ui.get('connected') else '未连接'}。",
            }
        return await self._confirmed_ui(action, payload)

    async def _tool_evolve(self, params: dict[str, Any]) -> dict[str, Any]:
        cp, runner = self.control_plane, self.evolution_runner
        if cp is None or runner is None:
            return {"ok": False, "mode": "sync", "spokenSummary": "自进化引擎尚未就绪。"}
        action = str(params.get("action") or "").strip()
        if action == "status":
            st = cp.watchdog.get_status()
            return {"ok": True, "mode": "sync", "status": st, "spokenSummary": f"当前地基版本 {st.get('baseVersion')}，共记录 {st.get('snapshotCount', 0)} 条进化快照。"}
        return self._refuse("语音只支持查询状态。")

    async def _run_backend_direct_workbench_action(
        self,
        action: str,
        params: dict[str, Any] | None = None,
        *,
        data_dir: Path | None = None,
    ) -> dict[str, Any]:
        """Execute headless-safe workbench queries/controls directly against backend services.

        Works even when zero frontend workbench panel is mounted, while still notifying
        the UI softly if connected and preserving all high-risk / constraint gates.
        """
        from ..agent.creator_workbench_tools import execute_creator_workbench_tool
        from ..config import APP_DATA_DIR as _DEFAULT_DATA_DIR

        eff_dir = Path(data_dir) if data_dir is not None else _DEFAULT_DATA_DIR
        p = dict(params or {})
        act = str(action or "").strip().lower()
        proj = self.config_store.get_project(None) or {}
        eff_pid = str(p.get("projectId") or p.get("project_id") or proj.get("id") or "").strip()

        mapping: dict[str, tuple[str, dict[str, Any]]] = {
            "world_state": (
                "creation_flow_action",
                {"action": "world_state_snapshot", "project_id": eff_pid},
            ),
            "world_state_snapshot": (
                "creation_flow_action",
                {"action": "world_state_snapshot", "project_id": eff_pid},
            ),
            "list_vfx_mounts": (
                "vfx_workbench_action",
                {
                    "action": "list_mounts",
                    "target_object_id": str(p.get("targetObjectId") or p.get("target_object_id") or ""),
                    "vfx_id": str(p.get("vfxId") or p.get("vfx_id") or ""),
                },
            ),
            "find_buildable_areas": (
                "map_editor_action",
                {
                    "action": "find_buildable_areas",
                    "center": p.get("center") or p.get("near") or [0, 0, 0],
                    "search_radius": float(p.get("searchRadius") or p.get("search_radius") or 60.0),
                    "min_size": p.get("minSize") or p.get("min_size"),
                    "max_slope": float(p.get("maxSlope") or p.get("max_slope") or 15.0),
                    "limit": int(p.get("limit") or 5),
                },
            ),
        }
        if act not in mapping:
            return {
                "ok": False,
                "mode": "sync",
                "error": f"unsupported_backend_direct_action:{act}",
                "spokenSummary": f"暂不支持无界面直调动作：{act}",
            }
        tool_name, tool_args = mapping[act]
        res = await execute_creator_workbench_tool(
            tool_name,
            tool_args,
            data_dir=eff_dir,
            studio_bridge=self.studio_bridge,
        )
        spoken = str(res.get("spokenSummary") or res.get("message") or "")
        if not spoken:
            if res.get("ok"):
                spoken = f"已在后台直接完成 {act}。"
            else:
                spoken = f"后台执行 {act} 未完成：{res.get('error') or '未知原因'}"
        return {
            "ok": bool(res.get("ok")),
            "mode": "sync",
            "backendDirect": True,
            "action": act,
            "data": res,
            "spokenSummary": spoken,
        }

    async def _dispatch_ui_soft(self, action: str, payload: dict[str, Any]) -> None:
        if self.control_plane is not None:
            try:
                await self.control_plane.dispatch_command(action, payload, wait_ack=False, source="voice")
            except Exception:
                pass

    async def _tool_workspace(self, params: dict[str, Any]) -> dict[str, Any]:
        action = str(params.get("action") or "").strip()
        cfg = self.config_store.load()
        projects = list(cfg.get("projects") or []) if isinstance(cfg, dict) else []
        active_pid = str(cfg.get("activeProjectId") or "") if isinstance(cfg, dict) else ""

        if action == "list_projects":
            names = [str(x.get("name") or x.get("id") or "") for x in projects]
            cur = next((x.get("name") for x in projects if x.get("id") == active_pid), active_pid)
            return {"ok": True, "mode": "sync", "activeProjectId": active_pid, "projects": projects,
                    "spokenSummary": f"共有 {len(projects)} 个项目，当前在「{cur or '默认项目'}」" + (f"：{', '.join(names[:5])}。" if names else "。")}

        if action == "switch_project":
            pid, q = str(params.get("project_id") or "").strip(), str(params.get("query") or "").strip().lower()
            target = next((x for x in projects if x.get("id") == pid), None) if pid else None
            if target is None and q:
                target = next((x for x in projects if q in str(x.get("name") or "").lower() or q in str(x.get("id") or "").lower()), None)
            if target is None:
                return {"ok": False, "mode": "sync", "spokenSummary": f"没找到匹配的项目「{pid or q or '未指定'}」。"}
            self.config_store.update({"activeProjectId": target["id"]})
            await self._dispatch_ui_soft("ui.switch_project", {"project_id": target["id"]})
            return {"ok": True, "mode": "sync", "project": target, "spokenSummary": f"已切换到项目「{target.get('name') or target['id']}」。"}

        proj = self.config_store.get_project(str(params.get("project_id") or "").strip() or None)
        return await self._tool_workspace_sessions_cp_qa(action, cfg, proj, params)

    async def _tool_workspace_sessions_cp_qa(self, action: str, cfg: dict[str, Any], proj: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        pid = proj["id"]
        if action == "switch_session":
            sid, q = str(params.get("session_id") or "").strip(), str(params.get("query") or "").strip().lower()
            items = self.db.list_sessions(project_id=pid, limit=30)
            target = next((s for s in items if s.get("id") == sid), None) if sid else None
            if target is None and q:
                target = next((s for s in items if q in str(s.get("title") or "").lower()), None)
            if target is None:
                return {"ok": False, "mode": "sync", "spokenSummary": f"没找到匹配的会话「{sid or q or '未指定'}」。"}
            await self._dispatch_ui_soft("ui.switch_session", {"session_id": target["id"]})
            return {"ok": True, "mode": "sync", "session": target, "spokenSummary": f"已切换到会话「{target.get('title') or target['id']}」。"}
        return self._refuse("不支持此操作。")

    async def _tool_system(self, params: dict[str, Any]) -> dict[str, Any]:
        action = str(params.get("action") or "").strip()
        cfg = self.config_store.load()
        upd = dict((cfg.get("updater") or {}) if isinstance(cfg, dict) else {})
        if action.startswith("updater_"):
            from .updater import get_update_manager
            mgr = get_update_manager()
            if action == "updater_status":
                st = mgr.get_state(str(upd.get("repoUrl") or ""))
                cur, lat = st.get("currentVersion") or "", st.get("latestVersion") or ""
                has_new = bool(st.get("updateAvailable"))
                msg = f"当前版本 {cur}，检测到新版本 {lat}。" if has_new else f"当前版本 {cur}，已是最新状态。"
                return {"ok": True, "mode": "sync", "updater": st, "spokenSummary": msg}
            if action == "updater_check":
                if "include_prerelease" in params:
                    upd["includePrerelease"] = bool(params.get("include_prerelease"))
                st = await mgr.check(upd)
                try:
                    self.config_store.update({"updater": {"lastCheckedAt": int(time.time())}})
                except Exception:
                    pass
                has_new = bool(st.get("updateAvailable"))
                lat, cur = st.get("latestVersion") or "", st.get("currentVersion") or ""
                msg = f"发现新版本 {lat}（当前 {cur}），随时可以让我下载更新。" if has_new else f"已是最新版本 {cur}，无需更新。"
                return {"ok": True, "mode": "sync", "updater": st, "spokenSummary": msg}
        if action == "model_status":
            eng = dict((cfg.get("engine") or {}) if isinstance(cfg, dict) else {})
            prov, mdl = eng.get("provider") or "cli_agy", eng.get("model") or "默认模型"
            return {"ok": True, "mode": "sync", "engine": eng, "spokenSummary": f"当前主力引擎是 {prov}，模型为 {mdl}。"}
        return self._refuse("不支持此操作。")
