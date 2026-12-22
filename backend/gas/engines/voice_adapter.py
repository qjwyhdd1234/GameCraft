"""GameCraft AI-Native Voice Control Adapter Engine (Milestone 1 Core).

Provides a single unified brain for BOTH:
  - External real-time voice agents (Skydive / Freefall / Opensky / Open-Skydive / localdive)
    via `/mcp-voice/{token}`, `/api/voice-agent/*`, `/ws/voice-agent`, and `--voice-mcp-stdio`
  - Future built-in Dynamic Island voice (Milestone 3), with automatic mutual-exclusion
    arbitration (`externalVoiceActive` suppresses built-in mic so there is NEVER double-voice).

Exposes 9 ultra-lean semantic primitives (<2.5k tokens schema) with:
  - Unified dual-track response envelope (`spokenSummary <= 86 chars` + `spokenChoices` + `uiProjection`)
  - 3-tier Safety Policy (`copilot_safe` default, `copilot_auto`, `strict_ask`) with full voice
    confirmation + mandatory automatic pre-mutation checkpoints for instant voice undo
  - Single-writer turn coordination (auto-converts concurrent dispatch into live steer)
  - Live-tune baseline stack (instant revert) + unified chat timeline coalescing
  - Cursor ring buffer supporting both WebSocket push and long-poll MCP clients
"""

from __future__ import annotations

import asyncio
import base64
from collections import deque
import json
import math
from pathlib import Path
import re
import sys
import tempfile
import time
from typing import Any, Awaitable, Callable
import uuid

from ..agent.feature_builder import upsert_feature_plan
from ..agent.editor_tasks import EDITORS, edit_stage, read_stage, execute_forest_task
from .voice_navigation import (
    VOICE_CONTENT_PREVIEW_ACTIONS,
    VOICE_MUTATING_WORKBENCH_ACTIONS,
    VOICE_PURE_VIEW_ACTIONS,
    VOICE_UI_ACTIONS,
    VOICE_VIEW_ACTIONS,
    match_navigation,
)
from .intent_resolution import _extract_selected_part_name, resolve_intent
from ..config import APP_DATA_DIR, SNAPSHOTS_DIR, ConfigStore
from ..db import StudioDB
from .scene_transaction import (
    SceneTransactionManager,
    build_object_warm_lamp_options,
    extract_verifiable_props,
    parse_spoken_object_light_tweaks,
    resolve_scene_target,
)
from .live_tuning import (
    READ_LIGHTING_LUAU,
    TIME_OF_DAY_PRESETS,
    build_apply_lighting_luau,
    build_apply_studio_object_luau,
    build_apply_studio_ui_luau,
    build_list_studio_objects_luau,
    build_live_tuning_attr_luau,
    compress_quick_frame_to_data_url,
    patch_luau_config_param,
    save_evolution_record,
    scan_project_configs,
)
from .forest import denser, wants_forest
from .map_editor import editable_studio_id
from .op_registry import get_op_registry
from .spatial_studio import capture_studio_spatial_snapshot
from .studio_bridge import StudioBridge
from .voice_intent_engine import (
    apply_spoken_lighting_tweaks,
    build_voice_proposal,
    compile_proposal_to_spec,
    generate_proposal_option_images,
    sanitize_spoken_summary,
)

BroadcastFn = Callable[[dict[str, Any]], Awaitable[None]]

CLIENT_HEARTBEAT_TTL_SEC = 90.0
VALID_POLICIES = ("copilot_safe", "copilot_auto", "strict_ask")

# ---------------------------------------------------------------------------
# Ultra-Lean 9-Tool Voice MCP Schema (< 2.5k tokens total!)
# ---------------------------------------------------------------------------
VOICE_MCP_INSTRUCTIONS = (
    "你只负责界面导航、查看状态和转达请求。打开建模编辑器使用 ui.toggle_panel，panel=creator_workbench，tab=workbench。"
    "所有编辑、建模、写代码和内容生成必须调用 gamecraft_voice_dispatch，instruction 保留用户原话，禁止代写代码或构造部件参数。"
    "组合指令先打开页面，再派发编辑。地图森林方案选择用 gamecraft_voice_refine_or_commit。只按回执说明待确认、执行中、失败或完成。"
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
        "name": "gamecraft_voice_refine_or_commit",
        "description": "Select a map proposal card or submit the selected card to the background Agent after explicit user confirmation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "proposal_id": {"type": "string", "description": "Proposal ID (defaults to latest active proposal if omitted)."},
                "choice": {"type": "string", "description": "Option key: A, B, or C."},
                "tweaks": {"type": "string", "description": "Spoken refinements, e.g. '雾淡一半，加个风车'."},
                "mode": {"type": "string", "enum": ["preview", "refine", "commit", "cancel"], "default": "preview"},
                "want_images": {"type": "boolean", "default": False},
                "user_confirmed": {"type": "boolean", "default": False, "description": "True when user verbally confirmed execution."},
                "client_name": {"type": "string"},
            },
            "required": ["mode"],
        },
    },
    {
        "name": "gamecraft_voice_dispatch",
        "description": "Dispatch a clear game-dev task asynchronously to GameCraft's 8-domain engine (returns jobId immediately; auto-steers if a turn is already running).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "instruction": {"type": "string", "description": "Clear concrete dev instruction."},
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
        "description": "Mid-turn live steer, hard emergency stop, instant undo (baseline or checkpoint), or voice approve/reject of a pending confirmation.",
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
                    "description": "Control action to execute on the MyCraft app.",
                },
                "payload": {"type": "object", "description": "ui.toggle_panel: panel=creator_workbench, open=true, tab=map/workbench/entity/vfx. ui.workbench_action: action=" + ",".join(sorted(VOICE_PURE_VIEW_ACTIONS))},
            },
            "required": ["action"],
        },
    },
]


ENGINE_NEUTRAL_TOOLS = {
    "gamecraft_voice_observe", "gamecraft_voice_poll_status", "gamecraft_voice_request_human",
    "gamecraft_voice_control_ui", "gamecraft_voice_dispatch", "gamecraft_voice_steer_or_stop",
}


LOCAL_LIGHT_TARGET = re.compile(r"盏|台灯|吊灯|壁灯|路灯|灯泡|lamp|workspace[.]|(?:point|spot|surface)light", re.I)

LIGHTING_FIELDS = {
    "clockTime", "brightness", "exposure", "geographicLatitude", "globalShadows", "ambient", "outdoorAmbient",
    "atmoDensity", "atmoOffset", "atmoHaze", "atmoGlare", "atmoColor", "bloomIntensity", "bloomThreshold",
    "ccSaturation", "ccContrast", "ccBrightness",
}


def _object_matches(changes: dict[str, Any], before: dict[str, Any], after: dict[str, Any]) -> bool:
    if "color" in changes and str(after.get("color")).lower() != str(changes["color"]).lower():
        return False
    if "transparency" in changes and not math.isclose(after["transparency"], float(changes["transparency"]), abs_tol=0.0101):
        return False
    if "scale" in changes:
        if after.get("className") == "Model":
            if not math.isclose(after["scale"], changes["scale"], abs_tol=0.0011):
                return False
        elif not all(math.isclose(new, old * changes["scale"], abs_tol=0.025)
                     for old, new in zip(before["size"], after["size"], strict=True)):
            return False
    if "deltaPos" in changes:
        for axis, delta in enumerate(changes["deltaPos"]):
            if axis == 1 and changes.get("snapToGround"):
                continue
            if not math.isclose(after["pos"][axis], before["pos"][axis] + delta, abs_tol=0.011):
                return False
    if "yawDeg" in changes and abs(math.remainder(after["rotDeg"][1] - changes["yawDeg"], 360)) > 0.11:
        return False
    return not changes.get("snapToGround") or before["pos"][1] != after["pos"][1]


def _lighting_matches(patch: dict[str, Any], actual: Any) -> bool:
    if not isinstance(actual, dict) or actual.get("ok") is not True or not patch:
        return False
    for key, expected in patch.items():
        for prefix, flag in (("atmo", "hasAtmosphere"), ("cc", "hasColorCorrection"), ("bloom", "hasBloom")):
            if key.startswith(prefix) and actual.get(flag) is False:
                return False
        observed = actual.get(key)
        if isinstance(expected, bool):
            if observed is not expected:
                return False
        elif isinstance(expected, (int, float)):
            tolerance = 0.1 if key == "geographicLatitude" else (0.001 if key in ("atmoDensity", "atmoOffset") else 0.01)
            if type(observed) not in (int, float) or not math.isclose(expected, observed, abs_tol=tolerance + 1e-6):
                return False
        elif not isinstance(observed, str) or observed.lower() != str(expected).lower():
            return False
    return True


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
        self._seen_proposal_titles: list[str] = []
        self.map_editor = None
        self.m4_builder: Any = None
        self._checkpoint_context = None
        self._approvals: dict[str, dict[str, Any]] = {}
        self._human_actions: dict[str, dict[str, Any]] = {}
        self._jobs: dict[str, dict[str, Any]] = {}
        self._job_tasks: dict[str, asyncio.Task[Any]] = {}
        self._editor_steering = {}
        self._recent_calls: deque[dict[str, Any]] = deque(maxlen=24)
        self._handoff_turns: deque[dict[str, Any]] = deque(maxlen=16)
        self._onboarding_state: dict[str, Any] = {"active": False, "step": "", "hostedByExternal": False, "suggestedScript": "", "availableActions": []}

        # Undo baseline stack for live tuning (lighting / object / config)
        self._scene_tx: SceneTransactionManager | None = SceneTransactionManager(APP_DATA_DIR)
        self._tune_baselines: list[dict[str, Any]] = []
        self._last_auto_checkpoint_id: str = ""
        self._last_tune_burst_at: float = 0.0
        self._tune_burst_notes: list[str] = []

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
            {"id": jid, "goal": str(j.get("goal") or "")[:80], "status": j.get("status")}
            for jid, j in getattr(self, '_jobs', {}).items() if j.get("status") in ("queued", "running")
        ]
        pending_approvals = [
            {"id": aid, "summary": str(a.get("summary") or "")[:80]}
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
            "hasUndoBaseline": bool(self._tune_baselines or self._last_auto_checkpoint_id),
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
            entry = Path(__file__).resolve().parents[3] / "dreamcraft_entry.py"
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
            elif tool_name in ("gamecraft_voice_explore_intent", "gamecraft_voice_tune_live", "gamecraft_voice_dispatch"):
                instruction = params.get("instruction") or params.get("utterance") or params.get("tweaks")
                result = await self._tool_dispatch({"instruction": instruction, "if_busy": "reject"}, caller)
            elif tool_name == "gamecraft_voice_refine_or_commit":
                active = self._proposals.get(self._active_proposal_id) or {}
                if active.get("brainMode") != "forest":
                    result = self._refuse("没有可提交的地图方案，请把修改要求交给后台 Agent。")
                else:
                    result = await self._tool_refine_or_commit(params, caller)
            elif tool_name == "gamecraft_voice_direct_view":
                result = await self._tool_direct_view(params)
            elif tool_name == "gamecraft_voice_steer_or_stop":
                action = str(params.get("action") or "").strip().lower()
                if action == "undo" and (self._modeling_open() or not self._tune_baselines or self._tune_baselines[-1].get("kind") != "forest"):
                    result = self._refuse("请在建模预览或工作台中点击对应的撤销按钮，未回滚项目。")
                elif action not in ("approve", "reject", "stop", "steer", "undo"):
                    result = self._refuse("语音不能直接执行此操作。")
                else:
                    result = await self._tool_steer_or_stop(params, caller)
            elif tool_name == "gamecraft_voice_request_human":
                result = await self._tool_request_human(params, caller)
            elif tool_name == "gamecraft_voice_poll_status":
                result = await self._tool_poll_status(params)
            elif tool_name in ("gamecraft_voice_control_ui", "mycraft_voice_control_ui", "gamecraft_app_control"):
                result = await self._tool_control_ui(params)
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
        active_prop = getattr(self, '_proposals', {}).get(getattr(self, '_active_proposal_id', ''))
        if active_prop and active_prop.get("status") == "dismissed":
            active_prop = None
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
        prop_txt = f"，画布正开着方案台（可选 A/B/C）" if active_prop else ""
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
                    "scope": active_prop["scope"],
                    "status": active_prop["status"],
                    "options": [{"key": o["key"], "title": o["title"]} for o in active_prop.get("options") or []],
                }
                if active_prop
                else None
            ),
            "pendingApprovals": [{"id": a["id"], "title": a["title"], "allowVoiceConfirm": True} for a in pending_approvals],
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
            data["hasUndoBaseline"] = bool(self._tune_baselines or self._last_auto_checkpoint_id)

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

    # ------------------------------------------------------------------
    # 2) gamecraft_voice_explore_intent
    # ------------------------------------------------------------------
    async def _pin_scene_object(self, studio_id: str, snapshot: dict) -> dict | None:
        """Only give an ID to a uniquely resolved object. Scene discovery is read-only."""
        if snapshot.get("objectId"):
            return snapshot
        path = str(snapshot.get("path") or "")
        if not path.startswith("Workspace."):
            return None
        script = build_list_studio_objects_luau(target_path=path, limit=1, assign_ids=True)
        result = await self.studio_bridge.execute_luau(script, studio_id=studio_id, timeout=8.0)
        item = result.get("focused") if isinstance(result, dict) and result.get("ok") else None
        if not isinstance(item, dict) or not item.get("objectId") or item.get("path") != path:
            return None
        if item.get("className") != snapshot.get("className") or extract_verifiable_props(item) != extract_verifiable_props(snapshot):
            return None
        return item

    async def _tool_explore_intent(self, params: dict[str, Any], caller: str) -> dict[str, Any]:
        if not self._uses_roblox():
            return {"ok": False, "mode": "sync", "spokenSummary": "当前引擎尚未接入实机方案预览。"}
        utterance = str(params.get("utterance") or "").strip()
        if not utterance:
            return {"ok": False, "mode": "sync", "spokenSummary": "请告诉我你大概想要的感觉或想法。"}

        scope = str(params.get("scope") or "auto").strip().lower()
        forest = wants_forest(utterance)
        if forest:
            scope = "layout"
        target_oid = str(params.get("target_object_id") or "").strip()
        target_path_param = str(params.get("target_path") or "").strip()
        target_query = str(params.get("target") or utterance).strip()
        if not forest and (scope == "object" or target_oid or target_path_param or
                (scope == "auto" and "方案" in utterance and LOCAL_LIGHT_TARGET.search(utterance))):
            proj, sid = self._active_project_and_session()
            studios = await self.studio_bridge.list_studios(poll_attempts=1, poll_delay=0.06)
            if len(studios) != 1:
                return {"ok": False, "mode": "sync", "spokenSummary": "请先确认唯一的 Studio 场景。"}
            studio_id = str(studios[0]["id"])
            luau = build_list_studio_objects_luau(query="", target_path=target_path_param, limit=60, target_object_id=target_oid, assign_ids=False)
            found = await self.studio_bridge.execute_luau(luau, studio_id=studio_id, timeout=8.0)
            objs = list(found.get("objects") or []) if isinstance(found, dict) and found.get("ok", True) else []
            if isinstance(found, dict) and (target_oid or target_path_param):
                objs = [found["focused"]] if found.get("ok") and isinstance(found.get("focused"), dict) else []
            elif isinstance(found, dict) and found.get("truncated"):
                return {"ok": False, "mode": "sync", "spokenSummary": "候选太多，请先点选具体灯具。"}
            resolved = resolve_scene_target(objs, target_query, target_object_id=target_oid, target_path=target_path_param)
            if not resolved.get("ok"):
                return {"ok": False, "mode": "sync", "spokenSummary": "目标灯具不唯一或未找到，请先确认具体灯具。", "data": resolved}
            target_snap = resolved["target"]
            if not isinstance(target_snap.get("light"), dict):
                return {"ok": False, "mode": "sync", "spokenSummary": "选中的物体没有光源组件，未生成调光方案。"}
            if self._scene_context() != [str(proj["id"]), str(sid)]:
                return {"ok": False, "spokenSummary": "当前项目已切换，请重新选择。"}
            target_snap = await self._pin_scene_object(studio_id, target_snap)
            if not target_snap or self._scene_context() != [str(proj["id"]), str(sid)]:
                return {"ok": False, "mode": "sync", "spokenSummary": "无法锁定原目标，请重新选择。"}
            options = build_object_warm_lamp_options(target_snap, utterance)
            tx = self._get_scene_tx().begin_proposal(studio_id=studio_id, target_snapshot=target_snap, options=options, label=utterance[:60])
            proposal = {
                "id": f"prop_{tx['txId']}", "scope": "object", "sceneTxId": tx["txId"], "studioId": studio_id,
                "projectId": str(proj["id"]), "sessionId": sid, "targetObjectId": tx["objectId"],
                "targetPath": tx["path"], "utterance": utterance, "options": options, "status": "ready",
                "spokenSummary": f"已锁定「{target_snap.get('name') or '目标灯具'}」，准备了 3 个暖光方案 A/B/C，可先预览再确认。",
            }
            self._proposals[proposal["id"]] = proposal
            self._active_proposal_id = proposal["id"]
            await self._emit_ui({"type": "voice_proposal", "proposal": proposal, "focusPane": "spatial"})
            await self._push_voice_event("proposal_ready", {"proposal": proposal})
            return {
                "ok": True, "mode": "sync", "spokenSummary": proposal["spokenSummary"],
                "spokenChoices": [{"key": o["key"], "label": o["title"], "tagline": o.get("tagline", ""), "canLivePreview": True} for o in options],
                "data": {"proposal": proposal, "transaction": tx},
                "uiProjection": {"pane": "spatial", "proposalId": proposal["id"]},
            }
        if scope in ("auto", "atmosphere") and LOCAL_LIGHT_TARGET.search(utterance):
            return {"ok": False, "mode": "sync", "spokenSummary": "请先选定要调整的灯具，已保留全局光照。"}
        want_images = bool(params.get("want_images", False))
        custom_options = params.get("custom_options") if isinstance(params.get("custom_options"), list) else None

        proj, sid = self._active_project_and_session()
        if forest:
            try:
                studios = await self.studio_bridge.list_studios(poll_attempts=1, poll_delay=0.06)
            except Exception:
                studios = []
            studio_id = editable_studio_id(studios)
            current_lighting = None
        else:
            studio_id, current_lighting = await self._read_lighting_safe()
        if self._scene_context() != [str(proj["id"]), str(sid)]:
            return self._refuse("项目或会话已切换，请重新提出需求。")

        # Capture brief context summary from recent messages for grounded creative divergence
        recent_msgs = self.db.list_messages(sid, limit=4)
        ctx_bits = [str(m.get("content") or "")[:90] for m in recent_msgs if m.get("content")]
        context_summary = " | ".join(ctx_bits[-3:])

        cp = getattr(self, "control_plane", None)
        wb_ctx = (cp.ui_state.get("creatorWorkbench") if cp and isinstance(cp.ui_state, dict) else None) or {}
        in_mod = bool(wb_ctx.get("open")) and str(wb_ctx.get("activeEditor") or "") == "workbench"
        if in_mod and wb_ctx.get("stageTitle"):
            context_summary = f"建模编辑器当前展示：{wb_ctx['stageTitle']} | {context_summary}"
        if self._active_proposal_id:
            old_p = self._proposals.get(self._active_proposal_id)
            if isinstance(old_p, dict):
                old_p["status"] = "dismissed"
            self._active_proposal_id = ""
            await self._emit_ui({"type": "voice_proposal", "proposal": None})

        proposal = await build_voice_proposal(
            cfg_store=self.config_store,
            utterance=utterance,
            scope=scope,
            project_name=str(proj.get("name") or "Roblox 项目"),
            context_summary=context_summary,
            current_lighting=current_lighting,
            custom_options=custom_options,
            source_client=caller,
            avoid_titles=list(self._seen_proposal_titles),
            in_modeling_editor=in_mod,
        )
        for _o in proposal.get("options") or []:
            _t = str(_o.get("title") or "").strip()
            if _t and _t not in self._seen_proposal_titles:
                self._seen_proposal_titles.append(_t)
        self._seen_proposal_titles = self._seen_proposal_titles[-24:]
        proposal["projectId"] = str(proj["id"])
        proposal["sessionId"] = sid

        if self._scene_context() != [str(proj["id"]), str(sid)]:
            return self._refuse("项目或会话已切换，请重新提出需求。")
        if studio_id:
            proposal["studioId"] = studio_id
        elif forest:
            proposal["outcome"] = "仅展示方案，尚未连接唯一 Studio 工程。连接后请重新生成。"
            proposal["spokenSummary"] = proposal["outcome"]

        self._proposals[proposal["id"]] = proposal
        self._active_proposal_id = proposal["id"]

        target_pane = "spatial" if proposal["scope"] == "atmosphere" or proposal["brainMode"] == "forest" else "canvas"
        await self._emit_ui({"type": "voice_proposal", "proposal": proposal, "focusPane": target_pane})
        await self._push_voice_event("proposal_ready", {"proposal": proposal})

        # Optional opt-in background concept thumbnail generation (quota-safe)
        if want_images and proposal["scope"] != "atmosphere" and proposal["brainMode"] != "forest":
            async def _bg_gen() -> None:
                async def _on_upd(updated: dict[str, Any]) -> None:
                    await self._emit_ui({"type": "voice_proposal", "proposal": updated})
                    await self._push_voice_event("proposal_updated", {"proposalId": updated["id"], "proposal": updated})

                await generate_proposal_option_images(
                    cfg_store=self.config_store,
                    proposal=proposal,
                    on_update=_on_upd,
                )

            asyncio.create_task(_bg_gen(), name=f"GAS-VoicePropImg-{proposal['id']}")

        return {
            "ok": True,
            "mode": "sync",
            "spokenSummary": proposal["spokenSummary"],
            "spokenChoices": [
                {
                    "key": o["key"],
                    "label": o["title"],
                    "tagline": o.get("tagline", ""),
                    "canLivePreview": bool(o.get("canLivePreview")),
                }
                for o in proposal["options"]
            ],
            "data": {"proposal": proposal},
            "uiProjection": {"pane": target_pane, "proposalId": proposal["id"]},
        }

    # ------------------------------------------------------------------
    # 3) gamecraft_voice_refine_or_commit
    # ------------------------------------------------------------------
    async def _tool_refine_or_commit(self, params: dict[str, Any], caller: str) -> dict[str, Any]:
        pid = str(params.get("proposal_id") or self._active_proposal_id or "").strip()
        proposal = self._proposals.get(pid)
        if not proposal:
            return {"ok": False, "mode": "sync", "spokenSummary": "当前没有打开的方案台，先说说你想要的方向吧。"}

        if pid != self._active_proposal_id or proposal.get("status") in ("dismissed", "cancelled", "undone", "partially_undone"):
            return self._refuse("方案已失效，请使用最新方案。")
        if [str(proposal.get("projectId")), str(proposal.get("sessionId"))] != self._scene_context():
            return self._refuse("项目或会话已切换，请在当前项目重新选择。")
        if (proposal.get("brainMode") == "forest" and proposal.get("status") == "committed"
                and params.get("mode") == "refine" and denser(str(params.get("tweaks") or ""))):
            return await self._add_trees(caller)
        if (proposal.get("status") == "awaiting_approval"
                and str(params.get("mode") or "").strip().lower() == "commit"
                and bool(params.get("user_confirmed", False))):
            pending = next(
                (a for a in self._approvals.values() if a.get("proposalId") == pid and a.get("status") == "pending"),
                None,
            )
            if pending:
                return await self.resolve_approval(approval_id=str(pending["id"]), approved=True, via="voice")
        if proposal.get("status") in ("running", "committed", "awaiting_approval", "unverified") or proposal.get("submitting"):
            return self._refuse(proposal.get("outcome") or "已受理这套方案，请勿重复提交。")
        proposal["submitting"] = True
        try:
            return await self._apply_choice(proposal, params, caller)
        finally:
            proposal.pop("submitting", None)

    @staticmethod
    def _refuse(message):
        return {"ok": False, "mode": "sync", "spokenSummary": message}

    async def _apply_choice(self, proposal, params, caller):
        mode = str(params.get("mode") or "preview").strip().lower()
        choice = str(params.get("choice") or proposal.get("selectedKey") or proposal.get("previewingKey") or ("" if proposal.get("brainMode") == "forest" else "A")).strip().upper()
        tweaks = str(params.get("tweaks") or "").strip()
        want_images = bool(params.get("want_images", False))
        user_confirmed = bool(params.get("user_confirmed", False))

        opt = next((o for o in proposal.get("options") or [] if str(o.get("key") or "").upper() == choice), None)
        if mode not in ("commit", "cancel", "preview", "refine") or (not opt and mode != "cancel"):
            return self._refuse("请先选择方案 A、B 或 C。" if not choice else "无法识别方案或动作，请重新选择。")
        if proposal.get("brainMode") == "forest":
            if mode == "cancel":
                proposal.update(status="cancelled", outcome="已取消，未种植。")
                await self._emit_ui({"type": "voice_proposal", "proposal": proposal})
                return {"ok": True, "mode": "sync", "spokenSummary": proposal["outcome"]}
            proposal.update(selectedKey=choice, updatedAt=int(time.time()))
            if mode != "commit":
                proposal.update(status="previewing", previewingKey=choice,
                                outcome=f"选中 {choice} · {opt['title']}，尚未种植。说确认执行或点就选这个。")
                await self._emit_ui({"type": "voice_proposal", "proposal": proposal, "focusPane": "spatial"})
                return {"ok": True, "mode": "sync", "spokenSummary": proposal["outcome"], "data": {"proposal": proposal}}
            if not proposal.get("studioId"):
                return self._refuse("生成方案时未连接唯一 Studio 工程，请连接后重新生成方案。")
            if tweaks and not re.fullmatch(r"(?:我|就|请|那|用|选|选择|方案|采用|确认|开始|执行|开工|提交|做|这个|第三个|第二个|第一个|第[一二三]套|[abcABC]|[，。！,!.\s])+", tweaks):
                return self._refuse("这套种植方案无法直接应用额外要求，请重新描述需要的场景。")
            proposal["previewingKey"] = ""
            return await self._dispatch_or_gate(
                instruction=opt["specSummary"], domain="map_level", title=f"种植 {choice} · {opt['title']}",
                caller=caller, user_confirmed=user_confirmed, proposal=proposal, if_busy="reject")
        if mode == "cancel" and not proposal.get("sceneTxId"):
            return {"ok": False, "mode": "sync", "spokenSummary": "该方案不支持对象预览取消。"}
        if proposal.get("sceneTxId") and [str(proposal["projectId"]), str(proposal["sessionId"])] != self._scene_context():
            return {"ok": False, "mode": "sync", "spokenSummary": "项目或会话已切换，请重新选择。"}

        proposal["selectedKey"] = choice
        if tweaks:
            prev_tw = str(proposal.get("tweaks") or "").strip()
            proposal["tweaks"] = f"{prev_tw}；{tweaks}" if prev_tw else tweaks
        proposal["updatedAt"] = int(time.time())

        # Object-level scene transaction proposal (preview / commit / cancel)
        if proposal.get("scope") == "object" and proposal.get("sceneTxId"):
            tx_id = str(proposal["sceneTxId"])
            mgr = self._get_scene_tx()
            if mode == "cancel":
                res = await mgr.cancel(self.studio_bridge, tx_id)
                proposal["status"] = "cancelled" if res.get("ok") else proposal.get("status", "ready")
                await self._emit_ui({"type": "voice_proposal", "proposal": proposal, "focusPane": "spatial"})
                return {
                    "ok": bool(res.get("ok")),
                    "mode": "sync",
                    "spokenSummary": "已取消预览并恢复灯具原状。" if res.get("ok") else f"取消失败：{res.get('error') or '未能恢复原状'}",
                    "data": {"proposal": proposal, **res},
                    "uiProjection": {"pane": "spatial", "proposalId": proposal["id"]},
                }
            if mode in ("preview", "refine"):
                res = await mgr.preview(self.studio_bridge, tx_id, choice, extra_tweaks=tweaks)
                if not res.get("ok"):
                    return {"ok": False, "mode": "sync", "spokenSummary": res.get("error") or "无法确认预览结果，请检查现场。", "data": {"proposal": proposal, **res}}
                proposal["previewingKey"] = choice
                proposal["status"] = "previewing"
                await self._emit_ui({"type": "voice_proposal", "proposal": proposal, "focusPane": "spatial"})
                await self._push_voice_event("proposal_previewed", {"proposalId": proposal["id"], "choice": choice, "studioApplied": True})
                return {
                    "ok": True,
                    "mode": "sync",
                    "spokenSummary": f"实机已显示方案 {choice}「{opt.get('title')}」，可继续微调或确认落地。",
                    "data": {"proposal": proposal, "studioApplied": True, **res},
                    "uiProjection": {"pane": "spatial", "proposalId": proposal["id"]},
                }
            res = await mgr.commit(self.studio_bridge, tx_id, option_key=choice)
            if not res.get("ok"):
                return {"ok": False, "mode": "sync", "spokenSummary": res.get("error") or "无法确认提交结果，请检查现场。", "data": {"proposal": proposal, **res}}
            proposal["status"] = "committed"
            if not res.get("alreadyCommitted"):
                self._push_tune_baseline("scene_tx", {"txId": tx_id}, f"物体方案 {choice} 落地前基线")
            await self._emit_ui({"type": "voice_proposal", "proposal": proposal, "focusPane": "spatial"})
            await self._push_voice_event("proposal_committed", {"proposalId": proposal["id"], "choice": choice})
            return {
                "ok": True,
                "mode": "sync",
                "spokenSummary": f"已核对并落地灯具方案 {choice}「{opt.get('title')}」，随时可撤回。",
                "data": {"proposal": proposal, "studioApplied": True, **res},
                "uiProjection": {"pane": "spatial", "proposalId": proposal["id"]},
            }

        # Mode A: Live Studio preview (atmosphere / lighting presets)
        if mode == "preview":
            lpatch = opt.get("lightingPatch")
            if isinstance(lpatch, dict):
                final_patch = apply_spoken_lighting_tweaks(lpatch, str(proposal.get("tweaks") or ""))
                applied = await self._apply_lighting_live(final_patch, label=f"预览方案 {choice} · {opt.get('title')}", proposal=proposal)
                if not applied:
                    return {"ok": False, "mode": "sync", "spokenSummary": "未能验证预览结果，请检查实机连接和灯光参数。",
                            "data": {"proposal": proposal, "studioApplied": False}}
                proposal["previewingKey"] = choice
                proposal["status"] = "previewing"
                await self._emit_ui({"type": "voice_proposal", "proposal": proposal, "focusPane": "spatial"})
                await self._push_voice_event("proposal_previewed", {"proposalId": proposal["id"], "choice": choice, "studioApplied": applied})
                spoken = f"实机已显示方案 {choice}「{opt.get('title')}」，可以确认或继续微调。"
                return {
                    "ok": True,
                    "mode": "sync",
                    "spokenSummary": spoken,
                    "data": {"proposal": proposal, "studioApplied": applied, "appliedPatch": final_patch},
                    "uiProjection": {"pane": "spatial", "proposalId": proposal["id"]},
                }

            # Non-lighting proposal preview -> highlight on canvas (+ optional image generation)
            proposal["previewingKey"] = choice
            proposal["status"] = "previewing"
            await self._emit_ui({"type": "voice_proposal", "proposal": proposal, "focusPane": "canvas"})
            if want_images:
                asyncio.create_task(self._run_proposal_images(proposal))
                spoken = f"已聚焦方案 {choice}「{opt.get('title')}」，正在后台补充概念小图，稍后自动铺到画布。"
            else:
                spoken = f"已聚焦方案 {choice}「{opt.get('title')}」：{opt.get('tagline', '')}。确认就按这个开工，或者说说想怎么微调。"
            return {
                "ok": True,
                "mode": "sync",
                "spokenSummary": spoken,
                "data": {"proposal": proposal},
                "uiProjection": {"pane": "canvas", "proposalId": proposal["id"]},
            }

        # Mode B: Refine without executing yet
        if mode == "refine":
            if want_images:
                asyncio.create_task(self._run_proposal_images(proposal))
            await self._emit_ui({"type": "voice_proposal", "proposal": proposal})
            await self._push_voice_event("proposal_refined", {"proposalId": proposal["id"], "choice": choice, "tweaks": proposal.get("tweaks", "")})
            return {
                "ok": True,
                "mode": "sync",
                "spokenSummary": f"已把你的微调记到方案 {choice}「{opt.get('title')}」里，准备好了直接说确认开工。",
                "data": {"proposal": proposal},
                "uiProjection": {"pane": "unchanged", "proposalId": proposal["id"]},
            }

        # Mode C: Commit -> Compile Spec & Dispatch (subject to safety policy)
        spec = compile_proposal_to_spec(proposal, choice, tweaks="")
        # If it's a pure lighting proposal with no extra gameplay/code tweaks, apply directly as fast commit!
        if spec.get("lightingPatch") and proposal.get("scope") == "atmosphere" and not re.search(r"(加|做|建|写|脚本|玩法|模型|风车|蘑菇)", spec.get("tweaks") or ""):
            checkpoint = await self._create_auto_checkpoint(f"语音光影确认前 · {spec['choiceTitle']}")
            if not checkpoint:
                return {"ok": False, "mode": "sync", "spokenSummary": "未能创建检查点，已暂停提交。"}
            applied = await self._apply_lighting_live(spec["lightingPatch"], label=f"确认方案 {choice} · {spec['choiceTitle']}", proposal=proposal)
            if not applied:
                return {"ok": False, "mode": "sync", "spokenSummary": "实机没有确认灯光结果，方案未标记为已提交。",
                        "data": {"proposal": proposal, "studioApplied": False}}
            proposal["status"] = "committed"
            await self._emit_ui({"type": "voice_proposal", "proposal": proposal})
            await self._push_voice_event("proposal_committed", {"proposalId": proposal["id"], "choice": choice})
            self._append_voice_timeline_note(
                proposal.get("sessionId") or "",
                f"已通过语音确认并应用实机光影方案 **{choice} · {spec['choiceTitle']}**"
                + (f"（微调：{spec['tweaks']}）" if spec["tweaks"] else "")
                + "。随时喊「撤回」可恢复原貌。",
            )
            return {
                "ok": True,
                "mode": "sync",
                "spokenSummary": f"已在实机核对方案 {choice}「{spec['choiceTitle']}」的灯光参数。",
                "data": {"spec": spec, "proposal": proposal, "studioApplied": applied},
                "uiProjection": {"pane": "spatial", "proposalId": proposal["id"]},
            }

        # Full development spec -> route through dispatch + safety gate
        return await self._dispatch_or_gate(
            instruction=spec["instruction"],
            domain=spec["domainId"],
            title=f"执行方案 {choice} · {spec['choiceTitle']}",
            caller=caller,
            user_confirmed=user_confirmed,
            proposal=proposal,
            build_steps=spec.get("steps"),
            if_busy="steer",
        )

    async def _run_proposal_images(self, proposal: dict[str, Any]) -> None:
        async def _on_upd(updated: dict[str, Any]) -> None:
            await self._emit_ui({"type": "voice_proposal", "proposal": updated})
            await self._push_voice_event("proposal_updated", {"proposalId": updated["id"], "proposal": updated})

        await generate_proposal_option_images(
            cfg_store=self.config_store,
            proposal=proposal,
            on_update=_on_upd,
        )

    # ------------------------------------------------------------------
    # 4) gamecraft_voice_dispatch
    # ------------------------------------------------------------------
    def _visible_editor(self):
        state = getattr(getattr(self, "control_plane", None), "ui_state", {}) or {}
        context = state.get("creatorWorkbench") or {}
        for editor in EDITORS:
            if f"creator_workbench:{editor}" in (state.get("openPanels") or []):
                return editor
        if context.get("open") and context.get("activeEditor") in EDITORS:
            return context["activeEditor"]
        return None

    def _modeling_open(self):
        return self._visible_editor() in ("workbench", "vfx", "entity")

    @staticmethod
    def _instruction_wants_modeling_edit(instruction: str) -> bool:
        """Distinguish pure transfer requests ('拉到/放到建模编辑器') from transfer + edit requests."""
        cleaned = re.sub(
            r"(?:带到|拉到|拉进|放到|放进|拿到|拖到|导入|载入|加载|移到|送到).{0,10}(?:建模|模型编辑器)",
            " ",
            instruction or "",
        )
        cleaned = re.sub(r"(?:带到|拉到|拉进|放到|放进|拿到|拖到|导入|载入|加载|移到|送到)", " ", cleaned)
        return bool(
            re.search(
                r"改|调|修|换|拉长|拉宽|拉高|拉扁|拉大|拉小|拉伸|缩|放大|放小|放宽|放高|加|减|变|涂|染|薄|厚|宽|窄|高|矮|圆|尖|扁|亮|暗|色|灯罩|底座|立柱|树冠|树干|重做|精修|优化",
                cleaned,
            )
        )

    async def _maybe_transfer_map_target_to_modeling(
        self, instruction: str
    ) -> tuple[bool, dict[str, Any] | None, bool, dict[str, str] | None]:
        """Detect map-object-to-modeling transfer requests, pin the Studio target, and load it into the Modeling Editor.

        Returns (handled_transfer, early_return_or_error, should_continue_stage_edit, expected_target).
        """
        has_transfer_verb = bool(re.search(
            r"(?:带到|拉到|拉进|放到|放进|拿到|拖到|导入|载入|加载|移到|送到).{0,10}(?:建模|模型编辑器)|(?:地图里|地图上|场景里).{0,12}(?:建模|模型编辑器)|Workspace\.",
            instruction,
        ))
        if not has_transfer_verb:
            return False, None, False, None
        if not self._uses_roblox():
            return True, self._refuse("当前引擎尚未接入地图物件带入建模编辑器。"), False, None
        if not self.control_plane:
            return True, self._refuse("工作台未连接，无法把地图物件带入建模编辑器。"), False, None
        studios = await self.studio_bridge.list_studios(poll_attempts=1, poll_delay=0.06)
        if len(studios) != 1:
            return True, self._refuse("请先连接唯一的 Roblox Studio 场景。"), False, None
        wants_selection = bool(re.search(r"当前选中|已选中|选好的|选中的对象|选中的模型|选中的物体|当前选择", instruction))
        if wants_selection:
            opened = await self._tool_control_ui({"action": "ui.toggle_panel", "payload": {
                "panel": "creator_workbench", "open": True, "tab": "workbench"}})
            if not opened.get("ok"):
                return True, opened, False, None
            load_payload = {"action": "load_studio_target", "useSelection": True, "path": "", "objectId": ""}
            if "_tool_control_ui" in self.__dict__:
                loaded = await self._tool_control_ui({"action": "ui.workbench_action", "payload": load_payload})
            else:
                loaded = await self._confirmed_ui("ui.workbench_action", load_payload)
            if not loaded.get("ok"):
                return True, loaded, False, None
            if not self._instruction_wants_modeling_edit(instruction):
                return True, {
                    "ok": True,
                    "mode": "sync",
                    "spokenSummary": "已把 Studio 当前选中对象载入建模编辑器，可以直接说想精修哪个部件。",
                    "data": {"useSelection": True},
                    "uiProjection": {"pane": "spatial"},
                }, False, None
            loaded_target = {
                "objectId": str((loaded.get("data") or {}).get("targetObjectId") or ""),
                "path": str((loaded.get("data") or {}).get("targetPath") or ""),
            }
            return True, None, True, loaded_target
        studio_id = str(studios[0]["id"])
        luau = build_list_studio_objects_luau(query="", limit=60, assign_ids=False)
        found = await self.studio_bridge.execute_luau(luau, studio_id=studio_id, timeout=8.0)
        objs = list(found.get("objects") or []) if isinstance(found, dict) and found.get("ok", True) else []
        if isinstance(found, dict) and found.get("truncated"):
            return True, self._refuse("场景候选物件过多，请先在地图画面点选具体物件后再进入建模编辑器。"), False, None
        resolved = resolve_scene_target(objs, instruction)
        if not resolved.get("ok"):
            return True, {
                "ok": False,
                "mode": "sync",
                "spokenSummary": "地图目标不唯一或未找到，请先确认具体物件后再带入建模编辑器。",
                "data": resolved,
            }, False, None
        pinned = await self._pin_scene_object(studio_id, resolved["target"])
        if not pinned:
            return True, self._refuse("无法锁定该地图物件，请先在 Studio 中确认目标。"), False, None
        opened = await self._tool_control_ui({"action": "ui.toggle_panel", "payload": {
            "panel": "creator_workbench", "open": True, "tab": "workbench"}})
        if not opened.get("ok"):
            return True, opened, False, None
        load_payload = {"action": "load_studio_target", "path": pinned.get("path") or "", "objectId": pinned.get("objectId") or ""}
        if "_tool_control_ui" in self.__dict__:
            loaded = await self._tool_control_ui({"action": "ui.workbench_action", "payload": load_payload})
        else:
            loaded = await self._confirmed_ui("ui.workbench_action", load_payload)
        if not loaded.get("ok"):
            return True, loaded, False, None
        if not self._instruction_wants_modeling_edit(instruction):
            return True, {
                "ok": True,
                "mode": "sync",
                "spokenSummary": f"已把「{pinned.get('name') or '目标物件'}」载入建模编辑器，可以直接说想精修哪个部件。",
                "data": {"target": pinned},
                "uiProjection": {"pane": "spatial"},
            }, False, None
        return True, None, True, {
            "objectId": str(pinned.get("objectId") or ""),
            "path": str(pinned.get("path") or ""),
        }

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

    async def _run_deterministic_stage_job(
        self,
        payload: dict[str, Any],
        instruction: str,
        caller: str,
        intent_res: dict[str, Any],
    ) -> dict[str, Any]:
        if any(active.get("status") == "running" for active in self._jobs.values()):
            return self._refuse("已有任务在执行，未重复提交。")
        proj, sid = self._active_project_and_session()
        job_id = f"vj_{uuid.uuid4().hex[:8]}"
        job = {
            "id": job_id,
            "title": instruction[:60],
            "domain": "workbench_modeling",
            "stageEdit": True,
            "deterministic": True,
            "editor": "workbench",
            "action": str(payload.get("action") or ""),
            "caller": caller,
            "projectId": str((proj or {}).get("id") or ""),
            "sessionId": str(sid or ""),
            "startedAt": int(time.time()),
            "finishedAt": 0,
            "status": "running",
            "stage": "正在执行确定性建模舞台动作",
            "summary": "",
        }
        self._jobs[job_id] = job
        await self._emit_ui({"type": "voice_status", "voice": self.status()})
        await self._push_voice_event("job_started", {"job": dict(job)})
        action_name = str(payload.get("action") or "")
        if action_name in ("model_mirror_part", "model_duplicate_part"):
            wb_ctx = self._collect_intent_context()[0]
            wb_open = wb_ctx.get("open") is not False
            sel = _extract_selected_part_name(wb_ctx) if wb_open else ""
            stage_parts = wb_ctx.get("stageParts")
            if sel and isinstance(stage_parts, list) and len(stage_parts) > 0:
                part_names = {
                    str(p.get("name") or "").strip() if isinstance(p, dict) else str(p or "").strip()
                    for p in stage_parts
                }
                if sel not in part_names:
                    sel = ""
            if not wb_open or not sel:
                msg = (
                    "建模工作台当前未打开，请先打开工作台并选中需要操作的部件。"
                    if not wb_open
                    else "你还没有选中需要操作的部件，请先点选一个部件，或者告诉我要操作哪个部分。"
                )
                job["finishedAt"] = int(time.time())
                job["status"] = "needs_clarification"
                job["stage"] = "需要明确目标"
                job["summary"] = msg
                await self._emit_ui({"type": "voice_status", "voice": self.status()})
                await self._push_voice_event(
                    "job_done",
                    {"jobId": job_id, "ok": False, "needsClarification": True, "spokenSummary": msg, "job": dict(job)},
                )
                return {
                    "ok": False,
                    "mode": "sync",
                    "status": "needs_clarification",
                    "needsClarification": True,
                    "jobId": job_id,
                    "spokenSummary": msg,
                    "data": {"job": dict(job), "deterministic": True, "needsClarification": True, "intentResolution": intent_res},
                }
        if "_tool_control_ui" in self.__dict__:
            ui_res = await self._tool_control_ui({"action": "ui.workbench_action", "payload": payload})
        else:
            ui_res = await self._confirmed_ui("ui.workbench_action", payload)
        raw_res = ui_res.get("result")
        ack = raw_res.get("result") if isinstance(raw_res, dict) else None
        needs_clar = bool(ui_res.get("needsClarification")) or (isinstance(ack, dict) and bool(ack.get("needsClarification")))
        not_mutated = isinstance(ack, dict) and (ack.get("mutated") is False or ack.get("ok") is False)
        ok = bool(ui_res.get("ok")) and not needs_clar and not not_mutated
        job["finishedAt"] = int(time.time())
        job["status"] = "done" if ok else ("needs_clarification" if needs_clar else "failed")
        job["stage"] = "已完成" if ok else ("需要明确目标" if needs_clar else "执行失败")
        job["summary"] = str(ui_res.get("spokenSummary") or ui_res.get("error") or instruction)
        await self._emit_ui({"type": "voice_status", "voice": self.status()})
        await self._push_voice_event(
            "job_done",
            {"jobId": job_id, "ok": ok, **({"needsClarification": True} if needs_clar else {}), "spokenSummary": job["summary"], "job": dict(job)},
        )
        if ok and sid:
            self._append_voice_timeline_note(str(sid), f"🎙 语音建模动作：{instruction}")
        merged_data = dict(ui_res.get("data") or {})
        merged_data["job"] = dict(job)
        merged_data["deterministic"] = True
        merged_data["intentResolution"] = intent_res
        if needs_clar:
            merged_data["needsClarification"] = True
        return {
            **ui_res,
            "ok": ok,
            **({"status": "needs_clarification", "needsClarification": True} if needs_clar else {}),
            "jobId": job_id,
            "data": merged_data,
        }

    async def _tool_dispatch(self, params: dict[str, Any], caller: str) -> dict[str, Any]:
        instruction = str(params.get("instruction") or "").strip()
        if not instruction:
            return {"ok": False, "mode": "sync", "spokenSummary": "请告诉我具体要开发或修改什么内容。"}
        # Early hard gate BEFORE any transfer / Studio Luau query / UI side effects
        user_confirmed = bool(params.get("user_confirmed", False))
        pre_wb, pre_preserve, pre_locked = self._collect_intent_context()
        pre_intent = resolve_intent(
            instruction,
            workbench_ctx=pre_wb,
            must_preserve=pre_preserve,
            locked_objects=pre_locked,
        )
        if not user_confirmed and pre_intent.get("strategy") in ("confirm_high_risk", "confirm_constraint_conflict"):
            await self._emit_ui({"type": "voice_intent_resolution", "resolution": pre_intent})
            return await self._dispatch_or_gate(
                instruction=instruction,
                domain=str(params.get("domain") or "auto").strip(),
                title=instruction.splitlines()[0][:28],
                caller=caller,
                user_confirmed=False,
                if_busy=str(params.get("if_busy") or "steer").strip().lower(),
                intent_resolution=pre_intent,
            )
        transferred, early_res, continue_stage_edit, expected_target = await self._maybe_transfer_map_target_to_modeling(instruction)
        if transferred and early_res is not None:
            return early_res
        if not transferred:
            navigation = match_navigation(instruction)
            if navigation:
                action_name = str(navigation[1].get("action") or "") if navigation[0] == "ui.workbench_action" else ""
                is_content_action = action_name in VOICE_MUTATING_WORKBENCH_ACTIONS
                wb_ctx, must_preserve, locked_objects = self._collect_intent_context()
                intent_res = resolve_intent(
                    instruction,
                    workbench_ctx=wb_ctx,
                    must_preserve=must_preserve,
                    locked_objects=locked_objects,
                    is_local_ui_action=not is_content_action,
                )
                if intent_res.get("strategy") in ("confirm_high_risk", "confirm_constraint_conflict"):
                    await self._emit_ui({"type": "voice_intent_resolution", "resolution": intent_res})
                    return await self._dispatch_or_gate(
                        instruction=instruction,
                        domain=str(params.get("domain") or "auto").strip(),
                        title=instruction.splitlines()[0][:28],
                        caller=caller,
                        user_confirmed=user_confirmed,
                        if_busy=str(params.get("if_busy") or "steer").strip().lower(),
                        intent_resolution=intent_res,
                    )
                if navigation[1].get("panel") == "creator_workbench":
                    ui_res = await self._tool_control_ui({"action": navigation[0], "payload": navigation[1]})
                    ui_res.setdefault("data", {})["intentResolution"] = intent_res
                    return ui_res
                if navigation[0] == "ui.workbench_action" and action_name in VOICE_VIEW_ACTIONS and self.control_plane:
                    await self._emit_ui({"type": "voice_intent_resolution", "resolution": intent_res})
                    if is_content_action:
                        return await self._run_deterministic_stage_job(navigation[1], instruction, caller, intent_res)
                    ui_res = await self._tool_control_ui({"action": navigation[0], "payload": navigation[1]})
                    ui_res.setdefault("data", {})["intentResolution"] = intent_res
                    return ui_res
        stage = None
        explicit_code = re.search(r"代码|脚本|编程|逻辑|重构|插件|\b(?:luau|python|typescript)\b", instruction, re.I)
        explicit_stage = re.search(r"建模编辑器|建模舞台|当前模型|这棵树|树冠|树干|选中部件|画面里.{0,6}模型", instruction)
        if not explicit_code and re.search(r"应用到实机|写回实机|替换回实机|确认应用", instruction):
            return self._refuse("语音不能直接写回实机，请先在工作台核对目标和草稿。")
        visible = self._visible_editor()
        target = "workbench" if continue_stage_edit else None
        if not target:
            for editor, pattern in (("map", "地图编辑器|地图上|地图里|地图场景|地图预览|山谷营地|营地地图|营地场景|散点布局"), ("vfx", "特效编辑器|粒子编辑器|火星|焰心|烟雾层"),
                                    ("entity", "实体角色配置器|角色编辑器|角色配置器|移速|移动速度|跳跃高度|跳跃力度|血量|生命上限"),
                                    ("workbench", "模型编辑器|建模编辑器")):
                if re.search(pattern, instruction):
                    target = editor
                    break
        if explicit_stage and not target:
            target = "workbench"
        if not target and wants_forest(instruction) and self.control_plane:
            target = "map"
        if not target and re.search("特效|火焰|粒子|光晕", instruction):
            target = "vfx"
        if not target and re.search("角色属性|角色数据|生命值|跳高", instruction):
            target = "entity"
        if not target and re.search("建模|模型草稿|做.{0,10}模型", instruction):
            target = "workbench"
        if not explicit_code and self.control_plane and (target or visible) and not (
                wants_forest(instruction) and re.search("方案|选项", instruction)):
            if not bool(params.get("user_confirmed", False)):
                pre_wb, pre_preserve, pre_locked = self._collect_intent_context()
                pre_intent = resolve_intent(
                    instruction,
                    workbench_ctx=pre_wb,
                    must_preserve=pre_preserve,
                    locked_objects=pre_locked,
                )
                if pre_intent.get("strategy") in ("confirm_high_risk", "confirm_constraint_conflict", "clarify_target"):
                    await self._emit_ui({"type": "voice_intent_resolution", "resolution": pre_intent})
                    return await self._dispatch_or_gate(
                        instruction=instruction,
                        domain=str(params.get("domain") or "auto").strip(),
                        title=instruction.splitlines()[0][:28],
                        caller=caller,
                        user_confirmed=False,
                        if_busy=str(params.get("if_busy") or "steer").strip().lower(),
                        intent_resolution=pre_intent,
                    )
            if target and target != visible and not continue_stage_edit:
                opened = await self._tool_control_ui({"action": "ui.toggle_panel", "payload": {
                    "panel": "creator_workbench", "open": True, "tab": target}})
                if not opened.get("ok"):
                    return opened
            stage = await read_stage(self.control_plane, self._scene_context(), target or visible)
            if continue_stage_edit and expected_target:
                exp_oid = str(expected_target.get("objectId") or "").strip()
                exp_path = str(expected_target.get("path") or "").strip()
                got_oid = str(stage.get("targetObjectId") or stage.get("objectId") or "").strip()
                got_path = str(stage.get("targetPath") or stage.get("path") or "").strip()
                if (exp_oid and got_oid != exp_oid) or (exp_path and got_path != exp_path):
                    return self._refuse("建模编辑器当前载入目标与地图锁定物件不一致，已取消本次编辑，请先确认载入完成。")
        elif not explicit_code and target and not wants_forest(instruction):
            return self._refuse("工作台未连接，未开始制作。")
        elif wants_forest(instruction) and not explicit_code:
            return await self._tool_explore_intent({"utterance": instruction, "scope": "layout"}, caller)
        elif denser(instruction):
            return await self._add_trees(caller)
        if self._active_proposal_id:
            old_p = self._proposals.get(self._active_proposal_id)
            if isinstance(old_p, dict):
                if old_p.get("status") in ("running", "awaiting_approval"):
                    return self._refuse("请先处理正在执行或等待确认的方案。")
                old_p["status"] = "dismissed"
            self._active_proposal_id = ""
            await self._emit_ui({"type": "voice_proposal", "proposal": None})
        domain = str(params.get("domain") or "auto").strip()
        if_busy = str(params.get("if_busy") or "steer").strip().lower()
        user_confirmed = bool(params.get("user_confirmed", False))
        short_title = instruction.splitlines()[0][:28]
        wb_ctx, must_preserve, locked_objects = self._collect_intent_context()
        intent_res = resolve_intent(
            instruction,
            workbench_ctx=wb_ctx,
            must_preserve=must_preserve,
            locked_objects=locked_objects,
        )
        await self._emit_ui({"type": "voice_intent_resolution", "resolution": intent_res})
        return await self._dispatch_or_gate(
            instruction=instruction,
            domain=domain,
            title=short_title,
            caller=caller,
            user_confirmed=user_confirmed,
            if_busy=if_busy,
            stage=stage,
            intent_resolution=intent_res,
        )

    async def _adjust_preview(self, active, stage, instruction):
        pending = self._editor_steering.get(active["id"])
        if (active["status"] != "running" or not pending or pending["revision"] != stage["revision"]
                or active["editor"] != stage.get("editor", "workbench")
                or [active["projectId"], active["sessionId"]] != self._scene_context()):
            return self._refuse("任务或预览已改变，未追加旧指令。")
        if len(pending["notes"]) >= 12:
            return self._refuse("本轮调整过多，请先停止再重新提交。")
        pending["notes"].append(instruction)
        if pending.get("planning"):
            pending["planning"].cancel()
        active["stage"] = "已收到调整，等待后台重新规划"
        await self._emit_ui({"type": "voice_status", "voice": self.status()})
        return {"ok": True, "mode": "sync", "spokenSummary": "已追加到当前预览，旧方案未执行的部分将丢弃。",
                "data": {"steered": True, "activeJobId": active["id"]}}

    async def _dispatch_or_gate(
        self,
        *,
        instruction: str,
        domain: str,
        title: str,
        caller: str,
        user_confirmed: bool,
        proposal: dict[str, Any] | None = None,
        build_steps: list[dict[str, Any]] | None = None,
        if_busy: str = "steer",
        stage: dict[str, Any] | None = None,
        intent_resolution: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        proj, sid = self._active_project_and_session()
        policy = self.get_policy()

        # Single-writer coordination: if an async voice job is already running, convert to live steer!
        running_jobs = [j for j in self._jobs.values() if j.get("status") == "running"]
        if stage and [stage["project"], stage["session"]] != [str(proj["id"]), str(sid)]:
            return self._refuse("编辑目标已变化，未开始。")
        adjust_job = ""
        if stage and running_jobs and running_jobs[0].get("stageEdit"):
            active = running_jobs[0]
            pending = self._editor_steering.get(active["id"])
            if not pending or pending["revision"] != stage["revision"] or active["editor"] != stage.get("editor", "workbench"):
                return self._refuse("目标已改变，请先停止旧任务。")
            if policy == "copilot_auto":
                return await self._adjust_preview(active, stage, instruction)
            adjust_job = active["id"]
        if running_jobs and not adjust_job and (stage or proposal or if_busy == "reject" or running_jobs[0].get("sessionId") != sid or running_jobs[0].get("forest") or running_jobs[0].get("stageEdit")):
            return self._refuse("已有任务在执行，请待任务结束后再提交。")
        if running_jobs and not adjust_job and if_busy == "steer":
            note = self.orchestrator.steer_broker.push(sid, instruction)
            await self._emit_ui({"type": "voice_toast", "text": f"🎙 实时插话已注入：{title}"})
            await self._push_voice_event("steer_injected", {"sessionId": sid, "note": note})
            return {
                "ok": True,
                "mode": "sync",
                "spokenSummary": "当前开发任务还在跑，我已经把你的新要求作为实时插话注入进去了。",
                "data": {"steered": True, "note": note, "activeJobId": running_jobs[0]["id"]},
                "uiProjection": {"pane": "unchanged"},
            }

        # Policy gate (Full Voice Confirmation enabled per user preference + mandatory auto-checkpoint!)
        strategy = str((intent_resolution or {}).get("strategy") or "")
        if strategy == "clarify_target" and not user_confirmed:
            spoken = str((intent_resolution or {}).get("spokenPlan") or "请先选中或指明要修改的具体对象。")
            await self._emit_ui({"type": "voice_toast", "text": f"🎙 {spoken}"})
            return {
                "ok": False,
                "mode": "sync",
                "status": "needs_clarification",
                "needsClarification": True,
                "spokenSummary": spoken,
                "data": {"gated": True, "needsClarification": True, "intentResolution": intent_resolution},
            }
        is_hard_gate = strategy in ("confirm_constraint_conflict", "confirm_high_risk")
        needs_confirm = (policy == "strict_ask") or (policy == "copilot_safe" and not user_confirmed) or (is_hard_gate and not user_confirmed)
        if needs_confirm or adjust_job:
            allow_voice_confirm = policy != "strict_ask"
            app_id = f"va_{uuid.uuid4().hex[:8]}"
            approval = {
                "id": app_id,
                "title": title,
                "detail": instruction[:260],
                "domain": domain,
                "caller": caller,
                "proposalId": proposal["id"] if proposal else "",
                "buildSteps": build_steps or [],
                "allowVoiceConfirm": allow_voice_confirm,
                "status": "pending",
                "createdAt": int(time.time()),
                "_instruction": instruction,
                "_stage": stage,
                "_adjustJob": adjust_job,
                "intentResolution": intent_resolution,
                "_context": [str(proj["id"]), str(sid)],
                "_intentResolution": intent_resolution,
            }
            self._approvals[app_id] = approval
            if proposal:
                proposal.update(status="awaiting_approval", outcome="等待确认，尚未执行。")
                await self._emit_ui({"type": "voice_proposal", "proposal": proposal})
            await self._emit_ui({"type": "voice_approval", "approval": self._public_approval(approval)})
            await self._emit_ui({"type": "voice_status", "voice": self.status()})
            await self._push_voice_event("approval_needed", {"approval": self._public_approval(approval)})
            hint = "说一声确认执行，或者点灵动岛放行就行。" if allow_voice_confirm else "请在灵动岛点击放行确认。"
            spoken_summary = (
                str((intent_resolution or {}).get("spokenPlan") or f"检测到高风险或保护约束冲突，等待确认：{title}")
                if is_hard_gate
                else f"等待确认：交给后台 Agent {'修改预览' if stage else '执行'}「{title}」。{hint}"
            )
            data_payload: dict[str, Any] = {"approval": self._public_approval(approval)}
            if intent_resolution is not None:
                data_payload["intentResolution"] = intent_resolution
            return {
                "ok": True,
                "mode": "awaiting_approval",
                "spokenSummary": spoken_summary,
                "data": data_payload,
                "uiProjection": {"pane": "unchanged", "approvalId": app_id},
            }

        return await self._launch_async_job(
            proj=proj,
            session_id=sid,
            instruction=instruction,
            domain=domain,
            title=title,
            caller=caller,
            proposal=proposal,
            build_steps=build_steps,
            stage=stage,
            intent_resolution=intent_resolution,
        )

    def _public_approval(self, a: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in a.items() if not k.startswith("_")}

    async def _add_trees(self, caller):
        old = self._proposals.get(self._active_proposal_id) or {}
        if (old.get("brainMode") != "forest" or old.get("status") != "committed"
                or [old["projectId"], old["sessionId"]] != self._scene_context()):
            return self._refuse("当前会话没有可加密的已确认树林。")
        prop = dict(old, id=f"vp_{uuid.uuid4().hex[:8]}", status="open", extraTrees=True,
                    previousForest=old["id"], outcome="", batchId="", jobId="", previewingKey="")
        self._proposals[prop["id"]] = prop
        self._active_proposal_id = prop["id"]
        return await self._dispatch_or_gate(instruction="在刚才的区域避开已有树木，补种最多 10 棵。",
            domain="map_level", title="补种树木", caller=caller, proposal=prop, user_confirmed=True, if_busy="reject")

    @staticmethod
    def _begin_planting(job):
        if job.get("cancelRequested"):
            return False
        job["writeStarted"] = True
        return True

    async def _plant_forest(self, prop, title):
        editor = self.map_editor
        if not editor or not self._uses_roblox():
            return self._refuse("请先连接地图工作台和 Roblox Studio。")
        context = [prop["projectId"], prop["sessionId"]]
        option = next(o for o in prop["options"] if o["key"] == prop["selectedKey"])
        job_id = f"vj_{uuid.uuid4().hex[:8]}"
        job = dict(id=job_id, title=title, domain="map_level", forest=True,
                   projectId=context[0], sessionId=context[1], startedAt=int(time.time()),
                   finishedAt=0, status="running", stage="检查地图与种植区域", summary="")
        self._jobs[job_id] = job
        prop.update(jobId=job_id, status="running", outcome=job["stage"])

        async def publish():
            prop["updatedAt"] = int(time.time())
            await self._emit_ui({"type": "voice_status", "voice": self.status()})
            if prop["id"] == self._active_proposal_id and self._scene_context() == context:
                await self._emit_ui({"type": "voice_proposal", "proposal": prop, "focusPane": "spatial"})

        try:
            await publish()
            await self._push_voice_event("job_started", {"job": job.copy()})
            # Map changes are undone by their verified batch. A file checkpoint
            # is only a preflight backup and must never replace that undo record.
            previous = self._last_auto_checkpoint_id, self._checkpoint_context
            cp = await self._create_auto_checkpoint(title)
            self._last_auto_checkpoint_id, self._checkpoint_context = previous
            if job.get("cancelRequested"):
                result = {"ok": False, "status": "cancelled", "error": "已停止，未种植。"}
            elif not cp or self._scene_context() != context or self._active_proposal_id != prop["id"]:
                result = {"ok": False, "error": "检查点未建立或项目、方案已改变，未种植。"}
            else:
                job["stage"] = prop["outcome"] = "正在种植并逐棵核对树干和树冠"
                await publish()
                result = await execute_forest_task(self.orchestrator, context[1], editor, self.studio_bridge, studio_id=prop["studioId"],
                    option=option, proposal_id=prop["id"], project_id=context[0], denser=prop.get("extraTrees", False),
                    context_ok=lambda: self._scene_context() == context and self._active_proposal_id == prop["id"],
                    before_write=lambda: self._begin_planting(job))
        except Exception:
            result = {"ok": False, "status": "unverified", "error": "失去实机回执，请先检查现场，暂勿重复提交。"}
        ok = result.get("ok") is True
        if ok:
            label = "补种" if prop.get("extraTrees") else "种植"
            skipped = f"跳过 {result['blocked']} 处不适合的地面。" if result.get("blocked") else ""
            message = f"{option['title']}已{label}并核对 {result['count']} 棵树。{skipped}可撤销本批。"
            prop.update(status="committed", batchId=result["batchId"], treeCount=result["count"])
            self._push_tune_baseline("forest", {"batchId": result["batchId"], "proposalId": prop["id"]}, title)
            self._tune_baselines[-1].update(context=context, proposalId=prop["id"])
        else:
            message = result.get("error") or "种植未完成。"
            prop["status"] = result["status"] if result.get("status") in ("cancelled", "unverified") else "failed"
        prop.update(outcome=message, spokenSummary=message)
        job.update(status="done" if ok else prop["status"], stage=message, summary=message, finishedAt=int(time.time()))
        self._append_voice_timeline_note(context[1], message)
        await publish()
        await self._push_voice_event("job_done", {"jobId": job_id, "ok": ok, "spokenSummary": message})
        await self._emit_ui({"type": "voice_toast", "text": message})
        return {"ok": ok, "mode": "sync", "spokenSummary": message, "jobId": job_id,
                "data": {"proposal": prop, "batchId": result.get("batchId"), "count": result.get("count", 0)}}

    async def _launch_async_job(
        self,
        *,
        proj: dict[str, Any],
        session_id: str,
        instruction: str,
        domain: str,
        title: str,
        caller: str,
        proposal: dict[str, Any] | None = None,
        build_steps: list[dict[str, Any]] | None = None,
        stage: dict[str, Any] | None = None,
        intent_resolution: dict[str, Any] | None = None,
        user_confirmed: bool = False,
    ) -> dict[str, Any]:
        if proposal and proposal.get("brainMode") == "forest":
            return await self._plant_forest(proposal, title)
        job_id = f"vj_{uuid.uuid4().hex[:8]}"
        if proposal:
            proposal.update(status="running", outcome="正在创建检查点")
            proposal["jobId"] = job_id
            proposal["updatedAt"] = int(time.time())
            await self._emit_ui({"type": "voice_proposal", "proposal": proposal})

        if stage:
            try:
                actual = await read_stage(self.control_plane, self._scene_context(), stage.get("editor", "workbench"))
            except ValueError as exc:
                return self._refuse(str(exc))
            if actual != stage:
                return self._refuse("画面或选中部件已改变，请重新发出指令。")
        cp_id = "" if stage else await self._create_auto_checkpoint(f"语音任务前自动备份 · {title[:24]}")
        if (not stage and not cp_id) or self._scene_context() != [str(proj["id"]), str(session_id)]:
            reason = "未能创建检查点或项目已切换，任务未启动。"
            if proposal:
                proposal.update(status="failed", outcome=reason)
                await self._emit_ui({"type": "voice_proposal", "proposal": proposal})
            return self._refuse(reason)
        # Persist build checklist if compiled from a proposal
        if build_steps:
            try:
                await asyncio.to_thread(
                    upsert_feature_plan,
                    Path(proj["root"]),
                    goal=title,
                    summary=title,
                    steps=build_steps,
                )
            except Exception:
                pass

        job: dict[str, Any] = {
            "id": job_id,
            "title": title,
            "domain": domain,
            "caller": caller,
            "sessionId": session_id,
            "projectId": str(proj["id"]),
            "checkpointId": cp_id,
            "stageEdit": bool(stage),
            "status": "running",
            "stage": "后台 Agent 已读取当前草稿" if stage else "后台 Agent 启动中",
            "startedAt": int(time.time()),
            "finishedAt": 0,
            "summary": "",
        }
        if stage:
            if any(active["status"] == "running" for active in self._jobs.values()):
                return self._refuse("已有任务在执行，未重复提交。")
            job["editor"] = stage.get("editor", "workbench")
            self._editor_steering[job_id] = {"revision": stage["revision"], "notes": [], "user_confirmed": bool(user_confirmed)}
        self._jobs[job_id] = job
        await self._emit_ui({"type": "voice_status", "voice": self.status()})
        await self._push_voice_event("job_started", {"job": job})

        async def _runner() -> None:
            async def _on_turn_ev(ev: dict[str, Any]) -> None:
                etype = str(ev.get("type") or "")
                if etype in ("status", "tool_start", "stage"):
                    label = str(ev.get("text") or ev.get("tool") or ev.get("label") or "").strip()[:48]
                    if label:
                        job["stage"] = label
                        if proposal:
                            proposal["outcome"] = label
                        await self._emit_ui({"type": "voice_status", "voice": self.status()})
                        await self._push_voice_event("job_progress", {"jobId": job_id, "stage": label})
                await self._emit_ui({"type": "voice_job_event", "jobId": job_id, "event": ev})

            try:
                async with get_op_registry().track(job_id, label=f"🎙 {title}"):
                    res = await edit_stage(
                        self.orchestrator, self.control_plane, stage, instruction, self._scene_context,
                        progress=_on_turn_ev, steering=self._editor_steering[job_id], map_editor=self.map_editor,
                        job_id=job_id,
                    ) if stage else await self.orchestrator.run_turn(
                        session_id=session_id,
                        user_text=instruction,
                        mode="agent",
                        workflow_domain=domain if domain != "auto" else None,
                        intent_resolution=intent_resolution,
                        emit=_on_turn_ev,
                    )
                res = res or {}
                reply = str(res.get("reply") or res.get("content") or (res.get("assistantMessage") or {}).get("content") or "").strip()
                gate = (res.get("workflow") or {}).get("gate") or {}
                if res.get("ok") is False or res.get("error") or not reply or gate.get("ok") is False or gate.get("passed") is False:
                    raise RuntimeError(res.get("error") or "没有可确认的执行结果，请检查运行记录。")
                if not stage and not (res.get("workflow") or {}).get("changesRecorded") and (
                        gate.get("passed") is not True or gate.get("required") == "none"):
                    job.update(status="unverified", stage="尚未核实修改", finishedAt=int(time.time()),
                               summary="后台 Agent 已回复，但没有可核对的修改记录。请查看会话。")
                    await self._push_voice_event("job_done", {"jobId": job_id, "ok": False, "spokenSummary": job["summary"]})
                    return
                job["status"] = "done"
                job["stage"] = "已完成"
                job["finishedAt"] = int(time.time())
                job["summary"] = sanitize_spoken_summary(reply)
                await self._push_voice_event(
                    "job_done",
                    {"jobId": job_id, "ok": True, "spokenSummary": job["summary"], "job": job},
                )
            except asyncio.CancelledError:
                job["status"] = "cancelled"
                job["stage"] = "已急停"
                job["finishedAt"] = int(time.time())
                job["summary"] = "任务已按指令停止。"
                await self._push_voice_event("job_done", {"jobId": job_id, "ok": False, "cancelled": True, "spokenSummary": job["summary"]})
            except Exception as exc:
                job["status"] = "failed"
                job["stage"] = "异常"
                job["finishedAt"] = int(time.time())
                job["summary"] = sanitize_spoken_summary(f"任务执行受阻：{exc}")
                await self._push_voice_event("job_done", {"jobId": job_id, "ok": False, "error": str(exc), "spokenSummary": job["summary"]})
            finally:
                if proposal:
                    proposal.update(status="committed" if job["status"] == "done" else job["status"], outcome=job["summary"])
                    await self._emit_ui({"type": "voice_proposal", "proposal": proposal})
                await self._emit_ui({"type": "voice_toast", "text": job["summary"]})
                self._job_tasks.pop(job_id, None)
                self._editor_steering.pop(job_id, None)
                await self._emit_ui({"type": "voice_status", "voice": self.status()})
                await self._emit_ui({"type": "session_updated", "sessionId": session_id, "projectId": str(proj["id"])})

        task = asyncio.create_task(_runner(), name=f"GAS-VoiceJob-{job_id}")
        self._job_tasks[job_id] = task

        return {
            "ok": True,
            "mode": "async_job",
            "jobId": job_id,
            "spokenSummary": f"已提交后台 Agent：{title}。正在处理，尚未完成。",
            "data": {"job": job, **({"intentResolution": intent_resolution} if intent_resolution is not None else {})},
            "uiProjection": {"pane": "unchanged"},
        }

    # ------------------------------------------------------------------
    # 5) gamecraft_voice_tune_live
    # ------------------------------------------------------------------
    async def _tool_tune_live(self, params: dict[str, Any], caller: str) -> dict[str, Any]:
        if not self._uses_roblox():
            return {"ok": False, "mode": "sync", "spokenSummary": "当前引擎未接入实机微调。"}
        category = str(params.get("category") or "lighting").strip().lower()
        action = str(params.get("action") or "set").strip().lower()
        target = str(params.get("target") or "").strip()
        tweaks = str(params.get("tweaks") or "").strip()
        pdict = dict(params.get("params") or {}) if isinstance(params.get("params"), dict) else {}

        if action == "revert":
            return await self._revert_last_tune_baseline()

        proj, sid = self._active_project_and_session()

        # Category 1: Studio Lighting (fast <350ms + automatic baseline + Before/After)
        if category == "lighting":
            if LOCAL_LIGHT_TARGET.search(f"{target} {tweaks}"):
                return {"ok": False, "mode": "sync", "spokenSummary": "这是单灯请求，不会改全局光照。请先在实机选定灯光。"}
            studio_id, cur = await self._read_lighting_safe()
            if not cur:
                return {"ok": False, "mode": "sync", "spokenSummary": "无法读取当前灯光，未执行修改。"}

            patch: dict[str, Any] = {}
            if action == "preset" and target in TIME_OF_DAY_PRESETS:
                patch = {k: v for k, v in TIME_OF_DAY_PRESETS[target].items() if k != "label"}
            elif cur:
                patch = dict(cur)

            # Apply explicit numeric deltas if supplied
            if "clockTime_delta" in pdict:
                base_ct = float(patch.get("clockTime", 14.0))
                patch["clockTime"] = round((base_ct + float(pdict.pop("clockTime_delta"))) % 24.0, 2)
            if "atmoDensity_scale" in pdict:
                base_ad = float(patch.get("atmoDensity", 0.32))
                patch["atmoDensity"] = round(max(0.05, min(0.9, base_ad * float(pdict.pop("atmoDensity_scale")))), 3)
            if "brightness_delta" in pdict:
                base_br = float(patch.get("brightness", 1.6))
                patch["brightness"] = round(max(0.2, min(5.0, base_br + float(pdict.pop("brightness_delta")))), 2)
            patch.update(pdict)

            if tweaks:
                patch = apply_spoken_lighting_tweaks(patch, tweaks)

            patch = {key: value for key, value in patch.items() if key in LIGHTING_FIELDS and cur.get(key) != value}
            if not patch:
                return {"ok": False, "mode": "sync", "spokenSummary": "没有识别到可应用的灯光变化。"}
            applied = await self._apply_lighting_live(
                patch, label=f"语音调光 {target or tweaks or '参数'}", expected_studio=studio_id, baseline=cur)
            note = tweaks or target or "光影参数"
            if applied:
                self._record_coalesced_tune(sid, f"光影：{note}")
            spoken = (
                f"实机光影已按「{note}」调好了，不满意随时喊撤回。"
                if applied
                else "未能核实实机光照变化，请检查连接和实际参数。"
            )
            return {
                "ok": applied,
                "mode": "sync",
                "spokenSummary": spoken,
                "data": {"applied": applied, "lightingPatch": patch},
                "uiProjection": {"pane": "spatial"},
            }

        # Category 2: Studio 3D Object transform / scale / light / snap_ground (via SceneTransactionManager)
        if category == "object":
            target_oid = str(params.get("target_object_id") or pdict.get("objectId") or "").strip()
            if not target and not target_oid:
                return {"ok": False, "mode": "sync", "spokenSummary": "请指定要调整的部件。"}
            try:
                studios = await self.studio_bridge.list_studios(poll_attempts=1, poll_delay=0.06)
                if len(studios) != 1:
                    return {"ok": False, "mode": "sync", "spokenSummary": "请先确认唯一的 Studio 场景。"}
                studio_id = str(studios[0]["id"])
                exact = target.startswith("Workspace.")
                query_luau = build_list_studio_objects_luau(
                    query="" if (target_oid or exact or LOCAL_LIGHT_TARGET.search(target)) else target,
                    target_path=target if exact else "",
                    limit=60,
                    target_object_id=target_oid,
                    assign_ids=False,
                )
                found = await self.studio_bridge.execute_luau(query_luau, studio_id=studio_id, timeout=8.0)
                objects = list(found.get("objects") or []) if isinstance(found, dict) and found.get("ok", True) else []
                if isinstance(found, dict) and (target_oid or exact):
                    objects = [found["focused"]] if found.get("ok") and isinstance(found.get("focused"), dict) else []
                elif isinstance(found, dict) and found.get("truncated"):
                    return {"ok": False, "mode": "sync", "spokenSummary": "候选太多，请先点选具体部件。"}
                resolved = resolve_scene_target(objects, target, target_object_id=target_oid, target_path=target if exact else "")
                if not resolved.get("ok"):
                    return {"ok": False, "mode": "sync", "spokenSummary": "目标不唯一或未找到，请确认具体部件后再调整。", "data": {"candidates": resolved.get("candidates") or [item.get("path") for item in objects]}}
                before = resolved["target"]
                path = str(before.get("path") or before.get("fullName") or "")
                if not path.startswith("Workspace.") or (exact and target != path):
                    return {"ok": False, "mode": "sync", "spokenSummary": "无法核对目标路径，没有执行修改。"}
                changes = {k: pdict[k] for k in ("color", "transparency", "lightColor", "lightBrightness", "lightRange", "lightEnabled", "lightShadows") if k in pdict}
                if tweaks:
                    for lk, lv in parse_spoken_object_light_tweaks(tweaks, before.get("light") if isinstance(before.get("light"), dict) else None).items():
                        changes.setdefault(lk, lv)
                factor = pdict.get("scale_mult", pdict.get("scaleFactor"))
                if factor is None and ("放大" in tweaks or "大一点" in tweaks):
                    factor = 1.2
                if factor is None and ("缩小" in tweaks or "小一点" in tweaks):
                    factor = 0.85
                if factor is not None:
                    changes["scale"] = float(before.get("scale") or 1.0) * float(factor)
                if any(k in pdict for k in ("dx", "dy", "dz")):
                    changes["deltaPos"] = [float(pdict.get(k, 0)) for k in ("dx", "dy", "dz")]
                if "ry" in pdict:
                    changes["yawDeg"] = float(pdict["ry"])
                if pdict.get("snap_ground") or "贴地" in tweaks:
                    changes["snapToGround"] = True
                if not changes:
                    return {"ok": False, "mode": "sync", "spokenSummary": "没有识别到可应用的部件参数，未执行修改。"}
                if any(k.startswith("light") for k in changes) and not isinstance(before.get("light"), dict):
                    return {"ok": False, "mode": "sync", "spokenSummary": "目标部件没有光源组件，未执行调光。"}
                context = [str(proj["id"]), str(sid)]
                if self._scene_context() != context:
                    return {"ok": False, "mode": "sync", "spokenSummary": "项目已切换，请重新选择。"}
                before = await self._pin_scene_object(studio_id, before)
                if not before or self._scene_context() != context:
                    return {"ok": False, "mode": "sync", "spokenSummary": "无法锁定原目标，请重新选择。"}
                tx_res = await self._get_scene_tx().apply_direct(self.studio_bridge, studio_id=studio_id, target_snapshot=before, patch=changes, label=f"部件 {path.split('.')[-1]}：{tweaks or list(changes)}")
                verified = bool(tx_res.get("ok"))
                if verified:
                    if tx_res.get("txId"):
                        self._push_tune_baseline("scene_tx", {"txId": tx_res["txId"]}, f"部件 {path.split('.')[-1]} 原状")
                    self._record_coalesced_tune(sid, f"部件 {path.split('.')[-1]}：{tweaks or list(changes)}")
                return {"ok": verified, "mode": "sync", "spokenSummary": f"已核对「{path.split('.')[-1]}」的修改。" if verified else "未能验证修改结果，请检查场景。", "data": {"targetPath": path, "targetObjectId": before.get("objectId") or "", "patch": changes, **tx_res}, "uiProjection": {"pane": "spatial"}}
            except Exception as exc:
                return {"ok": False, "mode": "sync", "spokenSummary": f"无法确认部件修改：{exc}"}

        # Category 3: Luau Config live hot-patch
        if category == "config":
            root = Path(proj["root"])
            configs = await asyncio.to_thread(scan_project_configs, root, 24)
            matched = None
            target_low = target.lower()
            for cf in configs:
                for p in cf.get("params") or []:
                    key_l = str(p.get("key") or "").lower()
                    lbl_l = str(p.get("label") or "").lower()
                    if target_low and (target_low == key_l or target_low in key_l or target_low in lbl_l):
                        matched = (cf, p)
                        break
                if matched:
                    break
            if not matched:
                return {"ok": False, "mode": "sync", "spokenSummary": f"没在项目配置表里找到叫「{target}」的可调参数。"}

            cf, param = matched
            old_val = param.get("value")
            new_val = pdict.get("value")
            if new_val is None and param.get("type") == "number" and isinstance(old_val, (int, float)):
                if "mult" in pdict:
                    new_val = round(float(old_val) * float(pdict["mult"]), 3)
                elif "delta" in pdict:
                    new_val = round(float(old_val) + float(pdict["delta"]), 3)
            if new_val is None:
                return {"ok": False, "mode": "sync", "spokenSummary": f"请告诉我「{param.get('key')}」要调成多少。"}

            self._push_tune_baseline(
                "config",
                {"file": param["file"], "line": param["line"], "key": param["key"], "value": old_val, "type": param["type"], "configName": cf["name"]},
                f"参数 {param['key']} 原值",
            )
            res = await asyncio.to_thread(
                patch_luau_config_param, root, param["file"], int(param["line"]), param["key"], new_val, param["type"]
            )
            try:
                luau = build_live_tuning_attr_luau(cf["name"], param["key"], res["newValue"], param["type"])
                await self.studio_bridge.execute_luau(luau, timeout=6.0)
            except Exception:
                pass
            self._record_coalesced_tune(sid, f"配置 {param['key']}: {old_val} → {res['newValue']}")
            return {
                "ok": True,
                "mode": "sync",
                "spokenSummary": f"已把「{param.get('label') or param['key']}」从 {old_val} 改成 {res['newValue']} 并同步到了实机。",
                "data": res,
                "uiProjection": {"pane": "unchanged"},
            }

        # Category 4: Studio UI tweak
        if category == "ui":
            if not target:
                return {"ok": False, "mode": "sync", "spokenSummary": "请告诉我需要微调哪个界面名称。"}
            res = await self.studio_bridge.execute_luau(build_apply_studio_ui_luau(target, pdict), timeout=10.0)
            return {
                "ok": True,
                "mode": "sync",
                "spokenSummary": f"界面「{target}」参数已实时更新。",
                "data": {"result": res},
                "uiProjection": {"pane": "spatial"},
            }

        return {"ok": False, "mode": "sync", "spokenSummary": f"暂不支持调参类别 {category}。"}

    # ------------------------------------------------------------------
    # 6) gamecraft_voice_direct_view
    # ------------------------------------------------------------------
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
        message = str(params.get("message") or "").strip()
        approval_id = str(params.get("approval_id") or "").strip()
        proj, sid = self._active_project_and_session()

        if action == "steer":
            if any(job.get("sessionId") == sid and job.get("stageEdit") and job.get("status") == "running"
                   for job in self._jobs.values()):
                return await self._tool_dispatch({"instruction": message}, caller)
            if not any(j.get("sessionId") == sid and j.get("status") == "running" and not j.get("forest") and not j.get("stageEdit") for j in self._jobs.values()):
                return self._refuse("当前会话没有可插话的开发任务。")
            if not message:
                return {"ok": False, "mode": "sync", "spokenSummary": "请告诉我你想插话修改什么。"}
            note = self.orchestrator.steer_broker.push(sid, message)
            await self._emit_ui({"type": "voice_toast", "text": f"🎙 插话纠偏：{message[:40]}"})
            await self._push_voice_event("steer_injected", {"sessionId": sid, "note": note})
            return {
                "ok": True,
                "mode": "sync",
                "spokenSummary": "收到，我已经把你的临时改动实时塞给正在干活的引擎了。",
                "data": {"note": note},
                "uiProjection": {"pane": "unchanged"},
            }

        if action == "stop":
            if self.viewport_stream is not None:
                self.viewport_stream.stop_turntable()
            for st in list(self._editor_steering.values()):
                st["cancelled"] = True
                planning = st.get("planning")
                if planning and not planning.done():
                    planning.cancel()
            had_forest = False
            sent = False
            had_other = False
            for job in self._jobs.values():
                if job.get("status") != "running":
                    continue
                if job.get("forest"):
                    had_forest = True
                    if job.get("writeStarted"):
                        sent = True
                    else:
                        job["cancelRequested"] = True
                else:
                    had_other = True
            cancelled = get_op_registry().cancel_all()
            for jid, task in list(self._job_tasks.items()):
                if not task.done():
                    task.cancel()
                if jid in self._jobs and self._jobs[jid].get("status") == "running":
                    self._jobs[jid]["status"] = "cancelled"
                    self._jobs[jid]["stage"] = "已取消"
            rejected_approvals = 0
            if not had_forest and not had_other:
                for app_id, app in list(self._approvals.items()):
                    if app.get("status") == "pending":
                        await self.resolve_approval(approval_id=app_id, approved=False, via="voice")
                        rejected_approvals += 1
            if had_forest:
                stopped = ("种植指令已发给 Studio，正在核对结果，完成后可撤销本批。" if sent
                           else "已发送停止请求，未提交的种植已取消。")
            elif had_other:
                stopped = "已停止当前后台任务，后续预览步骤已取消。"
            elif rejected_approvals:
                stopped = "已取消等待确认的操作。"
            else:
                stopped = "当前没有运行中的后台任务。"
            await self._emit_ui({"type": "voice_toast", "text": stopped})
            await self._emit_ui({"type": "voice_status", "voice": self.status()})
            await self._push_voice_event("emergency_stop", {"cancelled": cancelled, "rejectedApprovals": rejected_approvals})
            return {
                "ok": True,
                "mode": "sync",
                "spokenSummary": stopped,
                "data": {"cancelled": cancelled, "rejectedApprovals": rejected_approvals},
                "uiProjection": {"pane": "unchanged"},
            }

        if action == "list_overlays":
            mgr = getattr(self, "overlay_manager", None)
            ov = mgr.list_overlays() if mgr else []
            return {"ok": True, "mode": "sync", "overlays": ov, "spokenSummary": f"当前共有 {len(ov)} 个独立样式外挂。"}
        if action == "rollback":
            sid = str(params.get("snapshot_id") or "").strip()
            if not sid:
                return {"ok": False, "mode": "sync", "spokenSummary": "请提供需要回滚的快照编号。"}
            return await self._tool_evolve({"action": "rollback", "snapshot_id": sid})
        if action in ("base_plan", "base_upgrade"):
            upg = getattr(self, "base_upgrader", None)
            if upg is None:
                return {"ok": False, "mode": "sync", "spokenSummary": "无损地基升级器尚未就绪。"}
            ref = str(params.get("target_ref") or "github/main")
            if action == "base_plan":
                pl = upg.plan_upgrade(ref)
                return {"ok": bool(pl.get("ok")), "mode": "sync", "plan": pl, "spokenSummary": f"升级预览完成，风险等级 {pl.get('riskLevel', 'low')}，外挂 {pl.get('overlayCount', 0)} 个不受影响。"}
            res = await asyncio.to_thread(upg.upgrade_base, ref, True)
            return {"ok": bool(res.get("ok")), "mode": "sync", "result": res, "spokenSummary": "官方地基已无损升级完成。" if res.get("ok") else f"地基升级未通过，已安全回滚：{res.get('error', '')}"}
        if action == "undo":
            if self._tune_baselines:
                return await self._revert_last_tune_baseline()
            if self._last_auto_checkpoint_id:
                if getattr(self, "_checkpoint_context", None) != self._scene_context():
                    return self._refuse("检查点属于其他项目或会话，未执行撤销。")
                cp_id = self._last_auto_checkpoint_id
                try:
                    res = await self.orchestrator.checkpoints.restore(cp_id, Path(proj["root"]), restore_place=False)
                    if not res or res.get("ok") is False or res.get("conflicts"):
                        return self._refuse("恢复未完成，请检查冲突。检查点已保留。")
                    self._last_auto_checkpoint_id = ""
                    await self._emit_ui({"type": "voice_toast", "text": "↩ 已通过语音撤回并恢复最近自动检查点"})
                    return {
                        "ok": True,
                        "mode": "sync",
                        "spokenSummary": "已经帮你撤回并恢复到刚才动手前的备份点了。",
                        "data": {"restoredCheckpoint": cp_id, "result": res},
                        "uiProjection": {"pane": "unchanged"},
                    }
                except Exception as exc:
                    return {"ok": False, "mode": "sync", "spokenSummary": f"恢复检查点失败：{exc}"}
            return {"ok": False, "mode": "sync", "spokenSummary": "目前还没有可撤回的语音修改记录。"}

        if action in ("approve", "reject"):
            approved = action == "approve"
            return await self.resolve_approval(approval_id=approval_id, approved=approved, via="voice")

        return {"ok": False, "mode": "sync", "spokenSummary": f"未识别的控制动作 {action}。"}

    async def resolve_approval(self, *, approval_id: str = "", approved: bool = True, via: str = "ui") -> dict[str, Any]:
        target = self._approvals.get(approval_id) if approval_id else None
        if not approval_id:
            pending = [item for item in self._approvals.values() if item.get("status") == "pending"]
            if len(pending) > 1:
                return self._refuse("有多项操作等待确认，请在灵动岛点选具体任务。")
            target = pending[0] if pending else None
        if not target or target.get("status") != "pending":
            return {"ok": False, "mode": "sync", "spokenSummary": "当前没有等待确认的操作。"}

        if via == "voice" and approved and not target.get("allowVoiceConfirm", True):
            return {
                "ok": False,
                "mode": "awaiting_approval",
                "spokenSummary": "当前处于严格审批模式，请点一下灵动岛上的放行按钮确认。",
                "data": {"approval": self._public_approval(target)},
            }

        prop = self._proposals.get(str(target.get("proposalId") or ""))
        stale = target.get("_context") != self._scene_context() or (target.get("proposalId") and (
            not prop or prop["id"] != self._active_proposal_id or prop.get("status") != "awaiting_approval"))
        adjust_job = target.get("_adjustJob")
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
            if prop and prop.get("status") == "awaiting_approval":
                prop.update(status="cancelled", outcome="已取消，未执行。")
            await self._emit_ui({"type": "voice_status", "voice": self.status()})
            if stale:
                return self._refuse("项目、会话或方案已经变化，原确认已失效。")
            return {
                "ok": True,
                "mode": "sync",
                "spokenSummary": f"好的，已取消「{target['title']}」，没有动你的项目。",
                "data": {"approval": self._public_approval(target)},
            }

        proj, sid = self._active_project_and_session()
        if target["_context"] != [str(proj["id"]), str(sid)]:
            return self._refuse("会话已变化，未执行原任务。")
        if adjust_job:
            active = self._jobs.get(adjust_job)
            if not active or active["status"] != "running":
                return self._refuse("原任务已结束，请基于最新画面重新提出调整。")
            try:
                actual = await read_stage(self.control_plane, self._scene_context(), active["editor"])
            except ValueError as exc:
                return self._refuse(str(exc))
            if actual != target["_stage"]:
                return self._refuse("草稿已改变，未追加旧指令。")
            return await self._adjust_preview(active, actual, target["_instruction"])
        return await self._launch_async_job(
            proj=proj,
            session_id=sid,
            instruction=str(target.get("_instruction") or target.get("detail") or ""),
            domain=str(target.get("domain") or "auto"),
            title=str(target.get("title") or "语音任务"),
            caller=str(target.get("caller") or "voice"),
            proposal=prop,
            build_steps=target.get("buildSteps") or None,
            stage=target.get("_stage"),
            intent_resolution=target.get("_intentResolution"),
            user_confirmed=True,
        )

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

        if act == "revert":
            if proposal_id != self._active_proposal_id or not self._tune_baselines or self._tune_baselines[-1].get("proposalId") != proposal_id:
                return {"ok": False, "proposal": prop, "result": self._refuse("当前撤销记录不属于这个方案。")}
            res = await self._revert_last_tune_baseline()
            if not res.get("ok") or prop.get("brainMode") == "forest":
                return {"ok": bool(res.get("ok")), "proposal": prop, "result": res}
            prop["previewingKey"] = ""
            prop["status"] = "open"
            prop["updatedAt"] = int(time.time())
            await self._emit_ui({"type": "voice_proposal", "proposal": prop})
            return {"ok": True, "proposal": prop, "revert": res}

        if act == "generate_images":
            asyncio.create_task(self._run_proposal_images(prop))
            return {"ok": True, "proposal": prop}

        if act in ("preview", "commit"):
            await self._push_voice_event(
                "proposal_user_clicked",
                {"proposalId": proposal_id, "action": act, "choice": choice, "tweaks": tweaks},
            )
            res = await self._tool_refine_or_commit(
                {
                    "proposal_id": proposal_id,
                    "choice": choice,
                    "tweaks": tweaks,
                    "mode": act,
                    "user_confirmed": act == "commit",
                },
                caller="Canvas UI",
            )
            return {"ok": bool(res.get("ok")), "proposal": prop, "result": res}

        raise ValueError(f"Unsupported proposal action: {action}")

    # ------------------------------------------------------------------
    # Internal Studio / Baseline / Checkpoint / Timeline Helpers
    # ------------------------------------------------------------------
    async def _read_lighting_safe(self) -> tuple[str, dict[str, Any] | None]:
        try:
            studios = await self.studio_bridge.list_studios(poll_attempts=1, poll_delay=0.06)
            if len(studios) != 1:
                return "", None
            studio_id = studios[0]["id"]
            res = await self.studio_bridge.execute_luau(READ_LIGHTING_LUAU, studio_id=studio_id, timeout=6.0)
            return studio_id, res if isinstance(res, dict) and res.get("ok") is True else None
        except Exception:
            return "", None

    async def _lighting_frame(self, studio_id: str) -> str:
        try:
            with tempfile.TemporaryDirectory(prefix="gamecraft-lighting-") as folder:
                path = await asyncio.wait_for(
                    self.studio_bridge.capture_image(Path(folder) / "frame.png", studio_id=studio_id), timeout=6.0)
                url, _, _ = await asyncio.to_thread(compress_quick_frame_to_data_url, path, 820, 80)
                return url
        except Exception:
            return ""

    async def _apply_lighting_live(
        self,
        patch: dict[str, Any],
        *,
        label: str = "",
        proposal: dict[str, Any] | None = None,
        expected_studio: str | None = None,
        baseline: dict[str, Any] | None = None,
        expected_state: dict[str, Any] | None = None,
    ) -> bool:
        requested = {key: value for key, value in patch.items() if key in LIGHTING_FIELDS}
        if not requested or not self._uses_roblox():
            return False
        try:
            studios = await self.studio_bridge.list_studios(poll_attempts=1, poll_delay=0.06)
            if len(studios) != 1:
                return False
            studio_id = studios[0]["id"]
            if expected_studio is not None and studio_id != expected_studio:
                return False
            if expected_state is not None:
                current = await self.studio_bridge.execute_luau(READ_LIGHTING_LUAU, studio_id=studio_id, timeout=6.0)
                if not _lighting_matches(expected_state, current):
                    return False
            if proposal is not None:
                if proposal.setdefault("studioId", studio_id) != studio_id:
                    return False
                baseline = await self.studio_bridge.execute_luau(READ_LIGHTING_LUAU, studio_id=studio_id, timeout=6.0)
                if not isinstance(baseline, dict) or baseline.get("ok") is not True:
                    return False
                if "beforeFrameUrl" not in proposal:
                    proposal["beforeFrameUrl"] = await self._lighting_frame(studio_id)
                proposal.pop("afterFrameUrl", None)
            if baseline is not None and not requested.keys() <= baseline.keys():
                return False
            result = await self.studio_bridge.execute_luau(
                build_apply_lighting_luau(requested), studio_id=studio_id, timeout=10.0)
            if not isinstance(result, dict) or result.get("ok") is not True:
                return False
            readback = await self.studio_bridge.execute_luau(READ_LIGHTING_LUAU, studio_id=studio_id, timeout=6.0)
            if not _lighting_matches(requested, readback):
                return False
            if baseline is not None:
                original = {key: baseline[key] for key in requested if baseline[key] != readback[key]}
                if original:
                    self._push_tune_baseline("lighting", original, label)
                    self._tune_baselines[-1].update(proposalId=(proposal or {}).get("id"), studioId=studio_id, expected={key: readback[key] for key in original})
        except Exception:
            return False
        if proposal is not None and proposal.get("beforeFrameUrl"):
            after = await self._lighting_frame(studio_id)
            if after:
                proposal["afterFrameUrl"] = after
                try:
                    project, _ = self._active_project_and_session()
                    save_evolution_record(str(project["id"]), {
                        "id": f"evo_voice_{uuid.uuid4().hex[:6]}", "title": label or "语音光影对比",
                        "kind": "lighting", "beforeUrl": proposal["beforeFrameUrl"], "afterUrl": after,
                        "createdAt": int(time.time()),
                    })
                except OSError:
                    pass
        return True

    def _push_tune_baseline(self, kind: str, state: dict[str, Any], label: str) -> None:
        self._tune_baselines.append({"kind": kind, "state": dict(state), "label": label, "at": int(time.time()), "context": self._scene_context() if getattr(self, "config_store", None) else None})
        if len(self._tune_baselines) > 12:
            self._tune_baselines = self._tune_baselines[-12:]

    @staticmethod
    def _forest_undo_summary(result):
        if result.get("status") == "already_undone":
            return "这批树已经撤销。"
        preserved = len(result.get("preservedConflicts", []))
        return (f"已核对本批撤销结果，移除 {len(result.get('removedIds', []))} 棵。"
                + (f"保留 {preserved} 棵已修改或锁定的树。" if preserved else ""))

    async def reconcile_map_undo(self, result):
        """Workbench, agent and voice operate on the same verified map batches."""
        batch_id = result.get("batchId")
        if not batch_id or not result.get("ok"):
            return
        self._tune_baselines[:] = [b for b in self._tune_baselines
                                   if b["kind"] != "forest" or b["state"]["batchId"] != batch_id]
        prop = next((p for p in self._proposals.values() if p.get("batchId") == batch_id), None)
        if not prop or prop.get("status") in ("dismissed", "undone", "partially_undone"):
            return
        status = "partially_undone" if result.get("preservedConflicts") else "undone"
        prop.update(status=status, outcome=self._forest_undo_summary(result))
        if prop["id"] == self._active_proposal_id:
            previous = self._proposals.get(prop.get("previousForest"))
            if previous and previous.get("status") == "committed":
                self._active_proposal_id = previous["id"]
            await self._emit_ui({"type": "voice_proposal", "proposal": prop, "focusPane": "spatial"})
            await self._emit_ui({"type": "voice_status", "voice": self.status()})

    async def _revert_last_tune_baseline(self) -> dict[str, Any]:
        if not self._tune_baselines:
            return {"ok": False, "mode": "sync", "spokenSummary": "目前没有可以复原的实时调参记录。"}
        if self._tune_baselines[-1].get("context") and self._tune_baselines[-1]["context"] != self._scene_context():
            return self._refuse("当前项目或会话与撤销记录不一致。")
        entry = self._tune_baselines.pop()
        kind = entry["kind"]
        state = entry["state"]
        if kind == "forest":
            try:
                result = await self.map_editor.undo_last_batch(self.studio_bridge, state["batchId"])
            except Exception:
                result = {"ok": False, "error": "撤销未能确认，已保留本批记录。"}
            if not result.get("ok"):
                self._tune_baselines.append(entry)
                return self._refuse(result.get("error") or "撤销失败。")
            # Standalone adapters may have an editor without a UI callback.
            if not getattr(self.map_editor, "on_undo", None):
                await self.reconcile_map_undo(result)
            message = self._forest_undo_summary(result)
            return {"ok": True, "mode": "sync", "spokenSummary": message, "data": result}
        if kind == "lighting":
            ok = await self._apply_lighting_live(
                state, label="复原光影", expected_studio=entry["studioId"], expected_state=entry["expected"])
            if not ok:
                self._tune_baselines.append(entry)
            await self._emit_ui({"type": "voice_status", "voice": self.status()})
            return {
                "ok": ok,
                "mode": "sync",
                "spokenSummary": "已核对调光前的原始参数。" if ok else "未能确认恢复结果，已保留撤销记录。",
                "data": {"reverted": kind if ok else None},
                "uiProjection": {"pane": "spatial"},
            }
        if kind == "scene_tx":
            tx_id = str(state.get("txId") or "")
            res = await self._get_scene_tx().undo(
                self.studio_bridge,
                tx_id,
                force=bool(state.get("force", False)),
            )
            if not res.get("ok"):
                self._tune_baselines.append(entry)
            await self._emit_ui({"type": "voice_status", "voice": self.status()})
            if res.get("status") == "conflict":
                spoken = "检测到你在这之后手动修改过该物体，为避免覆盖你的改动，未自动撤回。"
            elif res.get("ok"):
                spoken = "已核对并恢复该物体修改前的状态。"
            else:
                spoken = f"未能确认恢复结果，已保留撤销记录（{res.get('error') or '未知错误'}）。"
            return {
                "ok": bool(res.get("ok")),
                "mode": "sync",
                "spokenSummary": spoken,
                "data": {"reverted": kind if res.get("ok") else None, **res},
                "uiProjection": {"pane": "spatial"},
            }
        if kind == "config":
            proj, _ = self._active_project_and_session()
            await asyncio.to_thread(
                patch_luau_config_param,
                Path(proj["root"]),
                state["file"],
                int(state["line"]),
                state["key"],
                state["value"],
                state["type"],
            )
            try:
                luau = build_live_tuning_attr_luau(state["configName"], state["key"], state["value"], state["type"])
                await self.studio_bridge.execute_luau(luau, timeout=6.0)
            except Exception:
                pass
            await self._emit_ui({"type": "voice_status", "voice": self.status()})
            return {
                "ok": True,
                "mode": "sync",
                "spokenSummary": f"已把参数「{state['key']}」恢复为原值 {state['value']}。",
                "data": {"reverted": kind, "key": state["key"], "value": state["value"]},
                "uiProjection": {"pane": "unchanged"},
            }
        return {"ok": False, "mode": "sync", "spokenSummary": "暂无可复原项。"}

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

    def _record_coalesced_tune(self, session_id: str, note: str) -> None:
        """Coalesce rapid live-tuning bursts (within 45s) into one clean timeline entry."""
        now = time.time()
        if now - self._last_tune_burst_at > 45.0:
            self._tune_burst_notes = [note]
        else:
            self._tune_burst_notes.append(note)
        self._last_tune_burst_at = now
        if len(self._tune_burst_notes) == 1:
            self._append_voice_timeline_note(session_id, f"🎙 语音实时微调：{note}")

    def _append_voice_timeline_note(self, session_id: str, content: str) -> None:
        if not session_id:
            return
        try:
            self.db.add_message(
                session_id,
                role="assistant",
                content=content,
                meta={"source": "voice_agent", "provider": "voice_agent"},
            )
        except Exception:
            pass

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
        requires_mutated = action == "ui.workbench_action" and str(payload.get("action") or "").strip() in VOICE_CONTENT_PREVIEW_ACTIONS
        not_mutated = isinstance(ack, dict) and (ack.get("mutated") is False or (requires_mutated and ack.get("mutated") is not True))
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

    async def _tool_control_ui(self, params: dict[str, Any]) -> dict[str, Any]:
        cp = self.control_plane
        if cp is None:
            return {"ok": False, "mode": "sync", "spokenSummary": "控制平面尚未就绪。"}
        action = str(params.get("action") or "").strip()
        payload = params.get("payload") if isinstance(params.get("payload"), dict) else {}
        sub_action = str(payload.get("action") or "").strip()
        if action == "ui.workbench_action" and sub_action in VOICE_MUTATING_WORKBENCH_ACTIONS:
            return self._refuse("建模内容修改请通过 gamecraft_voice_dispatch 走后台任务执行，不能绕过任务通道直接修改预览。")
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
        if action == "fleet_discover":
            fl = cp.fleet.discover(force=True)
            ids = fl.get("availableIds") or []
            return {"ok": True, "mode": "sync", "fleet": fl,
                    "spokenSummary": f"本机检测到 {len(ids)} 个可用执行引擎：{', '.join(ids[:5]) or '暂无'}。"}
        if action == "authorize":
            auth = cp.fleet.update_authorization(
                authorized=True, policy=params.get("policy") or "tiered",
                allowed_executors=params.get("allowed_executors") if isinstance(params.get("allowed_executors"), list) else None,
            )
            return {"ok": True, "mode": "sync", "authorization": auth, "spokenSummary": "已收到你的授权，现在可以帮你操控并升级软件了。"}
        if action == "status":
            st = cp.watchdog.get_status()
            return {"ok": True, "mode": "sync", "status": st, "spokenSummary": f"当前地基版本 {st.get('baseVersion')}，共记录 {st.get('snapshotCount', 0)} 条进化快照。"}
        if action == "undo":
            res = await runner.undo_last(reason="语音指令一键撤回")
            return {"ok": bool(res.get("ok")), "mode": "sync", "result": res, "spokenSummary": "已为你撤回上一次自进化改动。" if res.get("ok") else str(res.get("error", "暂无可撤回的改动。"))}
        if action in ("confirm", "cancel"):
            pid = str(params.get("proposal_id") or "").strip()
            if not pid:
                pend = next((x for x in runner.list_proposals(limit=10) if x.get("status") == "pending_confirm"), None)
                pid = pend["proposal_id"] if pend else ""
            if not pid:
                return {"ok": False, "mode": "sync", "spokenSummary": "当前没有等待确认的升级方案。"}
            res = await runner.confirm(pid, wait=False) if action == "confirm" else runner.cancel(pid)
            msg = "好的，已打好快照并开始执行升级。" if action == "confirm" else "已取消这次升级方案。"
            return {"ok": bool(res.get("ok")), "mode": "sync", "result": res, "spokenSummary": msg if res.get("ok") else str(res.get("error", ""))}
        if action == "propose":
            res = await runner.propose(
                request=str(params.get("request") or ""),
                touched_files=params.get("touched_files") if isinstance(params.get("touched_files"), list) else [],
                title=str(params.get("title") or ""),
                source="voice",
            )
            prop = res.get("proposal") or {}
            spoken = prop.get("spoken_summary") or res.get("reason") or res.get("error") or "已处理自进化请求。"
            return {"ok": bool(res.get("ok")), "mode": "sync", "result": res, "spokenSummary": sanitize_spoken_summary(spoken)}
        if action == "rollback":
            sid = str(params.get("snapshot_id") or "").strip()
            res = await runner.undo_last(reason="语音指令指定回滚", snapshot_id=sid)
            ok = bool(res.get("ok"))
            message = "已撤回这次自进化修改。" if ok else "恢复未完成，请查看控制台的恢复记录。"
            return {"ok": ok, "mode": "sync", "result": res, "spokenSummary": message}
        if action == "list_overlays":
            mgr = getattr(self, "overlay_manager", None)
            if mgr is None:
                return {"ok": False, "mode": "sync", "spokenSummary": "样式外挂管理器尚未就绪。"}
            items = mgr.list_overlays()
            titles = [str(x.get("title") or x.get("id") or "") for x in items[:5]]
            return {"ok": True, "mode": "sync", "overlays": items,
                    "spokenSummary": f"当前有 {len(items)} 个样式外挂" + (f"：{', '.join(titles)}。" if titles else "。")}
        if action in ("base_plan", "base_upgrade"):
            up = getattr(self, "base_upgrader", None)
            if up is None:
                return {"ok": False, "mode": "sync", "spokenSummary": "地基升级器尚未就绪。"}
            ref = str(params.get("target_ref") or "origin/main").strip()
            if action == "base_plan":
                res = await asyncio.to_thread(up.plan_upgrade, ref)
                ok = bool(res.get("ok", True))
                cnt = len(res.get("conflicts") or [])
                return {"ok": ok, "mode": "sync", "plan": res,
                        "spokenSummary": f"已生成升级至 {ref} 的预演方案，预计 {cnt} 处冲突。" if ok else f"升级预演失败：{res.get('error', '')}"}
            res = await asyncio.to_thread(up.upgrade_base, ref, True)
            ok = bool(res.get("ok"))
            return {"ok": ok, "mode": "sync", "result": res,
                    "spokenSummary": f"已完成地基升级到 {ref}。" if ok else f"地基升级未能完成：{res.get('error', '')}"}
        return {"ok": False, "mode": "sync", "spokenSummary": f"不支持的自进化操作：{action}"}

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
            "set_vfx_enabled": (
                "vfx_workbench_action",
                {
                    "action": "set_mount_enabled",
                    "vfx_id": str(p.get("vfxId") or p.get("vfx_id") or ""),
                    "target_object_id": str(p.get("targetObjectId") or p.get("target_object_id") or ""),
                    "socket_name": str(p.get("socketName") or p.get("socket_name") or "Socket_VFX"),
                    "enabled": bool(p.get("enabled", True)),
                    "expected_project_id": eff_pid,
                    "expected_studio_id": str(p.get("expectedStudioId") or p.get("studioId") or ""),
                },
            ),
            "undo_instance_edit": (
                "creation_flow_action",
                {
                    "action": "undo_instance_edit",
                    "object_id": str(p.get("objectId") or p.get("object_id") or ""),
                    "replacement_id": str(p.get("replacementId") or p.get("replacement_id") or ""),
                    "expected_project_id": eff_pid,
                    "expected_studio_id": str(p.get("expectedStudioId") or p.get("studioId") or ""),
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
            "generate_parametric_prop": (
                "asset_workbench_action",
                {
                    "action": "generate_parametric_prop",
                    "preset_id": str(p.get("presetId") or p.get("preset_id") or "cabin"),
                    "params": p.get("params") if isinstance(p.get("params"), dict) else {},
                    "draft_id": str(p.get("draftId") or p.get("draft_id") or ""),
                    "name": str(p.get("name") or ""),
                    "palette_id": str(p.get("paletteId") or p.get("palette_id") or ""),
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
        if res.get("ok") and act in ("set_vfx_enabled", "undo_instance_edit", "generate_parametric_prop"):
            await self._dispatch_ui_soft("ui.workbench_refresh", {"source": "voice_backend_direct", "action": act})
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
        if action == "list_sessions":
            items = self.db.list_sessions(project_id=pid, limit=20)
            titles = [str(s.get("title") or s.get("id") or "") for s in items[:5]]
            return {"ok": True, "mode": "sync", "projectId": pid, "sessions": items,
                    "spokenSummary": f"当前项目有 {len(items)} 个会话" + (f"，最近：{', '.join(titles)}。" if titles else "。")}
        if action == "create_session":
            title = str(params.get("title") or params.get("query") or "语音新建会话").strip()[:60]
            eng = (cfg.get("engine") or {}) if isinstance(cfg, dict) else {}
            sess = self.db.create_session(pid, title=title, provider=str(eng.get("provider") or "cli_agy"))
            await self._dispatch_ui_soft("ui.switch_session", {"session_id": sess["id"]})
            return {"ok": True, "mode": "sync", "session": sess, "spokenSummary": f"已新建并切换到会话「{sess.get('title') or title}」。"}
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
        return await self._tool_workspace_cp_and_qa(action, proj, params)

    async def _tool_workspace_cp_and_qa(self, action: str, proj: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        pid, root = proj["id"], Path(proj["root"])
        if action == "list_checkpoints":
            cps = self.db.list_checkpoints(project_id=pid, session_id=params.get("session_id") or None, limit=15)
            labels = [str(c.get("label") or c.get("id") or "") for c in cps[:4]]
            return {"ok": True, "mode": "sync", "checkpoints": cps,
                    "spokenSummary": f"当前项目有 {len(cps)} 个检查点" + (f"，最近：{', '.join(labels)}。" if labels else "。")}
        if action == "create_checkpoint":
            label = str(params.get("label") or params.get("query") or "语音手动存档").strip()[:80]
            sid = params.get("session_id") or (self._get_active_session() if self._get_active_session else None)
            cp = await self.orchestrator.checkpoints.create(project_id=pid, project_root=root, session_id=sid, label=label, save_studio=True)
            return {"ok": True, "mode": "sync", "checkpoint": cp, "spokenSummary": f"已创建检查点「{label}」。"}
        if action == "restore_checkpoint":
            cid = str(params.get("checkpoint_id") or "").strip()
            if not cid:
                cps = self.db.list_checkpoints(project_id=pid, limit=1)
                cid = str(cps[0]["id"]) if cps else ""
            if not cid:
                return {"ok": False, "mode": "sync", "spokenSummary": "当前项目还没有可回档的检查点。"}
            cp = self.db.get_checkpoint(cid)
            if not cp:
                return {"ok": False, "mode": "sync", "spokenSummary": f"未找到检查点 {cid}。"}
            res = await self.orchestrator.checkpoints.restore(cid, root, restore_place=bool(params.get("restore_place", True)))
            ok, lbl = bool(res.get("ok", True)), cp.get("label") or cid
            return {"ok": ok, "mode": "sync", "checkpoint": cp, "result": res,
                    "spokenSummary": f"已回档到检查点「{lbl}」。" if ok else f"回档失败：{res.get('error', '')}"}
        return await self._tool_workspace_qa(action, proj, params)

    async def _tool_workspace_qa(self, action: str, proj: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        if action not in ("qa_scripts", "qa_model", "qa_security", "qa_ui"):
            return await self._tool_workspace_workers_rules(action, proj, params)
        from .platforms import get_platform_adapter
        adapter = get_platform_adapter(proj.get("kind"))
        pid, root = proj["id"], Path(proj["root"])
        try:
            if action == "qa_scripts":
                res = await adapter.check_scripts(root, all_files=bool(params.get("all_files", False)))
                errs = int(res.get("errorCount") or res.get("errors") or 0)
                warns = int(res.get("warningCount") or res.get("warnings") or 0)
                return {"ok": bool(res.get("ok", errs == 0)), "mode": "sync", "result": res, "spokenSummary": f"脚本质检完成，发现 {errs} 个错误、{warns} 条警告。"}
            if action == "qa_model":
                res = await adapter.check_model(root, rel_path=params.get("path") or None)
                ok = bool(res.get("ok", True))
                return {"ok": ok, "mode": "sync", "result": res, "spokenSummary": "3D 模型预检通过。" if ok else f"3D 模型预检发现问题：{res.get('summary') or res.get('error') or '请查看详情'}。"}
            if action == "qa_security":
                res = await adapter.check_security(self.studio_bridge, root)
                ok = bool(res.get("ok", True))
                return {"ok": ok, "mode": "sync", "result": res, "spokenSummary": "安全压测完成，未发现高危漏洞。" if ok else f"安全压测发现风险项：{res.get('summary') or '请查看质检报告'}。"}
            res = await adapter.check_ui(self.studio_bridge, root, project_id=pid)
            ok = bool(res.get("ok", True))
            return {"ok": ok, "mode": "sync", "result": res, "spokenSummary": "多屏幕 UI 适配质检通过。" if ok else f"多屏幕 UI 质检发现布局问题：{res.get('summary') or '请查看截图报告'}。"}
        except Exception as exc:
            return {"ok": False, "mode": "sync", "spokenSummary": f"QA 质检执行失败：{exc}"}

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
            if action == "updater_apply":
                st = await mgr.start_apply(upd)
                return {"ok": bool(st.get("ok", True)), "mode": "sync", "updater": st, "spokenSummary": "已开始下载并准备应用新版本更新。"}
            if action == "updater_cancel":
                st = mgr.cancel_apply(str(upd.get("repoUrl") or ""))
                return {"ok": True, "mode": "sync", "updater": st, "spokenSummary": "已取消本次软件更新。"}
            if action == "updater_restart":
                st = mgr.trigger_restart_and_apply()
                ok = bool(st.get("ok", True))
                return {"ok": ok, "mode": "sync", "updater": st, "spokenSummary": "正在重启 GameCraft 完成更新。" if ok else f"暂无法重启更新：{st.get('error', '')}"}
        return await self._tool_system_proxy(action, cfg, params)

    async def _tool_system_proxy(self, action: str, cfg: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        if not action.startswith("proxy_"):
            return await self._tool_system_model_mcp_ops(action, cfg, params)
        from .clash_ctl import ClashControllerClient
        from .proxy import resolve_proxy_settings
        net = dict((cfg.get("network") or {}) if isinstance(cfg, dict) else {})
        ctl = ClashControllerClient(net)
        pref_group = str(params.get("group") or net.get("clashGroup") or "").strip()

        if action == "proxy_status":
            st = resolve_proxy_settings(net)
            sm = await ctl.list_selector_groups(preferred_group=pref_group)
            node, ms, conn = sm.get("activeNode") or "", int(sm.get("activeDelayMs") or 0), bool(sm.get("connected"))
            msg = (f"代理已连接，当前节点「{node}」" + (f"（{ms}ms）" if ms > 0 else "") + "。") if conn else "未检测到本地 Clash/Mihomo 代理控制器。"
            return {"ok": True, "mode": "sync", "proxy": {**st, "controllerConnected": conn, "activeGroup": sm.get("activeGroup") or "", "activeNode": node, "activeDelayMs": ms}, "spokenSummary": msg}

        if action == "proxy_nodes":
            res = await ctl.list_selector_groups(preferred_group=pref_group)
            grp = res.get("activeGroup") or ""
            gobj = next((g for g in (res.get("groups") or []) if g.get("name") == grp), None)
            nodes = [n.get("name") for n in (gobj.get("nodes") or []) if not n.get("isMeta")] if gobj else []
            return {"ok": bool(res.get("connected")), "mode": "sync", "proxy": res,
                    "spokenSummary": f"策略组「{grp}」有 {len(nodes)} 个节点，当前在「{res.get('activeNode') or '未知'}」。" if res.get("connected") else "未连接到本地代理控制器。"}

        sm = await ctl.list_selector_groups(preferred_group=pref_group)
        grp = pref_group or str(sm.get("activeGroup") or "")
        if not grp:
            return {"ok": False, "mode": "sync", "spokenSummary": "未找到可用的代理策略组，请确认 Clash/Mihomo 已启动。"}
        return await self._tool_system_proxy_ops(action, ctl, sm, grp, params)

    async def _tool_system_proxy_ops(self, action: str, ctl: Any, sm: dict[str, Any], grp: str, params: dict[str, Any]) -> dict[str, Any]:
        if action == "proxy_test_delay":
            res = await ctl.test_group_delays(grp, timeout_ms=int(params.get("timeout_ms") or 3500))
            delays = res.get("delays") or {}
            alive = sorted([(k, int(v)) for k, v in delays.items() if isinstance(v, (int, float)) and v > 0], key=lambda x: x[1])
            top_txt = "、".join([f"{k}({v}ms)" for k, v in alive[:3]])
            msg = f"测速完成，共 {len(alive)} 个可用节点，最快：{top_txt}。" if alive else "测速完成，但未测到可用低延迟节点。"
            return {"ok": bool(res.get("ok")), "mode": "sync", "result": res, "fastest": alive[:5], "spokenSummary": msg}

        if action == "proxy_select":
            want = str(params.get("node") or "").strip()
            gobj = next((g for g in (sm.get("groups") or []) if g.get("name") == grp), None)
            all_nodes = [str(n.get("name") or "") for n in (gobj.get("nodes") or [])] if gobj else []
            target = want if want in all_nodes else next((n for n in all_nodes if want and want.lower() in n.lower()), want)
            res = await ctl.select_node(grp, target)
            if res.get("ok"):
                try:
                    self.config_store.update({"network": {"clashGroup": grp}})
                except Exception:
                    pass
                return {"ok": True, "mode": "sync", "result": res, "spokenSummary": f"已切换代理节点到「{target}」。"}
            return {"ok": False, "mode": "sync", "result": res, "spokenSummary": f"切换代理节点失败：{res.get('error', '')}"}

        if action == "proxy_fastest":
            t_res = await ctl.test_group_delays(grp, timeout_ms=int(params.get("timeout_ms") or 3500))
            delays = t_res.get("delays") or {}
            alive = sorted([(k, int(v)) for k, v in delays.items() if isinstance(v, (int, float)) and v > 0], key=lambda x: x[1])
            if not alive:
                return {"ok": False, "mode": "sync", "result": t_res, "spokenSummary": "测速未发现可用代理节点，无法自动切换。"}
            best_node, best_ms = alive[0]
            s_res = await ctl.select_node(grp, best_node)
            if s_res.get("ok"):
                try:
                    self.config_store.update({"network": {"clashGroup": grp}})
                except Exception:
                    pass
                return {"ok": True, "mode": "sync", "node": best_node, "delayMs": best_ms, "fastest": alive[:5],
                        "spokenSummary": f"测速完成，已自动切到最快节点「{best_node}」（{best_ms}ms）。"}
            return {"ok": False, "mode": "sync", "result": s_res, "spokenSummary": f"测到最快节点「{best_node}」，但切换失败：{s_res.get('error', '')}"}

        return {"ok": False, "mode": "sync", "spokenSummary": f"不支持的代理操作：{action}"}

    async def _tool_workspace_workers_rules(self, action: str, proj: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        pid = proj["id"]
        if action in ("list_workers", "spawn_worker", "reply_worker", "cancel_worker", "cancel_all_workers"):
            wm = getattr(self, "worker_manager", None) or getattr(self.orchestrator, "worker_manager", None)
            if wm is None:
                return {"ok": False, "mode": "sync", "spokenSummary": "后台 Worker 管理器尚未就绪。"}
            if action == "list_workers":
                wks = wm.list_workers(pid)
                working = sum(1 for w in wks if w.get("status") in ("working", "queued"))
                needs = sum(1 for w in wks if w.get("status") == "needs_you")
                return {"ok": True, "mode": "sync", "workers": wks,
                        "spokenSummary": f"当前有 {len(wks)} 个后台 Worker，{working} 个运行中，{needs} 个等待你回复。"}
            if action == "spawn_worker":
                prompt = str(params.get("prompt") or params.get("query") or "").strip()
                if not prompt:
                    return {"ok": False, "mode": "sync", "spokenSummary": "请告诉我要派发给后台 Worker 的任务内容。"}
                wk = wm.spawn(project_id=pid, role=str(params.get("role") or "general"), prompt=prompt)
                return {"ok": True, "mode": "sync", "worker": wk, "spokenSummary": f"已派发后台 Worker「{wk.get('role') or 'general'}」开始执行。"}
            if action == "reply_worker":
                wid = str(params.get("worker_id") or "").strip()
                ans = str(params.get("answer") or params.get("query") or "").strip()
                if not wid:
                    need = next((w for w in wm.list_workers(pid) if w.get("status") == "needs_you"), None)
                    wid = str(need["id"]) if need else ""
                if not wid:
                    return {"ok": False, "mode": "sync", "spokenSummary": "当前没有等待回复的后台 Worker。"}
                wk = wm.reply(wid, ans)
                return {"ok": True, "mode": "sync", "worker": wk, "spokenSummary": "已将你的回复传给后台 Worker，它将继续执行。"}
            if action == "cancel_worker":
                wid = str(params.get("worker_id") or "").strip()
                if not wid:
                    act = next((w for w in wm.list_workers(pid) if w.get("status") in ("working", "queued", "needs_you")), None)
                    wid = str(act["id"]) if act else ""
                if not wid:
                    return {"ok": False, "mode": "sync", "spokenSummary": "当前没有运行中的后台 Worker。"}
                wk = wm.cancel(wid)
                return {"ok": True, "mode": "sync", "worker": wk, "spokenSummary": f"已取消后台 Worker {wid}。"}
            wm.cancel_all()
            return {"ok": True, "mode": "sync", "spokenSummary": "已取消全部后台 Worker 任务。"}
        return await self._tool_workspace_rules_knowledge(action, params)

    async def _tool_workspace_rules_knowledge(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        if action in ("list_rules", "create_rule", "toggle_rule", "delete_rule"):
            rs = getattr(self, "rules_store", None)
            if rs is None:
                return {"ok": False, "mode": "sync", "spokenSummary": "规则库尚未就绪。"}
            if action == "list_rules":
                rules = rs.list_rules()
                en_cnt = sum(1 for r in rules if r.get("enabled", True))
                titles = [str(r.get("title") or "") for r in rules[:4]]
                return {"ok": True, "mode": "sync", "rules": rules,
                        "spokenSummary": f"共有 {len(rules)} 条规则（启用 {en_cnt} 条）" + (f"：{', '.join(titles)}。" if titles else "。")}
            if action == "create_rule":
                title = str(params.get("title") or "语音新增规则").strip()
                content = str(params.get("content") or params.get("query") or "").strip()
                if not content:
                    return {"ok": False, "mode": "sync", "spokenSummary": "请告诉我这条规则的具体内容。"}
                rule = rs.create_rule(title=title, content=content, scope=str(params.get("scope") or "all"), enabled=bool(params.get("enabled", True)))
                return {"ok": True, "mode": "sync", "rule": rule, "spokenSummary": f"已添加规则「{rule.get('title') or title}」。"}
            rid = str(params.get("rule_id") or "").strip()
            q = str(params.get("query") or params.get("title") or "").strip().lower()
            if not rid and q:
                hit = next((r for r in rs.list_rules() if q in str(r.get("title") or "").lower()), None)
                rid = str(hit["id"]) if hit else ""
            if not rid:
                return {"ok": False, "mode": "sync", "spokenSummary": "没找到匹配的规则。"}
            if action == "toggle_rule":
                en = bool(params.get("enabled", True))
                upd = rs.update_rule(rid, {"enabled": en})
                if not upd:
                    return {"ok": False, "mode": "sync", "spokenSummary": f"未找到规则 {rid}。"}
                return {"ok": True, "mode": "sync", "rule": upd, "spokenSummary": f"已{'启用' if en else '停用'}规则「{upd.get('title') or rid}」。"}
            ok = bool(rs.delete_rule(rid))
            return {"ok": ok, "mode": "sync", "deletedId": rid, "spokenSummary": "已删除该条规则。" if ok else f"未找到规则 {rid}。"}
        return await self._tool_workspace_knowledge(action, params)

    async def _tool_workspace_knowledge(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        if action in ("get_knowledge", "update_knowledge"):
            from ..agent.knowledge import read_knowledge_bundle, save_knowledge_bundle
            if action == "get_knowledge":
                kb = read_knowledge_bundle()
                filled = [k for k, v in kb.items() if isinstance(v, str) and v.strip()]
                return {"ok": True, "mode": "sync", "knowledge": kb, "spokenSummary": f"知识库已加载，当前有 {len(filled)} 个经验模块有内容。"}
            fld = str(params.get("field") or "gameplayExperience").strip()
            content = str(params.get("content") or params.get("query") or "").strip()
            fmap = {
                "modelingExperience": "modeling_experience", "scenePropExperience": "scene_prop_experience",
                "mapExperience": "map_experience", "gameplayExperience": "gameplay_experience",
                "uiUxExperience": "ui_ux_experience", "animationVfxExperience": "animation_vfx_experience",
            }
            kw_key = fmap.get(fld)
            if not kw_key:
                return {"ok": False, "mode": "sync", "spokenSummary": f"不支持的知识库字段：{fld}"}
            upd = save_knowledge_bundle(**{kw_key: content})
            return {"ok": True, "mode": "sync", "knowledge": upd, "spokenSummary": f"已更新知识库「{fld}」。"}
        return {"ok": False, "mode": "sync", "spokenSummary": f"不支持的工作区操作：{action}"}

    async def _tool_system_model_mcp_ops(self, action: str, cfg: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
        if action == "model_status":
            eng = dict((cfg.get("engine") or {}) if isinstance(cfg, dict) else {})
            prov, mdl = eng.get("provider") or "cli_agy", eng.get("model") or "默认模型"
            return {"ok": True, "mode": "sync", "engine": eng, "spokenSummary": f"当前主力引擎是 {prov}，模型为 {mdl}。"}
        if action == "model_switch":
            prov = str(params.get("provider") or "").strip().lower()
            mdl = str(params.get("model") or "").strip()
            alias = {"agy": "cli_agy", "antigravity": "cli_agy", "claude": "cli_claude", "codex": "cli_codex", "gemini": "gemini_api"}
            prov = alias.get(prov, prov)
            patch: dict[str, Any] = {}
            if prov:
                patch["provider"] = prov
            if mdl:
                patch["model"] = mdl
            if not patch:
                return {"ok": False, "mode": "sync", "spokenSummary": "请告诉我要切换的引擎或模型名称。"}
            self.config_store.update({"engine": patch})
            return {"ok": True, "mode": "sync", "engine": patch, "spokenSummary": f"已切换主力引擎配置：{prov or '保持原引擎'} / {mdl or '默认模型'}。"}
        if action in ("mcp_status", "mcp_start_tunnel", "mcp_stop_tunnel"):
            gw = getattr(self, "mcp_gateway", None)
            if gw is None:
                st = self._get_mcp_info() if self._get_mcp_info else {}
                return {"ok": bool(st), "mode": "sync", "gateway": st, "spokenSummary": "已返回 MCP 网关状态。" if st else "MCP 网关尚未绑定。"}
            if action == "mcp_status":
                st = gw.status()
                tun = st.get("tunnelUrl") or ""
                return {"ok": True, "mode": "sync", "gateway": st,
                        "spokenSummary": f"MCP 网关运行中，外网隧道{'已开启：' + tun if tun else '未开启'}。"}
            if action == "mcp_start_tunnel":
                t_mode = str(params.get("tunnel_mode") or "").strip() or None
                st = await gw.start(with_tunnel=True, tunnel_mode=t_mode)
                self.config_store.update({"mcpGateway": {"autoStart": True}})
                await self._broadcast({"type": "mcp_gateway_status", "gateway": st})
                return {"ok": True, "mode": "sync", "gateway": st, "spokenSummary": "已开启 MCP 外网隧道。"}
            st = await gw.stop(keep_tunnel=False)
            self.config_store.update({"mcpGateway": {"autoStart": False}})
            await self._broadcast({"type": "mcp_gateway_status", "gateway": st})
            return {"ok": True, "mode": "sync", "gateway": st, "spokenSummary": "已关闭 MCP 外网隧道。"}
        if action == "ops_cancel_all":
            from .op_registry import get_op_registry
            cnt = get_op_registry().cancel_all()
            return {"ok": True, "mode": "sync", "cancelled": cnt, "spokenSummary": f"已中断全部运行中的后台操作（共 {cnt} 项）。"}
        if action in ("engine_list", "engine_status", "engine_switch"):
            reg = getattr(self, "engine_registry", None)
            if reg is None:
                return {"ok": False, "mode": "sync", "spokenSummary": "游戏引擎插件注册表尚未就绪。"}
            if action == "engine_switch":
                eid = str(params.get("engine_id") or params.get("node") or params.get("model") or "").strip().lower()
                res = reg.set_active(eid)
                ok = bool(res.get("ok"))
                return {**res, "mode": "sync", "spokenSummary": f"已切换到游戏引擎：{eid}。" if ok else f"切换游戏引擎失败：{res.get('error', '')}"}
            cat = reg.voice_capabilities_catalog()
            names = ", ".join(cat.get("engines", {}).keys()) or "无"
            return {"ok": True, "mode": "sync", "catalog": cat, "spokenSummary": f"当前激活引擎为 {cat.get('activeEngine')}，可用引擎：{names}。"}
        return {"ok": False, "mode": "sync", "spokenSummary": f"不支持的系统操作：{action}"}
