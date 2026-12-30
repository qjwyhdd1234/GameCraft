"""FastAPI + WebSocket local backend for GameCraft."""

from __future__ import annotations

import asyncio
import base64
import html
import ipaddress
import socket
from contextlib import asynccontextmanager
from functools import wraps
import logging
import json
from pathlib import Path
import plistlib
import os
import subprocess
import re
import sqlite3
import sys
import threading
import time
from typing import Any, Literal
from urllib.parse import quote, urlsplit
import uuid

from fastapi import Body, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import AliasChoices, BaseModel, Field

from . import __version__
from .agent.diagnostics import (
    get_diagnostic_for_message,
    list_recent_diagnostics,
    load_latest_diagnostic,
)
from .agent.feature_builder import (
    builds_stats,
    delete_build_step,
    get_next_resumable_step,
    load_builds,
    update_build_step,
    upsert_feature_plan,
)
from .agent.knowledge import read_knowledge_bundle, save_knowledge_bundle
from .agent.rules import RulesStore
from .agent.models import (
    decompose_snapshot_with_vlm,
    discover_agy_models,
    discover_claude_models,
    check_codex_login,
    discover_codex_models,
    discover_gemini_cli_models,
    enrich_catalog_models,
    find_agy_bin,
    find_claude_bin,
    find_codex_bin,
    find_gemini_cli_bin,
    probe_remote_provider,
)
_ORCHESTRATOR_IMPORT_ERROR: str | None = None
try:
    from .agent.orchestrator import AgentOrchestrator
except Exception as _exc:
    AgentOrchestrator = None  # type: ignore[assignment]
    _ORCHESTRATOR_IMPORT_ERROR = f"AgentOrchestrator import failed: {_exc}"
from .agent.tools import _safe_project_path
try:
    from .agent.workers import WorkerManager
except Exception as _exc:
    WorkerManager = None  # type: ignore[assignment]
    _ORCHESTRATOR_IMPORT_ERROR = _ORCHESTRATOR_IMPORT_ERROR or f"WorkerManager import failed: {_exc}"
from .agent.runtime import planner_pool
from .agent.workflow import run_independent_visual_critic, update_session_facts_and_compact
from .config import (
    SNAPSHOTS_DIR,
    ConfigStore,
    bundle_root,
    get_local_auth_token,
    dev_origins_enabled,
    is_allowed_local_origin,
    validate_http_token_from_scope,
    validate_ws_connection,
)
from .db import StudioDB
from .engines.ai_native import (
    apply_declarative_scene_patch,
    build_ai_evidence_packet,
    export_scene_spatial_graph,
)
from .engines.cc_switch import (
    discover_cc_switch_providers,
    find_cc_switch_db,
    resolve_cc_switch_provider,
)
from .engines.canvas_assets import canvas_files
from .engines.desktop_uia import WindowsUiaController
from .engines.git_diff import inspect_workspace_git_diff
from .engines.live_tuning import (
    PROGRESS_FRAMES_DIR,
    QUICK_FRAMES_DIR,
    READ_LIGHTING_LUAU,
    READ_STUDIO_UI_LUAU,
    TIME_OF_DAY_PRESETS,
    build_apply_lighting_luau,
    build_apply_studio_object_luau,
    build_apply_studio_ui_luau,
    build_list_studio_objects_luau,
    build_live_tuning_attr_luau,
    collect_showcase_media,
    compress_quick_frame_to_data_url,
    get_progress_frame_path,
    list_evolutions,
    patch_luau_config_param,
    scan_project_configs,
)
from .engines.mcp_gateway import (
    GameCraftMcpGateway,
    build_session_handoff_brief,
    copy_handoff_to_os_clipboard,
    ingest_gemini_web_image,
)
from .engines.op_registry import OperationCancelledError, get_op_registry
from .engines.platforms import get_platform_adapter
from .engines.roblox_companion import (
    get_companion_status,
    install_companion_plugin,
    record_human_heartbeat,
    uninstall_companion_plugin,
)
from .engines.run_stream_hub import RunStreamHub, TERMINAL_EVENT_TYPES as _RUN_TERMINAL_EVENT_TYPES
from .engines.usage_tracker import collect_usage_snapshot
from .engines.updater import get_update_manager
from .engines.viewport_stream import ViewportStreamManager
from .engines.voice_adapter import VoiceAdapterEngine
from .engines.intent_resolution import (
    PendingOperationStore,
    build_operation_receipt,
    resolve_intent,
)
try:
    from .agent.tools import READ_ONLY_TOOL_NAMES as _READ_ONLY_TOOL_NAMES
except Exception:  # pragma: no cover - degraded mode fallback
    _READ_ONLY_TOOL_NAMES = frozenset(
        {
            "read_file",
            "list_files",
            "search_files",
            "get_project_info",
            "studio_capture",
            "capture_viewport",
            "studio_inspect",
            "get_scene_graph",
            "inspect_model",
            "list_models",
            "get_diff",
        }
    )
_NON_MUTATING_TOOL_NAMES = frozenset(_READ_ONLY_TOOL_NAMES) | frozenset(
    {"checkpoint", "ask_user", "intent_resolution", "critic", "gate", "verify"}
)
from .engines.voice_realtime import VoiceRealtimeEngine
from .engines.proxy import apply_system_proxy_to_env, format_network_error, resolve_proxy_settings
from .engines.clash_ctl import ClashControllerClient
from .engines.sam_engine import get_sam_status, is_sam_ready
from .engines.spatial_3d import ground_2d_render_pick, inspect_glb_hierarchy, save_threejs_model_pick
from .engines.spatial_studio import (
    AUDIT_SCENE_LUAU,
    CAPTURE_METADATA_LUAU,
    capture_studio_motion_preview,
    capture_studio_multi_angle_snapshots,
    capture_studio_spatial_snapshot,
    ground_studio_pick,
    isolate_render_studio_model,
    render_pick_visuals,
    verify_studio_gameplay,
)
from .engines.studio_bridge import StudioBridge
from .engines.entity_inspector import EntityInspector
from .api_stage2_ui import create_stage2_ui_router
from .engines.mcp_client.manager import McpClientManager
from .api_stage3_pipelines import create_stage3_pipelines_router
from .api_stage4_onboarding import create_stage4_onboarding_router
from .engines.visual_parser import (
    build_hybrid_studio_regions,
    classify_visual_asset,
    extract_palette_summary,
    fallback_local_regions,
    refine_regions_with_contours,
    render_side_by_side_compare,
    segment_object_at_point,
)


# ---------------------------------------------------------------------------
# Request Schemas
# ---------------------------------------------------------------------------

class NewWebProjectReq(BaseModel):
    expectedProjectId: str = Field(min_length=1, max_length=256)


GameEngine = Literal["roblox", "web", "mini_wx", "mini_tt", "godot"]


class NewGameProjectReq(NewWebProjectReq):
    kind: GameEngine
    name: str = Field(default="", max_length=80)


class ProjectAddReq(BaseModel):
    root: str
    name: str | None = None
    kind: str = "roblox"


class SessionCreateReq(BaseModel):
    expectedKind: GameEngine | None = None
    project_id: str | None = None
    title: str = "新对话"
    provider: str | None = None


class SessionUpdateReq(BaseModel):
    title: str | None = None
    provider: str | None = None
    gemini_web_url: str | None = None


class CaptureStudioReq(BaseModel):
    project_id: str | None = None
    session_id: str = ""
    title: str = "Roblox Studio 实机快照"
    parent_snapshot_id: str = ""
    restore_parent_camera: bool = False
    camera_preset: str = "current"
    target_path: str = ""
    auto_decompose: bool = False
    multi_angle: bool = False
    angles: list[str] | None = None


class ExecuteLuauReq(BaseModel):
    project_id: str | None = None
    script: str
    timeout: float = 45.0


class MapReferenceReq(BaseModel):
    project_id: str | None = None
    rel_path: str
    title: str = ""


class LockCameraReq(BaseModel):
    project_id: str | None = None
    snapshot_id: str = ""
    name: str = "对齐效果图主视角"


class CompareSheetReq(BaseModel):
    project_id: str | None = None
    snapshot_id: str


class OpenAssetSnapshotReq(BaseModel):
    project_id: str | None = None
    rel_path: str
    title: str = ""


class IsolateRenderReq(BaseModel):
    project_id: str | None = None
    target_path: str = ""
    query: str = ""
    source_snapshot_id: str = ""
    pick_id: str = ""


class SegmentPointReq(BaseModel):
    u: float = Field(ge=0.0, le=1.0)
    v: float = Field(ge=0.0, le=1.0)


class SegmentRefineReq(BaseModel):
    pick_id: str | None = None
    prompt_points: list[dict[str, Any]] = Field(default_factory=list)
    box: list[float] | None = None


class SnapshotPickReq(BaseModel):
    u: float = Field(ge=0.0, le=1.0)
    v: float = Field(ge=0.0, le=1.0)
    box: list[float] | None = None
    radius: float = Field(default=14.0, ge=2.0, le=80.0)


class Model3DPickReq(BaseModel):
    project_id: str | None = None
    model_rel_path: str
    screenshot_data_url: str
    u: float = Field(ge=0.0, le=1.0)
    v: float = Field(ge=0.0, le=1.0)
    box: list[float] | None = None
    hit_mesh_name: str
    local_point: list[float]
    local_normal: list[float] | None = None
    hit_bbox: dict[str, Any] | None = None
    all_parts: list[dict[str, Any]] = Field(default_factory=list)
    camera_state: dict[str, Any] | None = None


class ChatTurnReq(BaseModel):
    request_id: str | None = None
    model_context: dict[str, Any] | None = None
    session_id: str
    message: str = ""
    project_id: str | None = None
    pick_ids: list[str] = Field(default_factory=list)
    focused_part_paths: list[str] = Field(default_factory=list)
    mentioned_files: list[str] = Field(default_factory=list)
    mode: str = "agent"
    speed: str | None = None
    workflow_domain: str | None = None
    feature_build: dict[str, Any] | None = None
    provider: str | None = None
    model: str | None = None
    effort: str | None = None
    user_confirmed: bool = False
    pending_operation_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("pending_operation_id", "pendingOperationId"),
    )
    confirmation_decision: str | None = Field(
        default=None,
        validation_alias=AliasChoices("confirmation_decision", "confirmationDecision"),
    )
    preview_only: bool = Field(
        default=False,
        validation_alias=AliasChoices("preview_only", "previewOnly"),
    )
    locked_objects: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("locked_objects", "lockedObjects"),
    )
    locked_part_paths: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("locked_part_paths", "lockedPartPaths"),
    )
    editable_fields: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("editable_fields", "editableFields"),
    )
    require_approval_tools: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("require_approval_tools", "requireApprovalTools"),
    )
    approval_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("approval_id", "approvalId"),
    )
    hide_user_message: bool = Field(
        default=False,
        validation_alias=AliasChoices("hide_user_message", "hideUserMessage"),
    )


class RuntimeApprovalResolveReq(BaseModel):
    sessionId: str | None = Field(
        default=None,
        validation_alias=AliasChoices("sessionId", "session_id"),
    )
    projectId: str | None = Field(
        default=None,
        validation_alias=AliasChoices("projectId", "project_id"),
    )
    decision: str = "confirm"
    message: str | None = None


class IntentConfirmReq(BaseModel):
    pendingOperationId: str
    decision: str = "confirm"
    sessionId: str | None = None
    projectId: str | None = None


class BuildPlanReq(BaseModel):
    project_id: str | None = None
    goal: str = ""
    summary: str = ""
    mode: str = "append"
    steps: list[dict[str, Any]] | None = None


class BuildStepUpsertReq(BaseModel):
    project_id: str | None = None
    step_id: str
    status: str | None = None
    title: str | None = None
    note: str | None = None
    proof_path: str | None = None
    summary: str | None = None


class SceneGraphReq(BaseModel):
    focus_center: list[float] | None = None
    focus_radius: float = 280.0
    max_objects: int = 80
    grid_n: int = 7


class ScenePatchReq(BaseModel):
    patch: dict[str, Any]


class EvidencePacketReq(BaseModel):
    project_id: str | None = None
    snapshot_id: str = ""
    run_studio_assertions: bool = True


class SteerReq(BaseModel):
    message: str


class CheckpointCreateReq(BaseModel):
    project_id: str | None = None
    session_id: str = ""
    label: str = "手动存档点"
    save_studio: bool = True


class CheckpointRestoreReq(BaseModel):
    project_id: str | None = None
    restore_place: bool = False
    confirm_legacy: bool = False


class VisualCriticReq(BaseModel):
    project_id: str | None = None
    snapshot_id: str
    goal: str = "实机视觉质量与效果图一致性复审"


class ProviderProbeReq(BaseModel):
    protocol: str = "openai"
    base_url: str = ""
    api_key: str = ""


class CcSwitchProbeReq(BaseModel):
    cc_id: str


class KnowledgeUpdateReq(BaseModel):
    modelingExperience: str | None = None
    scenePropExperience: str | None = None
    mapExperience: str | None = None
    gameplayExperience: str | None = None
    uiUxExperience: str | None = None
    animationVfxExperience: str | None = None
    debugOptExperience: str | None = None
    designOrchestrationExperience: str | None = None
    audioCameraFeelExperience: str | None = None
    verificationRules: str | None = None
    userMemory: str | None = None


class RuleCreateReq(BaseModel):
    title: str
    content: str
    scope: str = "always"
    enabled: bool = True
    priority: int = 50


class RuleUpdateReq(BaseModel):
    title: str | None = None
    content: str | None = None
    scope: str | None = None
    enabled: bool | None = None
    priority: int | None = None


class UpdaterCheckReq(BaseModel):
    repo_url: str | None = None
    token: str | None = None
    branch: str | None = None
    include_prerelease: bool | None = None


class ProxySelectReq(BaseModel):
    group: str
    node: str


class ProxyDelayReq(BaseModel):
    group: str = ""
    nodes: list[str] | None = None
    timeout_ms: int = Field(default=3500, ge=500, le=10000)


class MotionCaptureReq(BaseModel):
    project_id: str | None = None
    target_path: str = ""
    query: str = ""
    step_luau: str = ""
    frame_count: int = 8
    interval_sec: float = 0.18
    in_playtest: bool = False
    title: str = ""


class GameplayVerifyReq(BaseModel):
    project_id: str | None = None
    test_goal: str = "实机运行玩法与交互自检"
    navigate_to: str = ""
    key_actions: list[dict[str, Any]] | None = None
    client_test_luau: str = ""
    server_test_luau: str = ""
    capture_motion: bool = True
    stop_after: bool = True


class QaCheckScriptsReq(BaseModel):
    project_id: str | None = None
    all_files: bool = True
    changed_files: list[str] | None = None


class QaInstallToolsReq(BaseModel):
    project_id: str | None = None
    tools: list[str] | None = None


class QaCheckModelReq(BaseModel):
    project_id: str | None = None
    path: str = ""
    max_triangles: int | None = None
    max_texture_side: int | None = None


class QaCheckSecurityReq(BaseModel):
    project_id: str | None = None
    max_remotes: int = Field(default=24, ge=1, le=60)
    stop_after: bool = True


class QaCheckUiReq(BaseModel):
    project_id: str | None = None


class CompanionHeartbeatReq(BaseModel):
    action: str = "edit"
    studio_place: str = ""
    plugin_version: str = "1.0.0"
    yield_enabled: bool = True


class WorkerSpawnReq(BaseModel):
    project_id: str | None = None
    role: str = "modeling"
    prompt: str
    title: str = ""
    provider: str | None = None
    model: str | None = None
    effort: str | None = None
    isolated: bool | None = None
    readonly: bool | None = None
    allow_studio: bool | None = None


class WorkerReplyReq(BaseModel):
    answer: str


class AgentHookStatusReq(BaseModel):
    session_id: str = ""
    worker_id: str = ""
    state: str = "working"
    message: str = ""


class DesktopTreeReq(BaseModel):
    app: str
    max_nodes: int = 80


class DesktopClickReq(BaseModel):
    app: str
    index: int


class DesktopTypeReq(BaseModel):
    app: str
    index: int
    text: str


class DesktopShotReq(BaseModel):
    app: str
    out_path: str = ""
    project_id: str | None = None


_MAX_UPLOAD_IMAGE_BYTES = 30 * 1024 * 1024


def _disk_endpoint(fn):
    """Run a synchronous route as one unit, preserving its FastAPI signature."""
    @wraps(fn)
    async def offloaded(*args, **kwargs):
        return await asyncio.to_thread(fn, *args, **kwargs)

    return offloaded


class UploadImageReq(BaseModel):
    project_id: str | None = None
    data_url: str
    title: str = "剪贴板贴图参考"


class GenexBoardPatchReq(BaseModel):
    project_id: str | None = None
    path: str | None = None
    kind: str = "design"
    pick: str | None = None
    place: dict[str, Any] | None = None
    places: dict[str, Any] | None = None
    sticky: dict[str, Any] | None = None
    deleteStickyId: str | None = None
    markTold: bool = False
    note: str | None = None


class GenexBuildStepReq(BaseModel):
    project_id: str | None = None
    step_id: str
    status: str


class ImportSnapshotReq(BaseModel):
    project_id: str | None = None
    rel_path: str
    title: str = ""


def _snapshot_url(path_str: str) -> str:
    if not path_str:
        return ""
    p = Path(path_str).resolve()
    base = SNAPSHOTS_DIR.resolve()
    if base in p.parents:
        rel = p.relative_to(base).as_posix()
        return f"/api/snapshots/file/{quote(rel, safe='/')}"
    return ""


def _decorate_snapshot(snap: dict[str, Any] | None) -> dict[str, Any] | None:
    if not snap:
        return None
    out = dict(snap)
    out["imageUrl"] = _snapshot_url(out.get("image_path") or "")
    src_path = str((out.get("meta") or {}).get("sourcePath") or out.get("title") or "")
    out["contentClass"] = classify_visual_asset(src_path, source=str(out.get("source") or ""), title=str(out.get("title") or ""))
    return out


def _decorate_pick(pick: dict[str, Any] | None) -> dict[str, Any] | None:
    if not pick:
        return None
    out = dict(pick)
    out["annotatedUrl"] = _snapshot_url(out.get("annotated_path") or "")
    out["cropUrl"] = _snapshot_url(out.get("crop_path") or "")
    return out


def create_app(
    *,
    config_store: ConfigStore | None = None,
    db: StudioDB | None = None,
    studio_bridge: StudioBridge | None = None,
    frontend_dist: Path | None = None,
) -> FastAPI:
    cfg_store = config_store or ConfigStore()
    store_db = db or StudioDB()
    bridge = studio_bridge or StudioBridge()
    desktop_uia = WindowsUiaController()
    _pending_ops_path = (
        Path(store_db.path).parent / "pending_intent_ops.json"
        if getattr(store_db, "path", None)
        else None
    )
    pending_intent_ops = PendingOperationStore(store_path=_pending_ops_path)
    orchestrator: Any = None
    worker_manager: Any = None
    orchestrator_error: str | None = _ORCHESTRATOR_IMPORT_ERROR
    if AgentOrchestrator is not None:
        try:
            orchestrator = AgentOrchestrator(cfg_store, store_db, bridge)
            if WorkerManager is not None:
                worker_manager = WorkerManager(orchestrator, store_db, cfg_store)
            orchestrator.worker_manager = worker_manager
            orchestrator.desktop_uia = desktop_uia
        except Exception as _exc:
            orchestrator = None
            worker_manager = None
            orchestrator_error = f"AgentOrchestrator init failed: {_exc}"


    event_subscribers: set[WebSocket] = set()

    async def _broadcast_event(payload: dict[str, Any]) -> None:
        if not event_subscribers:
            return
        msg = dict(payload)
        if isinstance(msg.get("snapshot"), dict):
            msg["snapshot"] = _decorate_snapshot(msg["snapshot"])
        async def send_one(ws: WebSocket) -> None:
            try:
                await asyncio.wait_for(ws.send_json(msg), timeout=2.0)
            except Exception:
                event_subscribers.discard(ws)

        await asyncio.gather(*(send_one(ws) for ws in tuple(event_subscribers)))

    ui_mcp_manager = McpClientManager()
    mcp_gateway = GameCraftMcpGateway(
        db=store_db,
        config_store=cfg_store,
        studio_bridge=bridge,
        checkpoint_mgr=getattr(orchestrator, "checkpoints", None),
        broadcast=_broadcast_event,
    )
    if orchestrator is not None:
        orchestrator.get_active_session = lambda: mcp_gateway._active_session_id
    viewport_stream = ViewportStreamManager(bridge)
    if orchestrator is not None:
        orchestrator.viewport_stream = viewport_stream
    voice_adapter = VoiceAdapterEngine(
        db=store_db,
        config_store=cfg_store,
        studio_bridge=bridge,
        orchestrator=orchestrator,
        broadcast=_broadcast_event,
        get_mcp_info=mcp_gateway.status,
        get_active_session=lambda: mcp_gateway._active_session_id,
        viewport_stream=viewport_stream,
    )
    mcp_gateway.set_voice_adapter(voice_adapter)
    voice_realtime = VoiceRealtimeEngine(
        config_store=cfg_store,
        voice_adapter=voice_adapter,
        broadcast=_broadcast_event,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        bg_tunnel_task: asyncio.Task[Any] | None = None
        try:
            loaded_cfg = cfg_store.load()
            gw_cfg = (loaded_cfg.get("mcpGateway") or {}) if isinstance(loaded_cfg, dict) else {}
            desired_port = int(gw_cfg.get("port") or 47891)
            has_live_daemon = await asyncio.to_thread(mcp_gateway.tunnel.has_live_daemon, desired_port)
            # Always bind local loopback MCP (47891) for zero-tunnel Voice MCP + stdio bridge!
            await mcp_gateway.start(with_tunnel=False)
            if bool(gw_cfg.get("autoStart", False)) or has_live_daemon:
                t_mode = str(gw_cfg.get("tunnelMode") or "quick").strip().lower()
                adopted = await asyncio.to_thread(
                    mcp_gateway.tunnel.adopt_existing,
                    mcp_gateway._port,
                    desired_mode=t_mode if t_mode in ("quick", "named") else "",
                    expected_named_origin=str(gw_cfg.get("namedTunnelOrigin") or ""),
                )
                if adopted:
                    await _broadcast_event({"type": "mcp_gateway_status", "gateway": mcp_gateway.status()})
                elif bool(gw_cfg.get("autoStart", False)) and t_mode != "none":
                    async def _bg_start_tunnel() -> None:
                        try:
                            await mcp_gateway.start(with_tunnel=True)
                        except Exception:
                            pass

                    bg_tunnel_task = asyncio.create_task(_bg_start_tunnel(), name="GAS-McpAutoStartTunnel")
        except Exception:
            pass
        try:
            wd = getattr(_app.state, "evolution_watchdog", None)
            if wd is not None:
                await asyncio.to_thread(wd.check_and_recover_on_startup)
                if not getattr(_app.state, "degraded_mode", False):
                    await asyncio.to_thread(wd.mark_boot_healthy)
        except Exception:
            pass
        try:
            yield
        finally:
            await _shutdown(bg_tunnel_task)

    async def _shutdown(bg_tunnel_task: asyncio.Task[Any] | None) -> None:
        from .agent.runtime.adapters.http_pool import get_http_pool

        if bg_tunnel_task:
            bg_tunnel_task.cancel()
            await asyncio.gather(bg_tunnel_task, return_exceptions=True)
        # Stop producers before draining their connections. A failed voice or
        # MCP close must not skip the remaining shutdown hooks.
        async def close_resource(close):
            try:
                await close()
            except Exception as exc:
                logging.getLogger(__name__).warning("Shutdown failed for %s (%s)", getattr(close, "__name__", "resource"), type(exc).__name__)

        await close_resource(voice_realtime.shutdown)
        keep_tunnel = True
        try:
            loaded_exit = await asyncio.to_thread(cfg_store.load)
            gw_exit = (loaded_exit.get("mcpGateway") or {}) if isinstance(loaded_exit, dict) else {}
            keep_tunnel = bool(gw_exit.get("keepTunnelAlive", True))
        except (OSError, ValueError):
            pass
        await close_resource(lambda: mcp_gateway.stop(keep_tunnel=keep_tunnel))
        runtime_mcp = getattr(orchestrator, "_mcp_client_manager", None)
        closers = [ui_mcp_manager.close_all, planner_pool.shutdown, get_http_pool().aclose_all]
        if runtime_mcp is not None and runtime_mcp is not ui_mcp_manager:
            closers.append(runtime_mcp.close_all)
        await asyncio.gather(*(close_resource(close) for close in closers))
        try:
            from .engines.gemini_dock import shutdown_gemini_embed

            await asyncio.to_thread(shutdown_gemini_embed)
        except Exception:
            pass
        try:
            get_op_registry().cancel_all()
        except Exception:
            pass
        try:
            worker_manager.cancel_all()
        except Exception:
            pass
        try:
            desktop_uia.close()
        except Exception:
            pass
        try:
            viewport_stream.stop()
        except Exception:
            pass
        try:
            from .agent.runtime.web import get_preview_manager as _get_web_preview_mgr
            _get_web_preview_mgr().stop_all()
        except Exception:
            pass
        try:
            await bridge.close()
        except Exception:
            pass

    app = FastAPI(title="GameCraft", version=__version__, lifespan=lifespan)
    run_stream_hub = RunStreamHub()
    app.state.run_stream_hub = run_stream_hub
    app.state.degraded_mode = orchestrator is None
    app.state.orchestrator_error = orchestrator_error
    _cors_origins = [
        "http://127.0.0.1:47890",
        "http://localhost:47890",
        "http://[::1]:47890",
    ]
    if dev_origins_enabled():
        _cors_origins.extend([
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:5174",
            "http://localhost:5174",
            "http://127.0.0.1:5178",
            "http://localhost:5178",
        ])
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(PermissionError)
    async def _handle_permission_error(_request: Request, exc: PermissionError):
        return JSONResponse(status_code=403, content={"detail": str(exc) or "Forbidden path"})

    class _CancelableOpASGIMiddleware:
        """Pure ASGI middleware tracking X-GameCraft-Op-Id without Starlette BaseHTTPMiddleware traceback spam."""

        def __init__(self, inner_app):
            self.inner_app = inner_app

        async def __call__(self, scope, receive, send):
            if scope.get("type") != "http":
                await self.inner_app(scope, receive, send)
                return
            path = str(scope.get("path") or "")
            if path.startswith("/api/ops/"):
                await self.inner_app(scope, receive, send)
                return
            op_id = ""
            for k, v in scope.get("headers") or ():
                if k.lower() in (b"x-gamecraft-op-id", b"x-dreamcraft-op-id"):
                    op_id = v.decode("latin-1", errors="ignore").strip()
                    break
            if not op_id:
                try:
                    await self.inner_app(scope, receive, send)
                except OperationCancelledError:
                    resp = JSONResponse(
                        status_code=499,
                        content={"ok": False, "cancelled": True, "detail": "操作已手动停止"},
                    )
                    await resp(scope, receive, send)
                return

            response_started = False

            async def _send_wrapper(message):
                nonlocal response_started
                if message.get("type") == "http.response.start":
                    response_started = True
                await send(message)

            reg = get_op_registry()
            cancelled_by_user = False
            try:
                async with reg.track(op_id, label=path) as op_entry:
                    try:
                        await self.inner_app(scope, receive, _send_wrapper)
                    except (asyncio.CancelledError, OperationCancelledError):
                        cancelled_by_user = bool(op_entry.cancel_event.is_set())
                        raise
            except (asyncio.CancelledError, OperationCancelledError) as exc:
                if not cancelled_by_user and isinstance(exc, asyncio.CancelledError):
                    raise
                if not response_started:
                    resp = JSONResponse(
                        status_code=499,
                        content={"ok": False, "cancelled": True, "detail": "操作已手动停止"},
                    )
                    await resp(scope, receive, send)

    app.add_middleware(_CancelableOpASGIMiddleware)

    def _parse_host_header(raw_host: str) -> str:
        raw = str(raw_host or "").strip().lower()
        match = re.fullmatch(r"(\[::1\]|[a-z0-9.]+)(?::([0-9]{1,5}))?", raw)
        if not match or (match[2] and not 1 <= int(match[2]) <= 65535):
            return ""
        return match[1].strip("[]")

    def _is_local_peer(address: str) -> bool:
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return False
        return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback

    def _public_http_path(path: str, method: str) -> bool:
        return method in ("GET", "HEAD") and (
            path in ("/api/health", "/", "/icon.png") or path.startswith("/assets/")
        )

    class _LocalSecurityASGIMiddleware:
        """Pure ASGI security boundary enforcing loopback Host, strict local Origin, and auth tokens."""

        def __init__(self, inner_app):
            self.inner_app = inner_app

        async def __call__(self, scope, receive, send):
            stype = scope.get("type")
            if stype not in ("http", "websocket"):
                await self.inner_app(scope, receive, send)
                return

            headers = {
                k.decode("latin-1", errors="ignore").lower(): v.decode("latin-1", errors="ignore").strip()
                for k, v in (scope.get("headers") or ())
            }
            raw_headers = [key.lower() for key, _ in scope.get("headers", ())]
            host = _parse_host_header(headers.get("host", ""))
            if raw_headers.count(b"host") != 1 or raw_headers.count(b"origin") > 1:
                host = ""
            client = scope.get("client") or ("", None)
            client_host = str(client[0] or "")
            server = scope.get("server") or ("", None)
            server_port = server[1] if isinstance(server[1], int) and server[1] > 0 else None

            # The existing Starlette and HTTPX in-process transports have no
            # TCP listener. A caller cannot select the ASGI server via Host.
            in_process = (
                (client_host == "testclient" and host == server[0] == "testserver")
                or (host == "test" and tuple(server) == ("test", None) and tuple(client) == ("127.0.0.1", 123))
            )
            local = in_process or (host in ("127.0.0.1", "localhost", "::1") and _is_local_peer(client_host))
            if stype == "http":
                if not local:
                    resp = JSONResponse(status_code=403, content={"detail": "Forbidden Host"})
                    await resp(scope, receive, send)
                    return
                method = str(scope.get("method") or "GET").upper()
                path = str(scope.get("path") or "")
                origin = headers.get("origin")
                if (origin is not None and not is_allowed_local_origin(origin, server_port=server_port)) or (
                    origin is None and headers.get("sec-fetch-site") == "cross-site"
                ):
                    resp = JSONResponse(status_code=403, content={"detail": "Forbidden Origin"})
                    await resp(scope, receive, send)
                    return
                preflight = method == "OPTIONS" and origin and headers.get("access-control-request-method")
                if (not in_process and not preflight and not _public_http_path(path, method)
                        and not validate_http_token_from_scope(scope)):
                    resp = JSONResponse(status_code=403, content={"detail": "Missing or invalid local auth token"})
                    await resp(scope, receive, send)
                    return
                await self.inner_app(scope, receive, send)
                return

            # WebSocket boundary check before any route handler calls accept()
            if not local:
                await send({"type": "websocket.close", "code": 1008, "reason": "Forbidden Host"})
                return
            ws_probe = WebSocket(scope, receive, send)
            ok, reason = validate_ws_connection(ws_probe, server_port=server_port)
            if not ok:
                await send({"type": "websocket.close", "code": 1008, "reason": reason})
                return
            await self.inner_app(scope, receive, send)

    app.add_middleware(_LocalSecurityASGIMiddleware)

    def _require_project(project_id: str | None) -> dict[str, str]:
        proj = cfg_store.get_project(project_id)
        if not proj or not proj.get("id") or not proj.get("root"):
            raise HTTPException(status_code=404, detail=f"Project not found: {project_id}")
        return proj

    def _ws_server_port(websocket: WebSocket) -> int | None:
        srv = websocket.scope.get("server") or ("", None)
        return srv[1] if isinstance(srv[1], int) and srv[1] > 0 else None

    @app.get("/api/ops/active")
    async def ops_list_active():
        ops = get_op_registry().list_active()
        upd_state = get_update_manager().get_state("")
        return {
            "ok": True,
            "ops": ops,
            "updaterBusy": upd_state.get("status") in ("downloading", "applying"),
        }

    @app.post("/api/ops/{op_id}/cancel")
    async def ops_cancel_one(op_id: str):
        return get_op_registry().cancel(op_id)

    @app.post("/api/ops/cancel-all")
    async def ops_cancel_all(stop_workers: bool = False, stop_playtest: bool = False):
        res = get_op_registry().cancel_all()
        upd = get_update_manager()
        upd_st = upd.get_state("")
        if upd_st.get("status") in ("downloading", "applying"):
            upd.cancel_apply()
            res["updaterCancelled"] = True
        if stop_workers:
            if worker_manager is not None:
                worker_manager.cancel_all()
                res["workersCancelled"] = True
            else:
                res["workersCancelled"] = False
                res["degradedMode"] = True
        if stop_playtest:
            try:
                await asyncio.wait_for(bridge.start_stop_play(False), timeout=6.0)
                res["playtestStopped"] = True
            except Exception:
                res["playtestStopped"] = False
        return res

    def _read_disk_build_identity() -> dict[str, Any]:
        build_meta: dict[str, Any] = {}
        try:
            _candidates = [
                Path(__file__).resolve().parent / "build_info.json",
                Path(__file__).resolve().parents[2] / "build_info.json",
            ]
            _meipass = getattr(sys, "_MEIPASS", None)
            if _meipass:
                _candidates.insert(0, Path(_meipass) / "build_info.json")
                _candidates.insert(1, Path(_meipass) / "gas" / "build_info.json")
            for _bp in _candidates:
                if _bp.is_file():
                    build_meta = json.loads(_bp.read_text(encoding="utf-8"))
                    break
        except Exception:
            build_meta = {}
        try:
            _exe_stat = os.stat(sys.executable)
            _exe_inode = int(_exe_stat.st_ino)
            _exe_size = int(_exe_stat.st_size)
        except Exception:
            _exe_inode = None
            _exe_size = None
        _dirty = build_meta.get("gitDirty")
        if _dirty is None and "buildDirty" in build_meta:
            _dirty = build_meta.get("buildDirty")
        return {
            "buildSha": str(build_meta.get("gitSha") or build_meta.get("buildSha") or ""),
            "buildDirty": _dirty,
            "buildTime": str(build_meta.get("buildTime") or build_meta.get("builtAt") or ""),
            "executableInode": _exe_inode,
            "executableSize": _exe_size,
        }

    from datetime import datetime as _dt, timezone as _tz

    _running_identity = {
        **_read_disk_build_identity(),
        "startedAt": _dt.now(_tz.utc).isoformat(),
    }

    def _version_mismatch_info(
        running_id: dict[str, Any],
        disk_id: dict[str, Any],
    ) -> dict[str, Any]:
        disk_ver = ""
        for cand in (bundle_root() / "version.json", Path(__file__).resolve().parents[2] / "version.json"):
            try:
                if cand.is_file():
                    data = json.loads(cand.read_text(encoding="utf-8"))
                    disk_ver = str(data.get("version") or "").strip()
                    if disk_ver:
                        break
            except Exception:
                continue
        installed_ver = ""
        if sys.platform == "darwin":
            plist_path = Path("/Applications/GameCraft.app/Contents/Info.plist")
            try:
                if plist_path.is_file():
                    with plist_path.open("rb") as fh:
                        pl = plistlib.load(fh)
                    installed_ver = str(pl.get("CFBundleShortVersionString") or "").strip()
            except Exception:
                installed_ver = ""
        ver_mismatch = bool(
            (disk_ver and disk_ver != __version__)
            or (installed_ver and installed_ver != __version__)
        )
        run_sha = str(running_id.get("buildSha") or "")
        disk_sha = str(disk_id.get("buildSha") or "")
        sha_mismatch = bool(run_sha and disk_sha and run_sha != disk_sha)
        run_ino = running_id.get("executableInode")
        disk_ino = disk_id.get("executableInode")
        inode_mismatch = bool(run_ino is not None and disk_ino is not None and run_ino != disk_ino)
        run_size = running_id.get("executableSize")
        disk_size = disk_id.get("executableSize")
        size_mismatch = bool(run_size is not None and disk_size is not None and run_size != disk_size)
        mismatch = bool(ver_mismatch or sha_mismatch or inode_mismatch or size_mismatch)
        target_ver = installed_ver or disk_ver or __version__
        diag = ""
        if mismatch:
            reasons: list[str] = []
            if ver_mismatch:
                reasons.append(f"版本号变化（运行 {__version__} vs 磁盘/已安装 {target_ver}）")
            if sha_mismatch:
                reasons.append(f"构建提交变化（运行 {run_sha} vs 磁盘 {disk_sha}）")
            if inode_mismatch or size_mismatch:
                reasons.append(
                    f"可执行文件已替换（运行 inode={run_ino}/size={run_size} vs 磁盘 inode={disk_ino}/size={disk_size}）"
                )
            diag = (
                f"当前运行的后端进程与磁盘版本不一致（{'；'.join(reasons)}），"
                "请完全退出并重启 GameCraft 以生效最新修复。"
            )
        return {
            "diskVersion": disk_ver or None,
            "installedAppVersion": installed_ver or None,
            "versionMismatch": mismatch,
            "restartRecommended": mismatch,
            "versionDiagnostic": diag or None,
        }

    @app.get("/api/health")
    async def health():
        degraded = bool(getattr(app.state, "degraded_mode", False))
        disk_id = _read_disk_build_identity()
        return {
            "ok": not degraded,
            "apiReady": True,
            "agentReady": not degraded,
            "version": __version__,
            "degradedMode": degraded,
            "orchestratorError": getattr(app.state, "orchestrator_error", None),
            "pid": os.getpid(),
            "executable": sys.executable,
            "executableInode": _running_identity["executableInode"],
            "executableSize": _running_identity["executableSize"],
            "buildSha": _running_identity["buildSha"],
            "buildDirty": _running_identity["buildDirty"],
            "buildTime": _running_identity["buildTime"],
            "startedAt": _running_identity["startedAt"],
            "diskBuildSha": disk_id["buildSha"],
            "diskBuildDirty": disk_id["buildDirty"],
            "diskBuildTime": disk_id["buildTime"],
            "diskExecutableInode": disk_id["executableInode"],
            "diskExecutableSize": disk_id["executableSize"],
            **_version_mismatch_info(_running_identity, disk_id),
        }

    @app.get("/api/agent/runtime-policy")
    async def get_agent_runtime_policy():
        from dataclasses import asdict as _asdict
        if orchestrator is None:
            return {"ok": False, "error": "orchestrator unavailable", "degradedMode": True}
        return {
            "ok": True,
            "policy": _asdict(orchestrator.policy_store.load()),
            "usageSummary": orchestrator.usage_ledger.summarize(limit=100),
        }

    @app.put("/api/agent/runtime-policy")
    async def update_agent_runtime_policy(body: dict[str, Any]):
        from dataclasses import asdict as _asdict
        if orchestrator is None:
            raise HTTPException(status_code=503, detail="orchestrator unavailable")
        pol = orchestrator.policy_store.save(body if isinstance(body, dict) else {})
        return {"ok": True, "policy": _asdict(pol)}

    @app.get("/api/agent/usage-ledger")
    async def get_agent_usage_ledger(limit: int = 50, project_id: str = "", session_id: str = ""):
        if orchestrator is None:
            return {"ok": False, "error": "orchestrator unavailable", "recent": [], "summary": {}}
        import inspect

        sum_kwargs: dict[str, Any] = {"limit": max(limit, 100)}
        list_kwargs: dict[str, Any] = {"limit": limit}
        if project_id:
            sum_kwargs["project_id"] = project_id
            list_kwargs["project_id"] = project_id
        if session_id:
            sum_kwargs["session_id"] = session_id
            list_kwargs["session_id"] = session_id

        def _filter_ledger_kwargs(fn, kw):
            try:
                sig = inspect.signature(fn)
                if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
                    return kw
                return {k: v for k, v in kw.items() if k in sig.parameters}
            except (TypeError, ValueError):
                return {"limit": kw["limit"]}

        return {
            "ok": True,
            "summary": orchestrator.usage_ledger.summarize(
                **_filter_ledger_kwargs(orchestrator.usage_ledger.summarize, sum_kwargs)
            ),
            "recent": orchestrator.usage_ledger.list_recent(
                **_filter_ledger_kwargs(orchestrator.usage_ledger.list_recent, list_kwargs)
            ),
        }

    @app.get("/api/engines")
    async def list_game_engines():
        reg = getattr(app.state, "engine_registry", None)
        if reg is None:
            return {"ok": False, "activeEngine": None, "engines": {}, "disabledEngines": {}}
        return {"ok": True, **reg.voice_capabilities_catalog()}

    @app.post("/api/engines/active")
    async def switch_active_engine(body: dict[str, Any]):
        reg = getattr(app.state, "engine_registry", None)
        if reg is None:
            raise HTTPException(status_code=503, detail="engine_registry unavailable")
        eid = str((body or {}).get("engineId") or (body or {}).get("engine_id") or "").strip()
        return reg.set_active(eid)

    @app.get("/api/open-cloud/pending")
    async def open_cloud_pending():
        from .engines.open_cloud import OpenCloudAssetCache
        cache = OpenCloudAssetCache()
        return {"ok": True, **cache.list_summary()}

    @app.post("/api/open-cloud/resume")
    async def open_cloud_resume(body: dict[str, Any]):
        from .engines.open_cloud import resume_pending_operation
        op_id = str((body or {}).get("operationId") or (body or {}).get("operation_id") or "").strip()
        if not op_id:
            raise HTTPException(status_code=400, detail="operationId is required")
        insert_flag = bool((body or {}).get("insertIntoScene", (body or {}).get("insert_into_scene", True)))
        studio_id = (body or {}).get("studioId") or (body or {}).get("studio_id") or None
        return await resume_pending_operation(
            bridge,
            op_id,
            insert_into_scene=insert_flag,
            studio_id=studio_id,
        )

    @app.get("/api/toolchain/status")
    async def toolchain_status():
        import shutil as _shutil
        import subprocess as _subproc
        from .engines.forma_runner import find_sculta_command
        from .engines.blender_runner import find_blender_exe

        def _probe_all() -> dict[str, Any]:
            sculta_info: dict[str, Any] = {
                "installed": False,
                "kind": "sculta",
                "path": "",
                "version": "",
                "hint": "npm install -g sculta-3d",
            }
            try:
                cmd, kind = find_sculta_command()
                sculta_info["installed"] = True
                sculta_info["kind"] = kind
                sculta_info["path"] = cmd[0] if cmd else ""
                try:
                    kw: dict[str, Any] = {"creationflags": getattr(_subproc, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
                    p = _subproc.run([*cmd, "--version"], capture_output=True, text=True, timeout=4, **kw)
                    ver = (p.stdout or p.stderr or "").strip().splitlines()
                    if ver:
                        sculta_info["version"] = ver[0][:64]
                except Exception:
                    pass
            except Exception:
                pass

            blender_info: dict[str, Any] = {
                "installed": False,
                "path": "",
                "version": "",
                "hint": "安装 Blender 4.2/5.x 或设置 BLENDER_EXE",
            }
            try:
                bpath = find_blender_exe()
                if bpath:
                    blender_info["installed"] = True
                    blender_info["path"] = bpath
                    try:
                        kw = {"creationflags": getattr(_subproc, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
                        p = _subproc.run([bpath, "--version"], capture_output=True, text=True, timeout=4, **kw)
                        ver = (p.stdout or "").strip().splitlines()
                        if ver:
                            blender_info["version"] = ver[0][:64]
                    except Exception:
                        pass
            except Exception:
                pass

            cfg = cfg_store.load()
            eng = cfg.get("engine") or {}
            clis: dict[str, Any] = {}
            for key, cfg_key, names in (
                ("antigravity", "agyBin", ("agy", "agy.exe", "antigravity")),
                ("codex", "codexBin", ("codex", "codex.exe")),
                ("gemini", "geminiCliBin", ("gemini", "gemini.cmd", "gemini.exe")),
            ):
                custom_p = str(eng.get(cfg_key) or "").strip()
                resolved = custom_p if (custom_p and os.path.isfile(custom_p)) else ""
                if not resolved:
                    for nm in names:
                        hit = _shutil.which(nm)
                        if hit:
                            resolved = hit
                            break
                clis[key] = {"installed": bool(resolved), "path": resolved, "custom": bool(custom_p)}

            return {"sculta": sculta_info, "blender": blender_info, "clis": clis}

        probed = await asyncio.to_thread(_probe_all)
        try:
            studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.15)
            studio_st: dict[str, Any] = {"ok": True, "connected": any(s.get("id") and s.get("mode") != "Unavailable" for s in studios), "studios": studios}
        except Exception as exc:
            studio_st = {"ok": False, "connected": False, "studios": [], "error": str(exc)}
        sam_st = get_sam_status()
        mcp_st = mcp_gateway.status()
        return {"ok": True, **probed, "studio": studio_st, "sam": sam_st, "mcpGateway": mcp_st}

    @app.get("/api/diagnostics/latest")
    async def diagnostics_latest():
        return load_latest_diagnostic()

    @app.get("/api/diagnostics/turns")
    async def diagnostics_turns(limit: int = Query(default=20, ge=1, le=100)):
        latest_meta = load_latest_diagnostic()
        return {
            "ok": True,
            "reportPath": latest_meta["reportPath"],
            "jsonlPath": latest_meta["jsonlPath"],
            "turns": list_recent_diagnostics(limit=limit),
        }

    @app.get("/api/diagnostics/message/{message_id}")
    async def diagnostics_for_message(message_id: str):
        found = get_diagnostic_for_message(message_id)
        if not found:
            return {"ok": True, "found": False, "record": None, "reportMarkdown": ""}
        return {"ok": True, "found": True, **found}

    @app.get("/api/network/proxy")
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

    @app.get("/api/network/proxy/nodes")
    async def network_proxy_nodes():
        cfg = cfg_store.load()
        net = cfg.get("network") or {}
        ctl = ClashControllerClient(net)
        res = await ctl.list_selector_groups(preferred_group=str(net.get("clashGroup") or ""))
        return {"ok": True, **res}

    @app.post("/api/network/proxy/select")
    async def network_proxy_select(req: ProxySelectReq):
        cfg = cfg_store.load()
        net = cfg.get("network") or {}
        ctl = ClashControllerClient(net)
        res = await ctl.select_node(req.group, req.node)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error") or "切换代理节点失败")
        cfg_store.update({"network": {"clashGroup": req.group}})
        return res

    @app.post("/api/network/proxy/test-delay")
    async def network_proxy_test_delay(req: ProxyDelayReq):
        cfg = cfg_store.load()
        net = cfg.get("network") or {}
        ctl = ClashControllerClient(net)
        return await ctl.test_group_delays(req.group, nodes=req.nodes, timeout_ms=req.timeout_ms)

    # -- Auto-Updater (GitCode Releases / version.json / git pull) --
    @app.get("/api/updater/status")
    async def updater_status():
        cfg = cfg_store.load()
        upd = cfg.get("updater") or {}
        return get_update_manager().get_state(str(upd.get("repoUrl") or ""))

    @app.post("/api/updater/check")
    async def updater_check(req: UpdaterCheckReq | None = None):
        cfg = cfg_store.load()
        upd = dict(cfg.get("updater") or {})
        if req is not None:
            if req.repo_url is not None:
                upd["repoUrl"] = req.repo_url
            if req.token is not None:
                upd["token"] = req.token
            if req.branch is not None:
                upd["branch"] = req.branch
            if req.include_prerelease is not None:
                upd["includePrerelease"] = req.include_prerelease
        state = await get_update_manager().check(upd)
        try:
            cfg_store.update({"updater": {"lastCheckedAt": int(time.time())}})
        except Exception:
            pass
        return state

    @app.post("/api/updater/apply")
    async def updater_apply():
        cfg = cfg_store.load()
        upd = dict(cfg.get("updater") or {})
        return await get_update_manager().start_apply(upd)

    @app.post("/api/updater/cancel")
    async def updater_cancel():
        cfg = cfg_store.load()
        upd = cfg.get("updater") or {}
        return get_update_manager().cancel_apply(str(upd.get("repoUrl") or ""))

    @app.post("/api/updater/restart")
    async def updater_restart():
        return get_update_manager().trigger_restart_and_apply()

    @app.get("/api/config")
    async def get_config():
        return cfg_store.mask_for_ui()

    @app.patch("/api/config")
    async def patch_config(patch: dict[str, Any]):
        prev_cfg = cfg_store.load()
        prev_active_pid = str(prev_cfg.get("activeProjectId") or "").strip()
        try:
            updated = cfg_store.update(patch)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid configuration or stale secret placeholder") from exc
        new_active_pid = str(updated.get("activeProjectId") or "").strip()
        if prev_active_pid and prev_active_pid != new_active_pid:
            try:
                from .agent.runtime.g0_contracts import make_root_identity, normalize_engine_kind, observe_scope_epoch
                from .agent.runtime.web import emit_web_preview_event, get_preview_manager

                new_proj = cfg_store.get_project(new_active_pid) if new_active_pid else None
                if isinstance(new_proj, dict):
                    observe_scope_epoch(
                        project_id=new_active_pid,
                        engine_kind=normalize_engine_kind(
                            new_proj.get("engineKind") or new_proj.get("engine_kind") or new_proj.get("kind") or "roblox"
                        ),
                        root_identity=make_root_identity(new_proj.get("root")),
                        project_binding=new_proj,
                    )
                get_preview_manager().invalidate_project(project_id=prev_active_pid, stop_running=True)
                emit_web_preview_event(prev_active_pid, "project_switched")
            except Exception:
                pass
        if "network" in patch:
            try:
                apply_system_proxy_to_env(updated.get("network"))
            except Exception:
                pass
        return cfg_store.mask_for_ui(updated)

    @app.post("/api/projects/new-web")
    async def create_web_workspace(req: NewWebProjectReq):
        return await create_game_workspace(NewGameProjectReq(expectedProjectId=req.expectedProjectId, kind="web"))

    @app.post("/api/projects/new-game")
    async def create_game_workspace(req: NewGameProjectReq):
        if getattr(orchestrator, "running", None):
            raise HTTPException(status_code=409, detail="请先等待当前任务结束或停止任务。")
        try:
            updated = cfg_store.new_game_project(req.expectedProjectId, req.kind, req.name)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except OSError as exc:
            raise HTTPException(status_code=400, detail="创建工程目录失败，请检查磁盘空间和目录权限。") from exc
        return _project_registered(req.expectedProjectId, updated)

    @app.post("/api/projects")
    async def add_project(req: ProjectAddReq):
        prev_cfg = cfg_store.load()
        prev_active_pid = str(prev_cfg.get("activeProjectId") or "").strip()
        try:
            updated = cfg_store.add_project(req.root, req.name, req.kind)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return _project_registered(prev_active_pid, updated)

    def _project_registered(prev_active_pid: str, updated: dict[str, Any]):
        new_active_pid = str(updated.get("activeProjectId") or "").strip()
        if prev_active_pid and prev_active_pid != new_active_pid:
            try:
                from .agent.runtime.g0_contracts import make_root_identity, normalize_engine_kind, observe_scope_epoch
                from .agent.runtime.web import emit_web_preview_event, get_preview_manager

                new_proj = cfg_store.get_project(new_active_pid) if new_active_pid else None
                if isinstance(new_proj, dict):
                    observe_scope_epoch(
                        project_id=new_active_pid,
                        engine_kind=normalize_engine_kind(
                            new_proj.get("engineKind") or new_proj.get("engine_kind") or new_proj.get("kind") or "roblox"
                        ),
                        root_identity=make_root_identity(new_proj.get("root")),
                        project_binding=new_proj,
                    )
                get_preview_manager().invalidate_project(project_id=prev_active_pid, stop_running=True)
                emit_web_preview_event(prev_active_pid, "project_switched")
            except Exception:
                pass
        return cfg_store.mask_for_ui(updated)

    def _resolve_active_memory_scope(project_id: str) -> tuple[dict[str, str], Path, Path, dict[str, Any]]:
        cfg = cfg_store.load()
        active_pid = str(cfg.get("activeProjectId") or "").strip()
        if not active_pid:
            raise HTTPException(
                status_code=403,
                detail={"code": "SCOPE_CHANGED", "error": "当前无活动工程，已拒绝访问项目记忆。"},
            )
        proj = cfg_store.get_project(project_id)
        if proj is None:
            raise HTTPException(
                status_code=404,
                detail={"code": "TARGET_UNAVAILABLE", "error": f"Project not found: {project_id}"},
            )
        proj_id = str(proj.get("id") or "").strip()
        if proj_id != active_pid:
            raise HTTPException(
                status_code=403,
                detail={"code": "SCOPE_CHANGED", "error": "禁止跨工程读取或修改非活动工程的记忆。"},
            )
        root = Path(str(proj.get("root") or "")).resolve()
        db_path = root / ".gamecraft" / "memory.sqlite3"
        return proj, root, db_path, cfg

    def _memory_rev_token(item: dict[str, Any]) -> str:
        rev = item.get("rev")
        if rev is None:
            rev = item.get("revision")
        if rev is not None and str(rev).strip():
            return str(rev).strip()
        return "1"

    def _memory_current_rev(proj: dict[str, str], root: Path) -> str:
        try:
            from .memory.index import resolve_revision

            res = resolve_revision({**proj, "projectRoot": str(root)})
            return str(res.get("revision") or "")
        except Exception:
            return ""

    def _decorate_memory_item(item: dict[str, Any]) -> dict[str, Any]:
        raw_state = str(item.get("state") or item.get("status") or "").strip().lower()
        if item.get("forgotten") or raw_state == "forgotten":
            status = "forgotten"
        elif item.get("superseded") or raw_state == "superseded":
            status = "superseded"
        elif item.get("conflict") or raw_state == "conflict":
            status = "conflict"
        elif raw_state in ("fresh", "stale", "unknown", "superseded", "conflict", "forgotten"):
            status = raw_state
        elif item.get("stale"):
            status = "stale"
        else:
            status = "unknown"
        rev_tok = _memory_rev_token(item)
        return {
            **item,
            "rev": int(rev_tok) if rev_tok.isdigit() else item.get("rev", 1),
            "revision": rev_tok,
            "state": status,
            "status": status,
            "origin": str(item.get("origin") or "project"),
            "authority": str(item.get("authority") or "candidate"),
            "lastValidatedAt": float(item.get("lastValidatedAt") or item.get("updatedAt") or 0),
        }

    def _lookup_memory_row_owner(db_path: Path, memory_id: str) -> tuple[str | None, dict[str, Any] | None]:
        from .memory import ProjectMemoryStore

        ro = ProjectMemoryStore.open_readonly(db_path)
        if ro is None:
            return None, None
        with ro._connect() as conn:
            row = conn.execute(
                "SELECT pm.*, COALESCE(mm.rev, 1) AS _rev, COALESCE(mm.state, '') AS _state, "
                "COALESCE(mm.origin, 'project') AS _origin, COALESCE(mm.authority, 'candidate') AS _authority "
                "FROM project_memories pm LEFT JOIN memory_meta mm "
                "ON mm.project_id = pm.project_id AND mm.memory_id = pm.memory_id "
                "WHERE pm.memory_id = ?",
                (memory_id,),
            ).fetchone()
            if row is None:
                return None, None
            item = {
                "memoryId": str(row["memory_id"]),
                "projectId": str(row["project_id"]),
                "engineKind": str(row["engine_kind"]),
                "category": str(row["category"]),
                "title": str(row["title"]),
                "content": str(row["content"]),
                "sourceRevision": str(row["source_revision"] or ""),
                "tags": json.loads(row["tags_json"] or "[]"),
                "evidenceRefs": json.loads(row["evidence_json"] or "[]"),
                "createdAt": float(row["created_at"]),
                "updatedAt": float(row["updated_at"]),
                "forgotten": bool(row["forgotten"]),
                "rev": int(row["_rev"] or 1),
                "state": str(row["_state"] or ""),
                "origin": str(row["_origin"] or "project"),
                "authority": str(row["_authority"] or "candidate"),
            }
            return str(row["project_id"]), item

    @app.get("/api/projects/{project_id}/memory/settings")
    async def api_get_project_memory_settings(project_id: str):
        proj, _root, _db_path, _cfg = _resolve_active_memory_scope(project_id)
        pid = str(proj.get("id") or "")
        settings = cfg_store.get_project_memory_settings(pid)
        return {
            "ok": True,
            "projectId": pid,
            "enabled": bool(settings["enabled"]),
            "mode": str(settings["mode"]),
        }

    @app.patch("/api/projects/{project_id}/memory/settings")
    async def api_patch_project_memory_settings(
        project_id: str,
        body: dict[str, Any] = Body(default={}),
    ):
        proj, _root, _db_path, _cfg = _resolve_active_memory_scope(project_id)
        pid = str(proj.get("id") or "")
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail={"code": "UNVERIFIED", "error": "Request body must be an object."})
        raw_enabled = body["enabled"] if "enabled" in body else None
        raw_mode = body["mode"] if "mode" in body else None
        try:
            saved = cfg_store.set_project_memory_settings(pid, enabled=raw_enabled, mode=raw_mode)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={"code": "UNVERIFIED", "error": str(exc)})
        return saved

    @app.get("/api/projects/{project_id}/memory")
    async def api_list_project_memory(
        project_id: str,
        category: str = "",
        search: str = "",
        state: str = "",
        cursor: str = "",
        limit: int = 50,
        include_forgotten: bool = False,
        includeForgotten: bool = False,
    ):
        proj, root, db_path, _cfg = _resolve_active_memory_scope(project_id)
        pid = str(proj.get("id") or "")
        mem_settings = cfg_store.get_project_memory_settings(pid)
        enabled = bool(mem_settings["enabled"])
        mode = str(mem_settings["mode"])
        lim = max(1, min(100, int(limit or 50)))
        from .memory.store import list_project_memories

        cur_rev = await asyncio.to_thread(_memory_current_rev, proj, root) if db_path.is_file() else ""
        want_forgotten = bool(include_forgotten or includeForgotten or state.strip().lower() == "forgotten")
        state_filter = "" if state.strip().lower() in ("", "all") else state.strip().lower()
        res = await asyncio.to_thread(
            list_project_memories,
            pid,
            cursor=cursor,
            state=state_filter,
            limit=lim,
            category=category,
            search=search,
            current_revision=cur_rev,
            include_forgotten=want_forgotten,
            project_root=root,
        )
        if not res.get("ok"):
            status_code = int(res.get("httpStatus") or 400)
            raise HTTPException(status_code=status_code, detail=res)
        decorated = [_decorate_memory_item(it) for it in (res.get("items") or [])]
        db_exists = bool(res.get("dbExists"))
        return {
            "ok": True,
            "projectId": pid,
            "enabled": enabled,
            "mode": mode,
            "exists": db_exists,
            "dbExists": db_exists,
            "scope": "project",
            "memoryEpoch": int(res.get("memoryEpoch") or 0),
            "currentRevision": cur_rev,
            "searchMode": str(res.get("searchMode") or ""),
            "count": len(decorated),
            "total": len(decorated),
            "items": decorated,
            "nextCursor": str(res.get("nextCursor") or ""),
            "hasMore": bool(res.get("hasMore")),
        }

    @app.patch("/api/projects/{project_id}/memory/{memory_id}")
    async def api_patch_project_memory(
        project_id: str,
        memory_id: str,
        body: dict[str, Any] = Body(default={}),
    ):
        proj, root, db_path, _cfg = _resolve_active_memory_scope(project_id)
        pid = str(proj.get("id") or "")
        if not db_path.is_file():
            raise HTTPException(status_code=404, detail={"code": "TARGET_UNAVAILABLE", "error": "Memory not found"})
        owner_pid, existing = await asyncio.to_thread(_lookup_memory_row_owner, db_path, memory_id)
        if existing is None:
            raise HTTPException(status_code=404, detail={"code": "TARGET_UNAVAILABLE", "error": "Memory not found"})
        if owner_pid != pid:
            raise HTTPException(status_code=403, detail={"code": "SCOPE_CHANGED", "error": "Memory belongs to another project"})
        cur_item = _decorate_memory_item(existing)
        if cur_item["forgotten"]:
            raise HTTPException(
                status_code=409,
                detail={"code": "STAGING_CONFLICT", "error": "Memory has already been forgotten", "current": cur_item},
            )
        expected_raw = body.get("expectedRevision")
        if expected_raw is not None:
            if str(expected_raw).strip() != cur_item["revision"]:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "STALE_REVISION",
                        "error": "Memory revision conflict; please reload before saving.",
                        "expectedRevision": str(expected_raw),
                        "currentRevision": cur_item["revision"],
                        "current": cur_item,
                    },
                )
            try:
                expected_int = int(str(expected_raw).strip())
            except ValueError:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "STALE_REVISION",
                        "error": "Invalid expectedRevision; please reload before saving.",
                        "expectedRevision": str(expected_raw),
                        "currentRevision": cur_item["revision"],
                        "current": cur_item,
                    },
                )
        else:
            expected_int = int(cur_item["rev"])
        patch_fields: dict[str, Any] = {}
        if "title" in body:
            patch_fields["title"] = str(body["title"]).strip()
            if not patch_fields["title"]:
                raise HTTPException(status_code=400, detail={"code": "UNVERIFIED", "error": "Title cannot be empty."})
        if "content" in body:
            patch_fields["content"] = str(body["content"]).strip()
            if not patch_fields["content"]:
                raise HTTPException(status_code=400, detail={"code": "UNVERIFIED", "error": "Content cannot be empty."})
        if "category" in body:
            patch_fields["category"] = str(body["category"]).strip().lower()
        if isinstance(body.get("tags"), list):
            patch_fields["tags"] = [str(t).strip() for t in body["tags"] if str(t).strip()]
        if not patch_fields:
            patch_fields["title"] = cur_item["title"]
        from .memory.store import update_project_memory

        cur_rev = await asyncio.to_thread(_memory_current_rev, proj, root)
        res = await asyncio.to_thread(
            update_project_memory,
            pid,
            memory_id,
            patch_fields,
            expected_int,
            request_id=str(body.get("requestId") or ""),
            authority_source="user_ui",
            current_revision=cur_rev,
            project_root=root,
        )
        if not res.get("ok"):
            status_code = int(res.get("httpStatus") or (409 if res.get("code") in ("STALE_REVISION", "STAGING_CONFLICT") else 400))
            raise HTTPException(status_code=status_code, detail=res)
        _owner2, updated = await asyncio.to_thread(_lookup_memory_row_owner, db_path, memory_id)
        item_out = _decorate_memory_item(updated) if updated else {**cur_item, **patch_fields, "revision": _memory_rev_token(res)}
        return {"ok": True, "projectId": pid, "memoryId": memory_id, "item": item_out, "memoryEpoch": int(res.get("memoryEpoch") or 0)}

    @app.post("/api/projects/{project_id}/memory/{memory_id}/forget")
    async def api_forget_project_memory(
        project_id: str,
        memory_id: str,
        body: dict[str, Any] = Body(default={}),
    ):
        proj, root, db_path, _cfg = _resolve_active_memory_scope(project_id)
        pid = str(proj.get("id") or "")
        if not db_path.is_file():
            raise HTTPException(status_code=404, detail={"code": "TARGET_UNAVAILABLE", "error": "Memory not found"})
        owner_pid, existing = await asyncio.to_thread(_lookup_memory_row_owner, db_path, memory_id)
        if existing is None:
            raise HTTPException(status_code=404, detail={"code": "TARGET_UNAVAILABLE", "error": "Memory not found"})
        if owner_pid != pid:
            raise HTTPException(status_code=403, detail={"code": "SCOPE_CHANGED", "error": "Memory belongs to another project"})
        cur_item = _decorate_memory_item(existing)
        expected_rev = body.get("expectedRevision") if isinstance(body, dict) else None
        if expected_rev is not None and str(expected_rev).strip() != cur_item["revision"]:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "STALE_REVISION",
                    "error": "Memory revision conflict; please reload before forgetting.",
                    "expectedRevision": str(expected_rev),
                    "currentRevision": cur_item["revision"],
                    "current": cur_item,
                },
            )
        from .memory.store import forget_project_memory

        res = await asyncio.to_thread(
            forget_project_memory,
            pid,
            memory_id,
            request_id=str((body or {}).get("requestId") or ""),
            project_root=root,
        )
        if not res.get("ok"):
            status_code = int(res.get("httpStatus") or 400)
            raise HTTPException(status_code=status_code, detail=res)
        return {
            "ok": True,
            "projectId": pid,
            "memoryId": memory_id,
            "forgotten": True,
            "logicalForget": True,
            "sourceUntouched": True,
            "memoryEpoch": int(res.get("memoryEpoch") or 0),
        }

    @app.post("/api/projects/{project_id}/memory/rebuild-index")
    async def api_rebuild_project_memory_index(project_id: str):
        proj, root, _db_path, _cfg = _resolve_active_memory_scope(project_id)
        pid = str(proj.get("id") or "")
        from .memory.index import ProjectIndex

        idx_path = root / ".gamecraft" / "index.sqlite3"
        res = await asyncio.to_thread(lambda: ProjectIndex(idx_path).rebuild(pid, root))
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res)
        return {"ok": True, "projectId": pid, **res}

    @app.get("/api/skills/catalog")
    async def api_skills_catalog(cluster: str = "", query: str = "", limit: int = 51):
        from .agent.knowledge import list_skills_catalog

        return list_skills_catalog(cluster=cluster, query=query, limit=limit)

    @app.get("/api/capabilities")
    async def api_capabilities(
        query: str = "",
        domain: str = "",
        project_id: str | None = None,
        workflow_domain: str = "",
        micro_fast: bool = False,
        read_only: bool = False,
        allow_studio: bool = True,
        task_stage: str = "",
        strength_allow_batch: bool | None = None,
    ):
        from .agent.tools import build_capability_manifest

        proj = _require_project(project_id) if project_id else cfg_store.get_project(None)
        eng_kind = str((proj or {}).get("kind") or "roblox")
        studio_connected = False
        studio_count = 0
        try:
            studios = await bridge.list_studios(poll_attempts=1, poll_delay=0.05)
            studio_count = len(studios or [])
            studio_connected = studio_count > 0
        except Exception:
            studio_connected = False
        strength_profile = (
            {"allowBatchMutations": bool(strength_allow_batch)}
            if strength_allow_batch is not None
            else None
        )
        manifest = build_capability_manifest(
            engine=eng_kind,
            studio_connected=studio_connected,
            studio_count=studio_count,
            query=query,
            domain=domain,
            read_only=bool(read_only),
            allow_studio=bool(allow_studio),
            workflow_domain=workflow_domain,
            micro_fast=bool(micro_fast),
            strength_profile=strength_profile,
            task_stage=task_stage,
        )
        if isinstance(manifest, dict):
            manifest = {**manifest, "source": "legacy", "legacy": True}
        return manifest

    @app.get("/api/agent/runtime/capabilities")
    async def api_runtime_capabilities(
        mode: str = "agent",
        preview_only: bool = False,
        worker: bool = False,
        allow_studio: bool = True,
        project_id: str | None = None,
    ):
        from .agent.runtime.g0_contracts import current_scope_epoch, normalize_engine_kind, resolve_engine_feature_flags
        from .agent.runtime.scene import resolve_studio_binding
        from .agent.runtime.tools import runtime_capabilities_snapshot

        cfg = cfg_store.load()
        proj = _require_project(project_id) if project_id else cfg_store.get_project(None)
        engine_kind = normalize_engine_kind(
            (proj or {}).get("engineKind")
            or (proj or {}).get("engine_kind")
            or (proj or {}).get("kind")
            or "roblox"
        )
        flags = resolve_engine_feature_flags(engine_kind, cfg, project_id=str((proj or {}).get("id") or ""))
        web_enabled = flags["webEnabled"]
        mini_enabled = flags["miniEnabled"]
        mini_export_enabled = flags["miniExportEnabled"]
        memory_enabled = flags["memoryEnabled"]
        memory_mode = flags["memoryMode"]
        binding = {
            "studioBound": False,
            "studioId": "",
            "studioCount": 0,
            "liveCount": 0,
            "reason": "studio_unavailable",
        }
        studio_mode = "Edit"
        studio_edit_bound = True
        playtest_cross_turn = False
        if allow_studio and engine_kind == "roblox":
            try:
                binding = await resolve_studio_binding(bridge, poll_attempts=1, poll_delay=0.05)
            except Exception:
                pass
            if binding.get("reason") == "studio_not_in_edit_mode" and isinstance(binding.get("liveStudio"), dict):
                live_info = binding["liveStudio"]
                live_id = str(live_info.get("id") or "").strip()
                if live_id:
                    from .agent.runtime.playtest import _is_playing_state

                    cur_state: Any = None
                    try:
                        cur_state = await bridge.get_studio_state(studio_id=live_id)
                    except Exception:
                        cur_state = None
                    from .engines.spatial_studio import _studio_state_flags, normalize_studio_state

                    cs_flags = _studio_state_flags(normalize_studio_state(cur_state)) if cur_state is not None else {"empty": True}
                    effective_state = live_info if (cs_flags.get("empty") or cs_flags.get("error")) else cur_state
                    if _is_playing_state(effective_state):
                        binding = {
                            **binding,
                            "studioBound": True,
                            "studioId": live_id,
                            "reason": "playtest_cross_turn",
                        }
                        studio_mode = "Play"
                        studio_edit_bound = False
                        playtest_cross_turn = True
        else:
            binding["reason"] = "engine_mismatch" if engine_kind != "roblox" else "studio_disabled"
        ctx = {
            "mode": str(mode or "agent"),
            "previewOnly": bool(preview_only),
            "worker": bool(worker),
            "allowStudio": bool(allow_studio) if engine_kind == "roblox" else False,
            "studioId": binding["studioId"] if binding["studioBound"] else "",
            "studioBound": bool(binding["studioBound"]),
            "studioMode": studio_mode,
            "studioEditBound": studio_edit_bound,
            "playtestCrossTurn": playtest_cross_turn,
            "studioCount": int(binding["studioCount"]),
            "studioReason": str(binding.get("reason") or ""),
            "projectId": str((proj or {}).get("id") or ""),
            "projectRoot": str((proj or {}).get("root") or ""),
            "engineKind": engine_kind,
            "scopeEpoch": current_scope_epoch(),
            "webEnabled": web_enabled,
            "miniEnabled": mini_enabled,
            "miniExportEnabled": mini_export_enabled,
            "memoryEnabled": memory_enabled,
            "memoryMode": memory_mode,
        }
        snap = runtime_capabilities_snapshot(ctx, include_unavailable=True)
        snap["studioBound"] = bool(binding["studioBound"])
        snap["studioCount"] = int(binding["studioCount"])
        snap["liveStudioCount"] = int(binding.get("liveCount") or 0)
        if not binding["studioBound"]:
            snap["studioReason"] = str(binding.get("reason") or "studio_unavailable")
        return snap

    # -- Studio Status --
    @app.get("/api/models/catalog")
    async def models_catalog(refresh: bool = False):
        cfg = cfg_store.load()
        eng = cfg["engine"]

        groups: list[dict[str, Any]] = []

        # 1. Antigravity CLI (live models from `agy models`)
        agy_ready = True
        try:
            find_agy_bin(eng.get("agyBin") or "")
            agy_models = await discover_agy_models(eng.get("agyBin") or "", force=refresh)
        except FileNotFoundError:
            agy_ready = False
            agy_models = []
        if not agy_models:
            agy_models = [
                {"id": "gemini-helium-high", "label": "Gemini Helium (High)"},
                {"id": "gemini-4-carbon-high", "label": "Gemini 4 Carbon (High)"},
                {"id": "claude-opus-5-5-high", "label": "Claude Opus 5.5 (High)"},
                {"id": "claude-sonnet-5-5-high", "label": "Claude Sonnet 5.5 (High)"},
            ]
        agy_enriched = enrich_catalog_models("cli_agy", agy_models)
        groups.append(
            {
                "provider": "cli_agy",
                "name": "Antigravity CLI（本机登录 · 免费复用）",
                "badge": "CLI",
                "ready": agy_ready,
                "supportsEffort": any(bool(m.get("supportsEffort")) for m in agy_enriched),
                "models": agy_enriched,
            }
        )

        # 2. Codex CLI
        codex_ready = True
        try:
            exe = find_codex_bin(eng.get("codexBin") or "")
            await asyncio.to_thread(check_codex_login, exe)
        except (FileNotFoundError, RuntimeError) as exc:
            codex_ready = False
            codex_reason = str(exc)
        codex_enriched = enrich_catalog_models("cli_codex", discover_codex_models())
        groups.append(
            {
                "provider": "cli_codex",
                "name": "Codex CLI（本机配置 · 支持原图输入与续接）",
                "badge": "CLI",
                "ready": codex_ready,
                "reason": "" if codex_ready else codex_reason,
                "supportsEffort": any(bool(m.get("supportsEffort")) for m in codex_enriched),
                "models": codex_enriched,
            }
        )

        # 2.2 Claude Code CLI (native subscription)
        claude_ready = True
        try:
            find_claude_bin(eng.get("claudeBin") or "")
        except FileNotFoundError:
            claude_ready = False
        claude_enriched = enrich_catalog_models("cli_claude", discover_claude_models())
        groups.append(
            {
                "provider": "cli_claude",
                "name": "Claude Code CLI（本机订阅 · 支持流式续接）",
                "badge": "CLI",
                "ready": claude_ready,
                "supportsEffort": any(bool(m.get("supportsEffort")) for m in claude_enriched),
                "models": claude_enriched,
            }
        )

        # 2.3 Official Gemini CLI (Google OAuth · shares unified chat timeline)
        gemini_cli_ready = True
        try:
            find_gemini_cli_bin(eng.get("geminiCliBin") or "")
        except FileNotFoundError:
            gemini_cli_ready = False
        gemini_cli_enriched = enrich_catalog_models("cli_gemini", discover_gemini_cli_models())
        groups.append(
            {
                "provider": "cli_gemini",
                "name": "Gemini CLI（Google 官方账号 OAuth · 共享统一对话）",
                "badge": "CLI",
                "ready": gemini_cli_ready,
                "supportsEffort": any(bool(m.get("supportsEffort")) for m in gemini_cli_enriched),
                "models": gemini_cli_enriched,
            }
        )

        # 2.5 Auto-synced CC Switch live API providers (reads ~/.cc-switch/cc-switch.db read-only!)
        if eng.get("autoSyncCcSwitch", True):
            cc_items = discover_cc_switch_providers(str(eng.get("ccSwitchDbPath") or ""), include_secrets=False)
            badge_map = {
                "openai_responses": "CC·RESP",
                "anthropic": "CC·CLAUDE",
                "gemini": "CC·GEMINI",
                "openai": "CC·OPENAI",
            }
            for ccp in cc_items:
                cc_enriched = enrich_catalog_models(
                    ccp["providerId"],
                    [{"id": m, "label": m} for m in (ccp.get("models") or [])],
                    protocol=str(ccp.get("protocol") or ""),
                )
                groups.append(
                    {
                        "provider": ccp["providerId"],
                        "name": f"CC Switch · {ccp['name']}",
                        "badge": badge_map.get(ccp["protocol"], "CC"),
                        "ready": True,
                        "supportsEffort": any(bool(m.get("supportsEffort")) for m in cc_enriched),
                        "models": cc_enriched,
                    }
                )

        # 3. Gemini Native API (multi-key failover)
        g_cur = eng.get("geminiModel") or "gemini-2.5-pro"
        g_models = [
            {"id": "gemini-2.5-pro", "label": "Gemini 2.5 Pro"},
            {"id": "gemini-2.5-flash", "label": "Gemini 2.5 Flash"},
            {"id": "gemini-3.1-pro-preview", "label": "Gemini 3.1 Pro Preview"},
        ]
        if g_cur and not any(m["id"] == g_cur for m in g_models):
            g_models.insert(0, {"id": g_cur, "label": g_cur})
        g_enriched = enrich_catalog_models("gemini_api", g_models, protocol="gemini")
        groups.append(
            {
                "provider": "gemini_api",
                "name": f"Gemini API 直连（{len(eng.get('geminiApiKeys') or [])} Key 容灾）",
                "badge": "API",
                "ready": bool(eng.get("geminiApiKeys")),
                "supportsEffort": any(bool(m.get("supportsEffort")) for m in g_enriched),
                "models": g_enriched,
            }
        )

        # 4. Default OpenAI-Compatible slot
        oa_cur = eng.get("openaiModel") or "gpt-4.1"
        oa_models = [{"id": oa_cur, "label": oa_cur}]
        for fallback in ("gpt-4.1", "gpt-4o", "o3-mini"):
            if not any(m["id"] == fallback for m in oa_models):
                oa_models.append({"id": fallback, "label": fallback})
        oa_enriched = enrich_catalog_models("openai_compat", oa_models, protocol="openai")
        groups.append(
            {
                "provider": "openai_compat",
                "name": "OpenAI 兼容接口（默认通道）",
                "badge": "API",
                "ready": bool(eng.get("openaiApiKey") or ("127.0.0.1" in (eng.get("openaiBaseUrl") or ""))),
                "supportsEffort": any(bool(m.get("supportsEffort")) for m in oa_enriched),
                "models": oa_enriched,
            }
        )

        # 5. User Custom Providers (DeepSeek / OpenRouter / Claude API / Qwen / Ollama / Local Bridge)
        for cp in eng.get("customProviders") or []:
            if not cp.get("enabled", True):
                continue
            cid = str(cp.get("id") or "").strip()
            if not cid:
                continue
            raw_ms = [str(m).strip() for m in (cp.get("models") or []) if str(m).strip()]
            if not raw_ms:
                raw_ms = ["default"]
            raw_proto = str(cp.get("protocol") or "openai")
            proto = raw_proto.upper()
            cp_enriched = enrich_catalog_models(
                f"custom:{cid}",
                [{"id": m, "label": m} for m in raw_ms],
                protocol=raw_proto,
            )
            groups.append(
                {
                    "provider": f"custom:{cid}",
                    "name": str(cp.get("name") or cid),
                    "badge": proto,
                    "ready": bool(cp.get("apiKey") or ("127.0.0.1" in str(cp.get("baseUrl") or "")) or ("localhost" in str(cp.get("baseUrl") or ""))),
                    "supportsEffort": any(bool(m.get("supportsEffort")) for m in cp_enriched),
                    "models": cp_enriched,
                }
            )

        return {"groups": groups}

    async def _probe_provider(request: Request, protocol: str, base_url: str, api_key: str):
        # Vendor defaults are supplied by the provider. Explicit endpoints may
        # target a local model server, never this API, the gateway or a LAN host.
        if base_url:
            try:
                endpoint = urlsplit(base_url)
                host = endpoint.hostname
                port = endpoint.port
                if (endpoint.scheme not in ("http", "https") or not host or endpoint.username is not None
                        or endpoint.query or endpoint.fragment or "\\" in base_url or "%" in host
                        or any(ord(c) <= 32 for c in base_url)):
                    raise ValueError
                try:
                    addresses = [ipaddress.ip_address(host)]
                except ValueError:
                    infos = await asyncio.wait_for(
                        asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM), 4
                    )
                    addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
                if not addresses:
                    raise ValueError
            except (ValueError, OSError) as exc:
                raise HTTPException(status_code=400, detail="Invalid provider endpoint") from exc
            gateway_port = (cfg_store.load().get("mcpGateway") or {}).get("port")
            protected = {47890, 47891, request.url.port, (request.scope.get("server") or (None, None))[1]}
            for address in addresses:
                address = getattr(address, "ipv4_mapped", None) or address
                if address.is_loopback:
                    if (host in ("localhost", "127.0.0.1", "::1") and port
                            and port not in protected and str(port) != str(gateway_port)):
                        continue
                elif address.is_global and not address.is_multicast:
                    continue
                raise HTTPException(status_code=403, detail="Forbidden provider endpoint")
        result = await probe_remote_provider(protocol=protocol, base_url=base_url, api_key=api_key)
        if result.get("error") and api_key.strip():
            result["error"] = str(result["error"]).replace(api_key.strip(), "[redacted]")
        return result

    @app.post("/api/providers/probe")
    async def providers_probe(req: ProviderProbeReq, request: Request):
        return await _probe_provider(request, req.protocol, req.base_url, req.api_key)

    @app.get("/api/cc-switch/status")
    async def cc_switch_status():
        cfg = cfg_store.load()
        eng = cfg.get("engine") or {}
        db_override = str(eng.get("ccSwitchDbPath") or "")
        db_path = find_cc_switch_db(db_override)
        items = discover_cc_switch_providers(db_override, include_secrets=False) if db_path else []
        return {
            "ok": True,
            "found": bool(db_path),
            "dbPath": str(db_path) if db_path else "",
            "autoSync": bool(eng.get("autoSyncCcSwitch", True)),
            "count": len(items),
            "providers": items,
        }

    @app.post("/api/cc-switch/probe")
    async def cc_switch_probe(req: CcSwitchProbeReq, request: Request):
        cfg = cfg_store.load()
        eng = cfg.get("engine") or {}
        ccp = resolve_cc_switch_provider(req.cc_id, str(eng.get("ccSwitchDbPath") or ""))
        if not ccp:
            return {"ok": False, "latencyMs": 0, "error": "未找到该 CC Switch 通道", "models": []}
        return await _probe_provider(request, ccp["protocol"], ccp["baseUrl"], ccp["apiKey"])

    @app.post("/api/cc-switch/import")
    async def cc_switch_import():
        """Copy all CC Switch API providers into customProviders (preserving user custom entries)."""
        cfg = cfg_store.load()
        eng = cfg.get("engine") or {}
        cc_items = discover_cc_switch_providers(str(eng.get("ccSwitchDbPath") or ""), include_secrets=True)
        if not cc_items:
            raise HTTPException(status_code=404, detail="未检测到本机 CC Switch 数据库或其中暂无已配置密钥的 API 通道。")

        existing = [p for p in (eng.get("customProviders") or []) if not str(p.get("id") or "").startswith("cc_")]
        imported: list[dict[str, Any]] = []
        for ccp in cc_items:
            imported.append(
                {
                    "id": ccp["id"],
                    "name": f"CC · {ccp['name']}",
                    "protocol": ccp["protocol"],
                    "baseUrl": ccp["baseUrl"],
                    "apiKey": ccp["apiKey"],
                    "models": ccp["models"],
                    "enabled": True,
                }
            )
        updated = cfg_store.update({"engine": {"customProviders": imported + existing}})
        return {"ok": True, "imported": len(imported), "config": cfg_store.mask_for_ui(updated)}

    @app.get("/api/workflow/domains")
    async def get_workflow_domains(include_legacy: bool = False):
        from .agent.domain_workflows import list_workflow_domains

        return {"ok": True, "domains": list_workflow_domains(include_legacy=bool(include_legacy))}

    @app.get("/api/knowledge")
    async def get_knowledge():
        return {"ok": True, **read_knowledge_bundle()}

    @app.put("/api/knowledge")
    async def update_knowledge(req: KnowledgeUpdateReq):
        updated = save_knowledge_bundle(
            modeling_experience=req.modelingExperience,
            scene_prop_experience=req.scenePropExperience,
            map_experience=req.mapExperience,
            gameplay_experience=req.gameplayExperience,
            ui_ux_experience=req.uiUxExperience,
            animation_vfx_experience=req.animationVfxExperience,
            debug_opt_experience=req.debugOptExperience,
            design_orchestration_experience=req.designOrchestrationExperience,
            audio_camera_feel_experience=req.audioCameraFeelExperience,
            verification_rules=req.verificationRules,
            user_memory=req.userMemory,
        )
        return {"ok": True, **updated}

    rules_store = RulesStore()

    @app.get("/api/rules")
    async def list_rules():
        return {"ok": True, "rules": rules_store.list_rules()}

    @app.post("/api/rules")
    async def create_rule(req: RuleCreateReq):
        if not req.title.strip() or not req.content.strip():
            raise HTTPException(status_code=400, detail="规则标题与内容不能为空")
        rule = rules_store.create_rule(
            title=req.title,
            content=req.content,
            scope=req.scope,
            enabled=req.enabled,
            priority=req.priority,
        )
        return {"ok": True, "rule": rule, "rules": rules_store.list_rules()}

    @app.patch("/api/rules/{rule_id}")
    async def update_rule(rule_id: str, req: RuleUpdateReq):
        patch = {k: v for k, v in req.model_dump().items() if v is not None}
        updated = rules_store.update_rule(rule_id, patch)
        if not updated:
            raise HTTPException(status_code=404, detail="Rule not found")
        return {"ok": True, "rule": updated, "rules": rules_store.list_rules()}

    @app.delete("/api/rules/{rule_id}")
    async def delete_rule(rule_id: str):
        if not rules_store.delete_rule(rule_id):
            raise HTTPException(status_code=404, detail="Rule not found")
        return {"ok": True, "deletedId": rule_id, "rules": rules_store.list_rules()}

    # -- Orca-Inspired Parallel Worker Fleet, Needs-You Hooks, Usage, Diff, Desktop UIA --
    @app.get("/api/workers")
    async def list_workers(project_id: str | None = None):
        workers = worker_manager.list_workers(project_id)
        needs_you = sum(1 for w in workers if w.get("status") == "needs_you")
        working = sum(1 for w in workers if w.get("status") in ("working", "queued"))
        return {
            "ok": True,
            "workers": workers,
            "needsYouCount": needs_you,
            "workingCount": working,
            "hooks": worker_manager.get_hook_states(),
        }

    @app.post("/api/workers")
    async def spawn_worker(req: WorkerSpawnReq):
        if not req.prompt.strip():
            raise HTTPException(status_code=400, detail="请填写要派发给并行 Worker 的任务说明。")
        try:
            wk = worker_manager.spawn(
                project_id=req.project_id,
                role=req.role,
                prompt=req.prompt,
                title=req.title,
                provider=req.provider,
                model=req.model,
                effort=req.effort,
                isolated=req.isolated,
                readonly=req.readonly,
                allow_studio=req.allow_studio,
            )
            return {"ok": True, "worker": wk}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/workers/{worker_id}")
    async def get_worker(worker_id: str):
        wk = worker_manager.get_worker(worker_id)
        if not wk:
            raise HTTPException(status_code=404, detail="Worker not found")
        return {"ok": True, "worker": wk}

    @app.post("/api/workers/{worker_id}/reply")
    async def reply_worker(worker_id: str, req: WorkerReplyReq):
        try:
            wk = worker_manager.reply(worker_id, req.answer)
            return {"ok": True, "worker": wk}
        except KeyError:
            raise HTTPException(status_code=404, detail="Worker not found")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/workers/{worker_id}/cancel")
    async def cancel_worker(worker_id: str):
        try:
            wk = worker_manager.cancel(worker_id)
            return {"ok": True, "worker": wk}
        except KeyError:
            raise HTTPException(status_code=404, detail="Worker not found")

    @app.post("/api/workers/cancel-all")
    async def cancel_all_workers():
        worker_manager.cancel_all()
        return {"ok": True}

    @app.get("/api/workers/{worker_id}/sandbox-diff")
    async def worker_sandbox_diff(worker_id: str):
        try:
            return await asyncio.to_thread(worker_manager.get_sandbox_diff, worker_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Worker not found")

    @app.post("/api/workers/{worker_id}/merge")
    async def worker_sandbox_merge(worker_id: str):
        try:
            return await asyncio.to_thread(worker_manager.merge_sandbox, worker_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Worker not found")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/workers/{worker_id}/discard")
    async def worker_sandbox_discard(worker_id: str):
        try:
            return await asyncio.to_thread(worker_manager.discard_sandbox, worker_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Worker not found")

    @app.delete("/api/workers/{worker_id}")
    async def delete_worker(worker_id: str):
        worker_manager.delete(worker_id)
        return {"ok": True}

    @app.post("/api/hooks/agent-status")
    async def post_agent_hook_status(req: AgentHookStatusReq):
        entry = worker_manager.record_hook_status(
            session_id=req.session_id,
            worker_id=req.worker_id,
            state=req.state,
            message=req.message,
        )
        return {"ok": True, "hook": entry}

    @app.get("/api/hooks/agent-status")
    async def get_agent_hook_status():
        return {"ok": True, "hooks": worker_manager.get_hook_states()}

    @app.get("/api/usage")
    async def get_usage_telemetry(force: bool = False):
        cfg = cfg_store.load()
        return await collect_usage_snapshot(cfg["engine"], force=force)

    @app.get("/api/cockpit/accounts")
    async def api_cockpit_accounts():
        from .engines.cockpit_tools import cockpit_get_accounts

        return await cockpit_get_accounts()

    @app.post("/api/cockpit/switch")
    async def api_cockpit_switch(payload: dict[str, Any]):
        from .engines.cockpit_tools import cockpit_switch_account

        account_id = str(payload.get("accountId") or payload.get("account_id") or "").strip()
        runtime_target = str(payload.get("runtimeTarget") or payload.get("runtime_target") or "antigravity").strip()
        launch_on_switch = bool(payload.get("launchOnSwitch", False))
        try:
            res = await cockpit_switch_account(
                account_id,
                runtime_target=runtime_target,
                launch_on_switch=launch_on_switch,
            )
            # Refresh cached Antigravity model list & usage telemetry in the background
            cfg = cfg_store.load()
            asyncio.create_task(discover_agy_models(cfg["engine"].get("agyBin") or "", force=True))
            asyncio.create_task(collect_usage_snapshot(cfg["engine"], force=True))
            return res
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/cockpit/launch")
    async def api_cockpit_launch():
        from .engines.cockpit_tools import cockpit_launch_app

        res = await asyncio.to_thread(cockpit_launch_app)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("error") or "启动 Cockpit Tools 失败")
        return res

    @app.get("/api/diff")
    async def get_workspace_diff(project_id: str | None = None):
        proj = _require_project(project_id)
        return await asyncio.to_thread(inspect_workspace_git_diff, Path(proj["root"]))

    @app.get("/api/desktop-ui/apps")
    async def desktop_ui_list_apps():
        return await desktop_uia.list_apps()

    @app.post("/api/desktop-ui/tree")
    async def desktop_ui_get_tree(req: DesktopTreeReq):
        return await desktop_uia.get_tree(req.app, max_nodes=req.max_nodes)

    @app.post("/api/desktop-ui/click")
    async def desktop_ui_click(req: DesktopClickReq):
        return await desktop_uia.click(req.app, req.index)

    @app.post("/api/desktop-ui/type")
    async def desktop_ui_type(req: DesktopTypeReq):
        return await desktop_uia.type_text(req.app, req.index, req.text)

    @app.post("/api/desktop-ui/screenshot")
    async def desktop_ui_screenshot(req: DesktopShotReq):
        proj = _require_project(req.project_id)
        out_p = _safe_project_path(Path(proj["root"]), req.out_path) if req.out_path.strip() else None
        res = await desktop_uia.screenshot(req.app, out_path=out_p, project_id=proj["id"])
        if res.get("ok") and res.get("path") and Path(res["path"]).is_file():
            snap_id = f"uia_{uuid.uuid4().hex[:10]}"
            saved = store_db.create_snapshot(
                snapshot_id=snap_id,
                project_id=proj["id"],
                source="desktop_uia",
                title=f"桌面窗口 · {res.get('processName') or req.app}",
                image_path=res["path"],
                meta={"desktopApp": res},
                regions=[],
            )
            res["snapshot"] = _decorate_snapshot(saved)
        return res

    @app.get("/api/studio/status")
    async def studio_status():
        from .engines.studio_bridge import is_studio_reachable

        try:
            studios = await bridge.list_studios(poll_attempts=2, poll_delay=0.25)
            reachable = [s for s in studios if is_studio_reachable(s)]
            if len(reachable) == 1:
                viewport_stream.notify_studio_switched(str(reachable[0].get("id") or ""))
            elif len(reachable) == 0 and viewport_stream.status().get("studioId"):
                viewport_stream.handle_studio_disconnect("studio_disconnected")
            return {"ok": True, "connected": bool(reachable), "studios": studios}
        except Exception as exc:
            viewport_stream.handle_studio_disconnect(str(exc) or "studio_error")
            return {"ok": False, "connected": False, "studios": [], "error": str(exc)}

    # -- Sessions & Chat --
    @app.get("/api/sessions")
    async def list_sessions(project_id: str | None = None):
        return {"sessions": store_db.list_sessions(project_id)}

    @app.post("/api/sessions")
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

    @app.patch("/api/sessions/{session_id}")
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

    @app.delete("/api/sessions/{session_id}")
    async def delete_session(session_id: str):
        await planner_pool.invalidate(session_id=session_id)
        store_db.delete_session(session_id)
        return {"ok": True}

    @app.get("/api/sessions/{session_id}/messages")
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

    def _collect_intent_context(
        project_id: str | None = None,
        *,
        extra_must_preserve: list[str] | None = None,
        extra_locked: list[str] | None = None,
        wb_override: dict[str, Any] | None = None,
    ) -> tuple[str, dict[str, Any], list[str], list[str], str]:
        pid = str(project_id or "").strip()
        if not pid:
            try:
                pid = str((cfg_store.get_project(None) or {}).get("id") or "default")
            except Exception:
                pid = "default"
        wb_ctx: dict[str, Any] = dict(wb_override) if isinstance(wb_override, dict) else {}
        if not wb_ctx:
            cp = getattr(voice_adapter, "control_plane", None)
            if cp is not None and isinstance(getattr(cp, "ui_state", None), dict):
                by_proj = cp.ui_state.get("creatorWorkbenchByProject")
                if isinstance(by_proj, dict) and pid and pid in by_proj and isinstance(by_proj[pid], dict):
                    wb_ctx = dict(by_proj[pid])
                else:
                    raw_wb = cp.ui_state.get("creatorWorkbench")
                    if isinstance(raw_wb, dict):
                        raw_proj = str(raw_wb.get("project") or raw_wb.get("projectId") or "").strip()
                        if not raw_proj or not pid or raw_proj == pid:
                            wb_ctx = dict(raw_wb)
        must_preserve: list[str] = [str(x).strip() for x in (extra_must_preserve or []) if str(x).strip()]
        card_version = ""
        m4 = getattr(voice_adapter, "m4_builder", None)
        if m4 is not None and getattr(m4, "cards", None) is not None:
            try:
                card = m4.cards.get_card(pid) or m4.cards.get_card("default") or {}
                if isinstance(card, dict):
                    card_version = str(card.get("updatedAt") or card.get("version") or card.get("revision") or "")
                    for item in (card.get("mustPreserve") or []):
                        s = str(item).strip()
                        if s and s not in must_preserve:
                            must_preserve.append(s)
            except Exception:
                pass
        locked_objects: list[str] = [str(x).strip() for x in (extra_locked or []) if str(x).strip()]
        map_version = ""
        me = getattr(voice_adapter, "map_editor", None)
        if me is not None and hasattr(me, "snapshot_state"):
            try:
                snap = me.snapshot_state() or {}
                map_version = str(
                    snap.get("revision")
                    or snap.get("stateVersion")
                    or f"obj:{len(snap.get('placedObjects') or snap.get('objects') or [])}"
                )
                raw_locked = snap.get("lockedObjects") or {}
                if isinstance(raw_locked, dict):
                    for key, val in raw_locked.items():
                        name = str(val.get("name") or val.get("objectId") or key or "").strip() if isinstance(val, dict) else str(val or key or "").strip()
                        if name and name not in locked_objects:
                            locked_objects.append(name)
                elif isinstance(raw_locked, list):
                    for item in raw_locked:
                        name = str(item.get("name") or item.get("objectId") or "").strip() if isinstance(item, dict) else str(item or "").strip()
                        if name and name not in locked_objects:
                            locked_objects.append(name)
            except Exception:
                pass
        wb_version = str(
            wb_ctx.get("draftVersionId")
            or wb_ctx.get("versionId")
            or wb_ctx.get("revision")
            or ""
        )
        wb_editor = str(wb_ctx.get("activeEditor") or wb_ctx.get("active_editor") or "").strip()
        raw_sel = wb_ctx.get("selectedPart")
        if raw_sel is None:
            raw_sel = wb_ctx.get("selectedObjectId") or wb_ctx.get("selected_part")
        if isinstance(raw_sel, dict):
            wb_sel = str(raw_sel.get("id") or raw_sel.get("name") or raw_sel.get("partName") or "").strip()
        else:
            wb_sel = str(raw_sel or "").strip()
        target_version = f"wb={wb_version}|ed={wb_editor}|sel={wb_sel}|m4={card_version}|map={map_version}"
        return pid, wb_ctx, must_preserve, locked_objects, target_version

    def _resolve_live_intent(
        text: str,
        *,
        project_id: str | None = None,
        pick_ids: list[str] | None = None,
        focused_part_paths: list[str] | None = None,
        explicit_constraints: list[str] | None = None,
        extra_must_preserve: list[str] | None = None,
        extra_locked: list[str] | None = None,
        wb_override: dict[str, Any] | None = None,
        is_local_ui_action: bool = False,
    ) -> dict[str, Any]:
        _pid, wb_ctx, must_preserve, locked_objects, _target_ver = _collect_intent_context(
            project_id,
            extra_must_preserve=extra_must_preserve,
            extra_locked=extra_locked,
            wb_override=wb_override,
        )
        return resolve_intent(
            text,
            workbench_ctx=wb_ctx,
            has_pick=bool(pick_ids),
            focused_part_paths=focused_part_paths,
            must_preserve=must_preserve,
            locked_objects=locked_objects,
            explicit_constraints=explicit_constraints,
            is_local_ui_action=is_local_ui_action,
        )

    def _build_turn_receipt(
        turn_result: dict[str, Any] | None,
        *,
        project_id: str,
        session_id: str,
        operation_id: str | None = None,
        turn_id: str | None = None,
    ) -> dict[str, Any]:
        res = turn_result if isinstance(turn_result, dict) else {}
        receipt = res.get("operationReceipt")
        if isinstance(receipt, dict) and receipt.get("projectId")==project_id and receipt.get("sessionId")==session_id:
            return receipt
        return build_operation_receipt(project_id=project_id,session_id=session_id,
            operation_id=operation_id,turn_id=turn_id,status="failed",mutated=False,reason="缺少可验证的执行回执")

    def _prepare_resumed_plan_execution(
        pending_operation_id: str,
        *,
        decision: str,
        project_id: str,
        session_id: str,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str, str | None, str]:
        """Validate & consume a pending confirmation plan.

        Returns `(plan, resumed_intent_resolution, exec_message, error_code, error_message)`.
        """
        eff_pid, _wb_ctx, must_preserve, locked_objects, target_version = _collect_intent_context(project_id)
        plan, err_code, err_msg = pending_intent_ops.consume(
            pending_operation_id,
            decision=decision,
            project_id=eff_pid,
            session_id=session_id,
            current_must_preserve=must_preserve,
            current_locked_objects=locked_objects,
            current_target_version=target_version,
        )
        if err_code or not plan:
            return None, None, "", err_code or "confirmation_failed", err_msg
        if decision == "cancel":
            cancel_receipt = build_operation_receipt(
                project_id=plan["projectId"],
                session_id=plan["sessionId"],
                operation_id=plan["operationId"],
                turn_id=plan["turnId"],
                status="cancelled",
                mutated=False,
                reason="user_cancelled",
            )
            resumed_intent = {
                **dict(plan.get("intentResolution") or {}),
                "pendingOperationId": None,
                "confirmedByUser": False,
                "confirmationDecision": "cancel",
                "operationReceipt": cancel_receipt,
            }
            return plan, resumed_intent, "", None, ""
        conflict_targets = list(plan.get("conflictTargets") or [])
        if decision == "preserve":
            target_label = "、".join(conflict_targets) if conflict_targets else "受保护对象"
            exec_message = f"{plan['originalMessage']}\n（用户选择保留「{target_label}」不动，严格不要修改或删除它们，仅调整其他部分）"
            resumed_intent = {
                **dict(plan.get("intentResolution") or {}),
                "strategy": "execute_with_checkpoint",
                "riskLevel": "low",
                "constraintConflicts": [],
                "pendingOperationId": None,
                "confirmedByUser": True,
                "confirmationDecision": "preserve",
                "confirmedPendingOperationId": plan["pendingOperationId"],
                "overriddenTargets": [],
                "spokenPlan": f"已按你的选择严格保留「{target_label}」，继续执行其余部分。",
                "systemHint": f"[本轮保护约束] 用户明确选择保留「{target_label}」不动，严禁修改或删除这些对象，仅调整其他部分。",
            }
        else:
            exec_message = plan["originalMessage"]
            target_label = "、".join(conflict_targets)
            hint_extra = (
                f"[用户已二次确认解除保护] 用户已明确确认允许对「{target_label}」执行本次原请求。"
                if conflict_targets
                else "[用户已二次确认高风险操作] 用户已明确确认执行本次原请求，执行前先保存快照以便撤销。"
            )
            resumed_intent = {
                **dict(plan.get("intentResolution") or {}),
                "pendingOperationId": None,
                "confirmedByUser": True,
                "confirmationDecision": "confirm",
                "confirmedPendingOperationId": plan["pendingOperationId"],
                "overriddenTargets": conflict_targets,
                "spokenPlan": (
                    f"已确认解除保护，按原请求继续执行（涉及：{target_label}）。"
                    if conflict_targets
                    else "已确认高风险操作，按原请求继续执行并先备好存档点。"
                ),
                "systemHint": hint_extra,
            }
        return plan, resumed_intent, exec_message, None, ""

    def _merge_unique_str_list(*groups: Any) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for grp in groups:
            if not isinstance(grp, (list, tuple, set)):
                continue
            for item in grp:
                s = str(item or "").strip()
                if s and s not in seen:
                    seen.add(s)
                    out.append(s)
        return out

    def _resolve_runtime_approval(
        approval_id: str,
        *,
        session_id: str,
        project_id: str,
        decision: str,
    ) -> tuple[dict[str, Any] | None, str | None, str]:
        """Validate (and cancel when requested) a runtime `agent_approvals` record.

        Confirm does NOT consume the approval here; `transactions.execute`
        consumes it atomically inside the execution lock after re-verifying
        tool name, args digest, and target version.
        """
        journal = getattr(orchestrator, "journal", None)
        if journal is None or not hasattr(journal, "get_approval"):
            return None, "journal_unavailable", "审批存储不可用。"
        aid = str(approval_id or "").strip()
        row = journal.get_approval(aid)
        if not row:
            return None, "not_found", "审批记录不存在。"
        if session_id and row.get("session") != session_id:
            return None, "scope_mismatch", "审批记录与当前会话不匹配。"
        if project_id and row.get("project") != project_id:
            return None, "scope_mismatch", "审批记录与当前工程不匹配。"
        if row.get("state") not in ("pending", "approved"):
            return None, "invalid_state", "审批记录已失效或已使用。"
        if float(row.get("expiresAt") or 0) <= time.time():
            return None, "expired", "审批记录已过期，请重新确认。"
        dec = str(decision or "confirm").strip().lower()
        if dec == "cancel":
            with journal.connect() as c:
                cur = c.execute(
                    "UPDATE agent_approvals SET state='cancelled' "
                    "WHERE id=? AND state IN ('pending','approved')",
                    (aid,),
                )
            if cur.rowcount != 1:
                return None, "invalid_state", "审批记录已失效或已使用。"
            return {**row, "state": "cancelled"}, None, ""
        if dec == "confirm":
            return row, None, ""
        return None, "invalid_decision", f"不支持的审批决策：{dec}"

    async def _submit_agent_turn(
        *,
        session_id: str,
        message: str,
        project_id: str | None = None,
        request_id: str | None = None,
        model_context: dict[str, Any] | None = None,
        model_frames: bool = False,
        pick_ids: list[str] | None = None,
        focused_part_paths: list[str] | None = None,
        mentioned_files: list[str] | None = None,
        mode: str = "agent",
        speed: str | None = None,
        workflow_domain: str | None = None,
        feature_build: dict[str, Any] | None = None,
        provider_override: str | None = None,
        model_override: str | None = None,
        effort_override: str | None = None,
        pending_operation_id: str | None = None,
        confirmation_decision: str | None = None,
        preview_only: bool = False,
        locked_objects: list[str] | None = None,
        locked_part_paths: list[str] | None = None,
        editable_fields: list[str] | None = None,
        require_approval_tools: list[str] | None = None,
        approval_id: str | None = None,
        hide_user_message: bool = False,
        emit: Any = None,
        on_context: Any = None,
    ) -> dict[str, Any]:
        """Unified HTTP/WS agent turn submission pipeline.

        Ordinary chat turns are forwarded verbatim to `orchestrator.run_turn` with
        zero pre-model `resolve_intent()` blocking or semantic gating. Explicit
        `approval_id` / `appr_*` records validate against `agent_approvals` and
        are consumed atomically inside `transactions.execute`. Legacy
        `pending_operation_id` responses remain supported for old clients.
        """
        sess = store_db.get_session(session_id)
        eff_project_id = str(project_id or (sess.get("project_id") if isinstance(sess, dict) else "") or "").strip()
        pending_op_id = str(pending_operation_id or "").strip()
        eff_approval_id = str(approval_id or "").strip()
        is_runtime_approval = pending_op_id.startswith("appr_") or (
            bool(eff_approval_id) and confirmation_decision is not None
        )

        if is_runtime_approval:
            target_appr_id = eff_approval_id or pending_op_id
            decision = str(confirmation_decision or "confirm").strip().lower()
            appr_row, err_code, err_msg = _resolve_runtime_approval(
                target_appr_id,
                session_id=session_id,
                project_id=eff_project_id,
                decision=decision,
            )
            if err_code or not appr_row:
                fail_receipt = build_operation_receipt(
                    project_id=eff_project_id,
                    session_id=session_id,
                    status="failed",
                    mutated=False,
                    pending_operation_id=target_appr_id,
                    reason=err_code or "approval_failed",
                )
                return {
                    "_http_status": 409,
                    "ok": False,
                    "error": err_code or "approval_failed",
                    "message": err_msg,
                    "detail": err_msg,
                    "reply": "",
                    "operationReceipt": fail_receipt,
                }
            appr_pid = str(appr_row.get("project") or eff_project_id)
            if decision == "cancel":
                cancel_receipt = build_operation_receipt(
                    project_id=appr_pid,
                    session_id=session_id,
                    status="cancelled",
                    mutated=False,
                    pending_operation_id=target_appr_id,
                    reason="user_cancelled",
                )
                cancel_receipt["hostSummary"] = "已取消该待审批操作。"
                cancel_intent = {
                    "strategy": "agent_direct",
                    "riskLevel": "none",
                    "constraintConflicts": [],
                    "pendingOperationId": None,
                    "pendingApproval": appr_row,
                    "confirmedByUser": False,
                    "confirmationDecision": "cancel",
                    "operationReceipt": cancel_receipt,
                }
                if on_context is not None:
                    on_context(appr_pid, cancel_receipt["operationId"], cancel_receipt["turnId"], cancel_intent)
                if emit is not None:
                    await emit({"type": "intent_resolution", "resolution": cancel_intent})
                    await emit({
                        "type": "done",
                        "ok": True,
                        "cancelled": True,
                        "reply": "",
                        "approval": appr_row,
                        "pendingApproval": appr_row,
                        "intentResolution": cancel_intent,
                        "operationReceipt": cancel_receipt,
                    })
                return {
                    "ok": True,
                    "cancelled": True,
                    "reply": "",
                    "approval": appr_row,
                    "pendingApproval": appr_row,
                    "intentResolution": cancel_intent,
                    "operationReceipt": cancel_receipt,
                    "snapshot": None,
                }
            eff_approval_id = target_appr_id
            eff_project_id = appr_pid
            if not str(message or "").strip():
                message = f"继续执行已批准操作（{target_appr_id}）"
        elif pending_op_id:
            decision = str(confirmation_decision or "confirm").strip().lower()
            plan, resumed_intent, exec_message, err_code, err_msg = _prepare_resumed_plan_execution(
                pending_op_id,
                decision=decision,
                project_id=eff_project_id,
                session_id=session_id,
            )
            if err_code or not plan or resumed_intent is None:
                fail_receipt = build_operation_receipt(
                    project_id=eff_project_id,
                    session_id=session_id,
                    status="failed",
                    mutated=False,
                    reason=err_code or "confirmation_failed",
                )
                return {
                    "_http_status": 409,
                    "ok": False,
                    "error": err_code or "confirmation_failed",
                    "message": err_msg,
                    "detail": err_msg,
                    "reply": err_msg,
                    "operationReceipt": fail_receipt,
                }
            if on_context is not None:
                on_context(plan["projectId"], plan["operationId"], plan["turnId"], resumed_intent)
            if decision == "cancel":
                cancel_receipt = resumed_intent["operationReceipt"]
                if emit is not None:
                    await emit({"type": "intent_resolution", "resolution": resumed_intent})
                    await emit({
                        "type": "done",
                        "ok": True,
                        "cancelled": True,
                        "reply": "已取消该待确认操作。",
                        "intentResolution": resumed_intent,
                        "operationReceipt": cancel_receipt,
                    })
                return {
                    "ok": True,
                    "cancelled": True,
                    "reply": "已取消该待确认操作。",
                    "intentResolution": resumed_intent,
                    "operationReceipt": cancel_receipt,
                    "snapshot": None,
                }
            exec_receipt = build_operation_receipt(
                project_id=plan["projectId"],
                session_id=plan["sessionId"],
                operation_id=plan["operationId"],
                turn_id=plan["turnId"],
                status="executing",
                mutated=False,
            )
            resumed_intent["operationReceipt"] = exec_receipt
            if emit is not None:
                await emit({"type": "intent_resolution", "resolution": resumed_intent})
            _plan_pid, _wb, _mp, host_locked_plan, _tv = _collect_intent_context(plan["projectId"])
            merged_locked_plan = _merge_unique_str_list(host_locked_plan, locked_objects or [])
            kwargs: dict[str, Any] = dict(
                session_id=plan["sessionId"],
                user_text=exec_message,
                request_id=plan["operationId"],
                pick_ids=list(plan.get("pickIds") or []),
                focused_part_paths=list(plan.get("focusedPartPaths") or []),
                mentioned_files=list(plan.get("mentionedFiles") or []),
                mode=str(plan.get("mode") or mode or "agent"),
                speed=plan.get("speed") if plan.get("speed") is not None else speed,
                workflow_domain=plan.get("workflowDomain") or workflow_domain,
                feature_build=plan.get("featureBuild") if plan.get("featureBuild") is not None else feature_build,
                provider_override=plan.get("provider") or provider_override,
                model_override=plan.get("model") or model_override,
                effort_override=plan.get("effort") or effort_override,
                intent_resolution=resumed_intent,
                preview_only=bool(preview_only),
                locked_objects=merged_locked_plan,
                locked_part_paths=_merge_unique_str_list(locked_part_paths or []),
                editable_fields=_merge_unique_str_list(editable_fields or []),
                require_approval_tools=_merge_unique_str_list(require_approval_tools or []),
                approval_id=eff_approval_id or None,
            )
            if model_frames:
                kwargs["model_frames"] = True
            if emit is not None:
                kwargs["emit"] = emit
            res = await orchestrator.run_turn(**kwargs)
            if isinstance(res, dict):
                receipt = _build_turn_receipt(
                    res,
                    project_id=plan["projectId"],
                    session_id=plan["sessionId"],
                    operation_id=plan["operationId"],
                    turn_id=plan["turnId"],
                )
                resumed_intent["operationReceipt"] = receipt
                res["intentResolution"] = resumed_intent
                res["operationReceipt"] = receipt
                res["snapshot"] = _decorate_snapshot(res.get("snapshot"))
                if res.get("assistantMessage") is None and "systemMessage" in res:
                    res.setdefault("reply", "")
            return res if isinstance(res, dict) else {}

        pid, _wb_ctx, _must_preserve, host_locked_objects, _target_version = _collect_intent_context(eff_project_id)
        merged_locked_objects = _merge_unique_str_list(host_locked_objects, locked_objects or [])
        exec_receipt = build_operation_receipt(
            project_id=pid,
            session_id=session_id,
            status="executing",
            mutated=False,
        )
        neutral_intent = {
            "strategy": "agent_direct",
            "riskLevel": "none",
            "constraintConflicts": [],
            "pendingOperationId": None,
            "operationReceipt": exec_receipt,
        }
        if on_context is not None:
            on_context(pid, exec_receipt["operationId"], exec_receipt["turnId"], neutral_intent)
        if emit is not None:
            await emit({"type": "intent_resolution", "resolution": neutral_intent})
        kwargs = dict(
            session_id=session_id,
            user_text=message,
            request_id=request_id,
            project_id=project_id,
            model_context=model_context,
            pick_ids=list(pick_ids or []),
            focused_part_paths=list(focused_part_paths or []),
            mentioned_files=list(mentioned_files or []),
            mode=str(mode or "agent"),
            speed=speed,
            workflow_domain=workflow_domain,
            feature_build=feature_build,
            provider_override=provider_override,
            model_override=model_override,
            effort_override=effort_override,
            intent_resolution=neutral_intent,
            preview_only=bool(preview_only),
            locked_objects=merged_locked_objects,
            locked_part_paths=_merge_unique_str_list(locked_part_paths or []),
            editable_fields=_merge_unique_str_list(editable_fields or []),
            require_approval_tools=_merge_unique_str_list(require_approval_tools or []),
            approval_id=eff_approval_id or None,
            hide_user_message=bool(hide_user_message),
        )
        if model_frames:
            kwargs["model_frames"] = True
        if emit is not None:
            kwargs["emit"] = emit
        res = await orchestrator.run_turn(**kwargs)
        if isinstance(res, dict):
            receipt = _build_turn_receipt(
                res,
                project_id=pid,
                session_id=session_id,
                operation_id=exec_receipt["operationId"],
                turn_id=exec_receipt["turnId"],
            )
            neutral_intent["operationReceipt"] = receipt
            res["intentResolution"] = neutral_intent
            res["operationReceipt"] = receipt
            res["snapshot"] = _decorate_snapshot(res.get("snapshot"))
            if res.get("assistantMessage") is None and "systemMessage" in res:
                res.setdefault("reply", "")
        return res if isinstance(res, dict) else {}

    app.state.pending_intent_ops = pending_intent_ops

    @app.post("/api/intent/resolve")
    async def resolve_intent_endpoint(payload: dict[str, Any]):
        text = str(payload.get("message") or payload.get("text") or "").strip()
        res = _resolve_live_intent(
            text,
            project_id=payload.get("projectId"),
            pick_ids=list(payload.get("pickIds") or []),
            focused_part_paths=list(payload.get("focusedPartPaths") or []),
            explicit_constraints=list(payload.get("explicitConstraints") or []),
            extra_must_preserve=list(payload.get("mustPreserve") or []),
            extra_locked=list(payload.get("lockedObjects") or []),
            wb_override=payload.get("workbenchContext") if isinstance(payload.get("workbenchContext"), dict) else None,
            is_local_ui_action=bool(payload.get("isLocalUiAction", False)),
        )
        return {"ok": True, "resolution": res}

    @app.post("/api/intent/confirm")
    async def confirm_intent_endpoint(req: IntentConfirmReq):
        pending_id = str(req.pendingOperationId or "").strip()
        decision = str(req.decision or "confirm").strip().lower()
        existing = pending_intent_ops.get(pending_id)
        eff_session_id = str(req.sessionId or (existing.get("sessionId") if existing else "") or "").strip()
        sess = store_db.get_session(eff_session_id) if eff_session_id else None
        eff_project_id = str(
            req.projectId
            or (sess.get("project_id") if isinstance(sess, dict) else "")
            or (existing.get("projectId") if existing else "")
            or ""
        ).strip()
        plan, resumed_intent, exec_message, err_code, err_msg = _prepare_resumed_plan_execution(
            pending_id,
            decision=decision,
            project_id=eff_project_id,
            session_id=eff_session_id,
        )
        if err_code or not plan or resumed_intent is None:
            fail_receipt = build_operation_receipt(
                project_id=eff_project_id,
                session_id=eff_session_id,
                status="failed",
                mutated=False,
                reason=err_code or "confirmation_failed",
            )
            return JSONResponse(
                status_code=409,
                content={
                    "ok": False,
                    "error": err_code or "confirmation_failed",
                    "message": err_msg,
                    "detail": err_msg,
                    "operationReceipt": fail_receipt,
                },
            )
        if decision == "cancel":
            cancel_receipt = resumed_intent["operationReceipt"]
            return {
                "ok": True,
                "cancelled": True,
                "reply": "已取消该待确认操作。",
                "intentResolution": resumed_intent,
                "operationReceipt": cancel_receipt,
                "snapshot": None,
            }
        if orchestrator is None:
            fail_receipt = build_operation_receipt(
                project_id=plan["projectId"],
                session_id=plan["sessionId"],
                operation_id=plan["operationId"],
                turn_id=plan["turnId"],
                status="failed",
                mutated=False,
                reason="orchestrator_unavailable",
            )
            return JSONResponse(
                status_code=503,
                content={
                    "ok": False,
                    "error": "orchestrator_unavailable",
                    "detail": f"Agent unavailable (degraded): {getattr(app.state, 'orchestrator_error', 'uninitialized')}",
                    "operationReceipt": fail_receipt,
                },
            )
        try:
            res = await orchestrator.run_turn(
                session_id=plan["sessionId"],
                user_text=exec_message,request_id=plan["operationId"],
                pick_ids=list(plan.get("pickIds") or []),
                focused_part_paths=list(plan.get("focusedPartPaths") or []),
                mentioned_files=list(plan.get("mentionedFiles") or []),
                mode=str(plan.get("mode") or "agent"),
                speed=plan.get("speed"),
                workflow_domain=plan.get("workflowDomain"),
                feature_build=plan.get("featureBuild"),
                provider_override=plan.get("provider"),
                model_override=plan.get("model"),
                effort_override=plan.get("effort"),
                intent_resolution=resumed_intent,
            )
            receipt = _build_turn_receipt(
                res,
                project_id=plan["projectId"],
                session_id=plan["sessionId"],
                operation_id=plan["operationId"],
                turn_id=plan["turnId"],
            )
            resumed_intent["operationReceipt"] = receipt
            res["intentResolution"] = resumed_intent
            res["operationReceipt"] = receipt
            res["snapshot"] = _decorate_snapshot(res.get("snapshot"))
            return res
        except Exception as exc:
            fail_receipt = build_operation_receipt(
                project_id=plan["projectId"],
                session_id=plan["sessionId"],
                operation_id=plan["operationId"],
                turn_id=plan["turnId"],
                status="failed",
                mutated=False,
                reason=str(exc),
            )
            return JSONResponse(
                status_code=400,
                content={
                    "ok": False,
                    "error": "execution_failed",
                    "detail": str(exc),
                    "message": str(exc),
                    "operationReceipt": fail_receipt,
                },
            )

    @app.post("/api/chat/turn")
    async def chat_turn(req: ChatTurnReq):
        if orchestrator is None:
            raise HTTPException(status_code=503, detail=f"Agent unavailable (degraded): {getattr(app.state, 'orchestrator_error', 'uninitialized')}")
        try:
            res = await _submit_agent_turn(
                session_id=req.session_id,
                message=req.message,
                project_id=req.project_id,
                request_id=req.request_id,
                model_context=req.model_context,
                pick_ids=req.pick_ids,
                focused_part_paths=req.focused_part_paths,
                mentioned_files=req.mentioned_files,
                mode=req.mode,
                speed=req.speed,
                workflow_domain=req.workflow_domain,
                feature_build=req.feature_build,
                provider_override=req.provider,
                model_override=req.model,
                effort_override=req.effort,
                pending_operation_id=req.pending_operation_id,
                confirmation_decision=req.confirmation_decision,
                preview_only=req.preview_only,
                locked_objects=req.locked_objects,
                locked_part_paths=req.locked_part_paths,
                editable_fields=req.editable_fields,
                require_approval_tools=req.require_approval_tools,
                approval_id=req.approval_id,
                hide_user_message=req.hide_user_message,
            )
            http_status = res.pop("_http_status", None) if isinstance(res, dict) else None
            if http_status:
                if res.get("reply") is None:
                    res.pop("reply", None)
                return JSONResponse(status_code=int(http_status), content=res)
            return res
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    def _require_orchestrator() -> Any:
        if orchestrator is None:
            raise HTTPException(status_code=503, detail=f"Agent 引擎未就绪（降级模式）：{orchestrator_error or 'orchestrator unavailable'}")
        return orchestrator

    @app.post("/api/agent/approvals/{approval_id}/resolve")
    async def resolve_runtime_approval_endpoint(approval_id: str, req: RuntimeApprovalResolveReq):
        _require_orchestrator()
        decision = str(req.decision or "confirm").strip().lower()
        eff_session_id = str(req.sessionId or "").strip()
        sess = store_db.get_session(eff_session_id) if eff_session_id else None
        eff_project_id = str(
            req.projectId
            or (sess.get("project_id") if isinstance(sess, dict) else "")
            or ""
        ).strip()
        appr_row, err_code, err_msg = _resolve_runtime_approval(
            approval_id,
            session_id=eff_session_id,
            project_id=eff_project_id,
            decision=decision,
        )
        if err_code or not appr_row:
            fail_receipt = build_operation_receipt(
                project_id=eff_project_id,
                session_id=eff_session_id,
                status="failed",
                mutated=False,
                pending_operation_id=approval_id,
                reason=err_code or "approval_failed",
            )
            return JSONResponse(
                status_code=409,
                content={
                    "ok": False,
                    "error": err_code or "approval_failed",
                    "message": err_msg,
                    "detail": err_msg,
                    "operationReceipt": fail_receipt,
                },
            )
        if decision == "cancel":
            cancel_receipt = build_operation_receipt(
                project_id=str(appr_row.get("project") or eff_project_id),
                session_id=str(appr_row.get("session") or eff_session_id),
                status="cancelled",
                mutated=False,
                pending_operation_id=approval_id,
                reason="user_cancelled",
            )
            cancel_receipt["hostSummary"] = "已取消该待审批操作。"
            return {
                "ok": True,
                "cancelled": True,
                "approval": appr_row,
                "operationReceipt": cancel_receipt,
            }
        if req.message is not None and eff_session_id:
            res = await _submit_agent_turn(
                session_id=eff_session_id,
                message=str(req.message),
                project_id=str(appr_row.get("project") or eff_project_id) or None,
                approval_id=approval_id,
                confirmation_decision="confirm",
            )
            http_status = res.pop("_http_status", None) if isinstance(res, dict) else None
            if http_status:
                return JSONResponse(status_code=int(http_status), content=res)
            return res
        return {
            "ok": True,
            "approved": True,
            "approvalId": approval_id,
            "approval": appr_row,
        }

    @app.post("/api/agent/undo")
    async def runtime_undo(payload: dict[str, Any]):
        from .agent.runtime.transactions import _UNSET
        try:
            if not isinstance(payload, dict):
                return {"ok": False, "error": "无效请求体"}
            has_camel = "operationId" in payload
            has_snake = "operation_id" in payload
            if has_camel and has_snake and payload["operationId"] != payload["operation_id"]:
                return {"ok": False, "error": "operationId 与 operation_id 参数冲突，未执行撤销。"}
            kwargs: dict[str, Any] = {}
            if has_camel:
                kwargs["operation_id"] = payload["operationId"]
            elif has_snake:
                kwargs["operation_id"] = payload["operation_id"]
            else:
                kwargs["operation_id"] = _UNSET
            if "scope" in payload:
                kwargs["scope"] = payload["scope"]
            else:
                kwargs["scope"] = _UNSET
            await planner_pool.invalidate(project_id=payload.get("projectId"))
            return await _require_orchestrator().undo_turn(
                payload.get("projectId"),
                payload.get("sessionId"),
                payload.get("undoToken"),
                **kwargs,
            )
        except (ValueError, RuntimeError) as error:
            return {"ok": False, "error": str(error)}

    @app.post("/api/agent/recover")
    async def runtime_recover(payload: dict[str, Any]):
        from .agent.runtime.operations import recover_from_ui

        return await recover_from_ui(_require_orchestrator(), payload)

    @app.post("/api/agent/runs/{run_id}/reconcile")
    async def reconcile_run(run_id: str, payload: dict[str, Any]):
        from .agent.runtime.transactions import reconcile

        if not isinstance(payload, dict):
            raise HTTPException(
                status_code=400,
                detail={"code": "UNVERIFIED", "error": "Request body must be an object."},
            )
        req_pid = str(payload.get("projectId") or "").strip()
        req_sid = str(payload.get("sessionId") or "").strip()
        cfg = cfg_store.load()
        active_pid = str(cfg.get("activeProjectId") or "").strip()
        if not active_pid:
            raise HTTPException(
                status_code=403,
                detail={"code": "SCOPE_CHANGED", "error": "当前无活动工程，已拒绝对账恢复。"},
            )
        if not req_pid:
            raise HTTPException(
                status_code=403,
                detail={"code": "SCOPE_CHANGED", "error": "缺少 projectId，已拒绝对账恢复。"},
            )
        if req_pid != active_pid:
            raise HTTPException(
                status_code=403,
                detail={"code": "SCOPE_CHANGED", "error": "禁止跨工程执行对账恢复。"},
            )
        if not req_sid:
            raise HTTPException(
                status_code=400,
                detail={"code": "UNVERIFIED", "error": "sessionId is required."},
            )
        try:
            # Desktop startup supplies no db override. Use the same store as the runtime.
            sess = store_db.get_session(req_sid)
        except sqlite3.Error as exc:
            raise HTTPException(
                status_code=503,
                detail={"code": "UNVERIFIED", "error": "暂时无法核对会话归属，未执行对账恢复。"},
            ) from exc
        if not sess or str(sess.get("project_id") or "").strip() != active_pid:
            raise HTTPException(
                status_code=403,
                detail={"code": "SCOPE_CHANGED", "error": "会话不属于当前活动工程，已拒绝对账恢复。"},
            )
        runtime = _require_orchestrator()
        try:
            result = await reconcile(runtime, active_pid, req_sid, run_id)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=409, detail={"code": "SCOPE_CHANGED", "error": str(exc)})
        if not isinstance(result, dict):
            return {"ok": False, "runId": run_id, "projectId": active_pid, "sessionId": req_sid, "stageReconcile": {"status": "unknown", "retryable": True}}
        stage_rec = result.get("stageReconcile")
        if not isinstance(stage_rec, dict):
            stage_rec = {
                "status": str(result.get("stageStatus") or "none"),
                "affectedFiles": list(result.get("affectedFiles") or []),
                "conflicts": list(result.get("conflicts") or []),
                "retryable": bool(result.get("retryable", False)),
            }
        return {
            **result,
            "projectId": active_pid,
            "sessionId": req_sid,
            "stageReconcile": {
                "status": str(stage_rec.get("status") or "none"),
                "affectedFiles": list(stage_rec.get("affectedFiles") or []),
                "conflicts": list(stage_rec.get("conflicts") or []),
                "retryable": bool(stage_rec.get("retryable", False)),
                **stage_rec,
            },
        }

    @app.get("/api/agent/runtime/evidence/{evidence_id}/image")
    async def api_runtime_evidence_image(
        evidence_id: str,
        project_id: str = Query(...),
        session_id: str = Query(...),
    ):
        from .agent.runtime.evidence import resolve_authorized_evidence_image
        from .config import APP_DATA_DIR as _EV_DATA_DIR

        runtime = _require_orchestrator()
        data_dir = Path(getattr(runtime, "data_dir", None) or _EV_DATA_DIR)
        res = resolve_authorized_evidence_image(
            data_dir,
            evidence_id,
            project_id=project_id,
            session_id=session_id,
        )
        if not res.get("ok"):
            status_code = int(res.get("status") or 404)
            return JSONResponse(status_code=status_code, content=res)
        return Response(
            content=res["bytes"],
            media_type=str(res.get("mimeType") or "image/png"),
            headers={
                "Cache-Control": "no-store",
                "X-Evidence-Sha256": str(res.get("sha256") or ""),
            },
        )

    @app.get("/api/agent/runs/{run_id}")
    async def runtime_run(run_id: str, projectId: str, sessionId: str, after: int = 0):
        runtime = _require_orchestrator()
        try:
            row = runtime.journal.lookup(sessionId,projectId,run_id)
        except ValueError as error:
            raise HTTPException(status_code=404,detail=str(error))
        return {"runId":run_id,"status":row["state"],"events":runtime.journal.events(run_id,after),
                "result":json.loads(row["response"]) if row["response"] else None}

    @app.get("/api/chat/sessions/{session_id}/active-run")
    async def api_chat_session_active_run(session_id: str, after_seq: int = Query(default=0, ge=0)):
        return run_stream_hub.get_snapshot(session_id, after_seq=after_seq)

    @app.websocket("/ws/chat/{session_id}")
    async def ws_chat(websocket: WebSocket, session_id: str):
        ok, reason = validate_ws_connection(websocket, server_port=_ws_server_port(websocket))
        if not ok:
            await websocket.close(code=1008, reason=reason)
            return
        await websocket.accept()
        if orchestrator is None:
            await websocket.send_json({"type": "error", "error": f"Agent 引擎未就绪（降级模式）：{orchestrator_error or 'orchestrator unavailable'}"})
            await websocket.close(code=1013)
            return
        active_task: asyncio.Task[Any] | None = None
        turn_seq = 0
        active_submission: dict[str, Any] | None = None
        model_frames: dict[str, asyncio.Future] = {}
        ws_closed = False
        attach_forward_task: asyncio.Task[Any] | None = None
        attach_unsub: Any = None

        async def _try_send_ws(payload: dict[str, Any]) -> bool:
            nonlocal ws_closed
            if ws_closed:
                return False
            try:
                await websocket.send_json(payload)
                return True
            except Exception:
                ws_closed = True
                return False

        async def _cleanup_attach() -> None:
            nonlocal attach_forward_task, attach_unsub
            ft = attach_forward_task
            attach_forward_task = None
            unsub_fn = attach_unsub
            attach_unsub = None
            if unsub_fn is not None:
                try:
                    unsub_fn()
                except Exception:
                    pass
            if ft is not None and not ft.done():
                ft.cancel()
                try:
                    await asyncio.wait_for(ft, timeout=2.0)
                except (Exception, asyncio.CancelledError):
                    pass

        async def _forward_subscription(
            sub_queue: asyncio.Queue[dict[str, Any]],
            unsub_fn: Any,
            initial_last_seq: int,
        ) -> None:
            last_sent_seq = initial_last_seq
            try:
                while not ws_closed:
                    ev = await sub_queue.get()
                    if not isinstance(ev, dict):
                        continue
                    seq_val = int(ev.get("streamSeq") or 0)
                    if seq_val > 0 and seq_val <= last_sent_seq:
                        continue
                    if seq_val > last_sent_seq:
                        last_sent_seq = seq_val
                    sent_ok = await _try_send_ws(ev)
                    if not sent_ok:
                        break
                    if str(ev.get("type") or "") in _RUN_TERMINAL_EVENT_TYPES:
                        break
            except asyncio.CancelledError:
                pass
            finally:
                try:
                    unsub_fn()
                except Exception:
                    pass

        async def _stop_active() -> None:
            nonlocal active_task
            t_cur = active_task
            active_task = None
            cancelled_hub = run_stream_hub.cancel_run(session_id)
            if t_cur and not t_cur.done():
                if not cancelled_hub:
                    t_cur.cancel()
                try:
                    await asyncio.wait_for(t_cur, timeout=4.0)
                except (Exception, asyncio.CancelledError):
                    pass

        def _resolve_req_project_id(raw_payload: dict[str, Any]) -> str:
            explicit = str(raw_payload.get("project_id") or raw_payload.get("projectId") or "").strip()
            if explicit:
                return explicit
            sess_row = store_db.get_session(session_id)
            if isinstance(sess_row, dict):
                return str(sess_row.get("project_id") or "").strip()
            return ""

        async def _run(raw: dict[str, Any], my_seq: int, req_id: str):
            active_intent_res: dict[str, Any] | None = None
            active_op_id: str | None = None
            active_turn_id: str | None = None
            active_pid: str = _resolve_req_project_id(raw)
            deferred_done_event: dict[str, Any] | None = None
            cur_req_payload: dict[str, Any] = dict(raw)

            async def _publish_and_send(ev: dict[str, Any]) -> None:
                req_field = raw.get("request_id") or raw.get("requestId") or ev.get("request_id") or req_id
                payload = {**ev, "request_id": req_field}
                published = run_stream_hub.publish(session_id, payload, request_id=req_id)
                await _try_send_ws(published)

            async def _send(ev: dict[str, Any], *, _allow_defer: bool = True):
                nonlocal deferred_done_event
                if my_seq != turn_seq:
                    return
                ev_type = ev.get("type")
                if (
                    _allow_defer
                    and ev_type == "done"
                    and orchestrator.steer_broker.has_pending(session_id)
                ):
                    deferred_done_event = ev
                    return
                if ev_type == "model_frame" and (raw.get("model_frames") is True or raw.get("modelFrames") is True):
                    frame_id = str(ev.get("frameId") or "").strip() or uuid.uuid4().hex
                    ack = model_frames[frame_id] = asyncio.get_running_loop().create_future()
                    try:
                        sent = await _try_send_ws({**ev, "frameId": frame_id})
                        if not sent:
                            raise ValueError("画布连接已断开，已停止建模。")
                        reply = await asyncio.wait_for(ack, timeout=12)
                        if not isinstance(reply, dict) or reply.get("ok") is not True:
                            raise ValueError(
                                (reply.get("error") if isinstance(reply, dict) else None)
                                or "画布未确认，已停止建模。"
                            )
                    except asyncio.TimeoutError:
                        raise ValueError("画布回读超时，已停止建模。") from None
                    finally:
                        model_frames.pop(frame_id, None)
                    return reply
                if ev_type == "done" and "operationReceipt" not in ev and active_pid:
                    receipt = _build_turn_receipt(
                        ev,
                        project_id=active_pid,
                        session_id=session_id,
                        operation_id=active_op_id,
                        turn_id=active_turn_id,
                    )
                    ev = {**ev, "operationReceipt": receipt}
                    if active_intent_res is not None:
                        merged_ir = {**active_intent_res, "operationReceipt": receipt}
                        ev = {**ev, "intentResolution": merged_ir}
                elif ev_type == "cancelled" and "operationReceipt" not in ev and active_pid:
                    receipt = build_operation_receipt(
                        project_id=active_pid,
                        session_id=session_id,
                        operation_id=active_op_id,
                        turn_id=active_turn_id,
                        status="cancelled",
                        mutated=False,
                        reason="cancelled",
                    )
                    ev = {**ev, "operationReceipt": receipt}
                elif ev_type == "error" and "operationReceipt" not in ev and active_pid:
                    receipt = build_operation_receipt(
                        project_id=active_pid,
                        session_id=session_id,
                        operation_id=active_op_id,
                        turn_id=active_turn_id,
                        status="failed",
                        mutated=False,
                        reason=str(ev.get("error") or "error"),
                    )
                    ev = {**ev, "operationReceipt": receipt}
                if ev.get("snapshot"):
                    ev = {**ev, "snapshot": _decorate_snapshot(ev["snapshot"])}
                await _publish_and_send(ev)

            try:
                def _set_ctx(pid_val: str, op_id: str | None, turn_id: str | None, intent_obj: dict[str, Any] | None) -> None:
                    nonlocal active_pid, active_op_id, active_turn_id, active_intent_res
                    active_pid = pid_val
                    active_op_id = op_id
                    active_turn_id = turn_id
                    active_intent_res = intent_obj

                def _opt_str_list(data: dict[str, Any], *keys: str) -> list[str] | None:
                    for k in keys:
                        if k in data and data[k] is not None:
                            return list(data[k]) if isinstance(data[k], (list, tuple, set)) else [str(data[k])]
                    return None

                ws_preview_only = bool(raw.get("preview_only") if "preview_only" in raw else raw.get("previewOnly", False))
                ws_pending_op_id = str(raw.get("pending_operation_id") or raw.get("pendingOperationId") or "").strip() or None
                ws_confirm_dec = raw.get("confirmation_decision") if "confirmation_decision" in raw else raw.get("confirmationDecision")
                ws_approval_id = str(raw.get("approval_id") or raw.get("approvalId") or "").strip() or None
                ws_hide_user_message = bool(raw.get("hide_user_message") or raw.get("hideUserMessage"))

                submit_res = await _submit_agent_turn(
                    session_id=session_id,
                    message=str(raw.get("message") or "").strip(),
                    project_id=raw.get("project_id") or raw.get("projectId"),
                    request_id=raw.get("request_id") or raw.get("requestId"),
                    model_context=raw.get("model_context") if isinstance(raw.get("model_context"), dict) else None,
                    model_frames=bool(raw.get("model_frames") is True or raw.get("modelFrames") is True),
                    pick_ids=list(raw.get("pick_ids") or []),
                    focused_part_paths=list(raw.get("focused_part_paths") or []),
                    mentioned_files=list(raw.get("mentioned_files") or []),
                    mode=str(raw.get("mode") or "agent"),
                    speed=raw.get("speed"),
                    workflow_domain=raw.get("workflow_domain"),
                    feature_build=raw.get("feature_build") if isinstance(raw.get("feature_build"), dict) else None,
                    provider_override=raw.get("provider"),
                    model_override=raw.get("model"),
                    effort_override=raw.get("effort"),
                    pending_operation_id=ws_pending_op_id,
                    confirmation_decision=ws_confirm_dec,
                    preview_only=ws_preview_only,
                    locked_objects=_opt_str_list(raw, "locked_objects", "lockedObjects"),
                    locked_part_paths=_opt_str_list(raw, "locked_part_paths", "lockedPartPaths"),
                    editable_fields=_opt_str_list(raw, "editable_fields", "editableFields"),
                    require_approval_tools=_opt_str_list(raw, "require_approval_tools", "requireApprovalTools"),
                    approval_id=ws_approval_id,
                    hide_user_message=ws_hide_user_message,
                    emit=_send,
                    on_context=_set_ctx,
                )
                if isinstance(submit_res, dict) and submit_res.get("_http_status"):
                    await _send({
                        "type": "done",
                        "ok": False,
                        "error": submit_res.get("error") or "confirmation_failed",
                        "reply": submit_res.get("reply") if submit_res.get("reply") is not None else "",
                        "operationReceipt": submit_res.get("operationReceipt"),
                    })
                    return
                if isinstance(submit_res, dict) and submit_res.get("code") in (
                    "REQUEST_IN_FLIGHT", "REQUEST_OUTCOME_UNKNOWN"
                ):
                    return
                # If a live steering note arrived during the tail of a turn, continue seamlessly
                # preserving ALL parent turn constraints (never force speed="fast", never drop modelFrames/locks).
                # Emit `steer_consumed` only; `steer_applied` is emitted only after verified write/render evidence.
                # Stop is triggered deterministically by `type == "cancel"`, never by stop-word regex.
                while my_seq == turn_seq and orchestrator.steer_broker.has_pending(session_id):
                    deferred_done_event = None
                    tail_notes = orchestrator.steer_broker.drain(session_id)
                    if not tail_notes:
                        break
                    from .agent.runtime import intake as runtime_intake

                    followup_req = runtime_intake.build_followup_turn_request(
                        cur_req_payload,
                        tail_notes,
                        parent_run_id=str(active_turn_id or ""),
                    )
                    cur_req_payload = followup_req
                    note_ids = list(followup_req.get("steerNoteIds") or [])
                    await _send({
                        "type": "steer_consumed",
                        "notes": followup_req.get("steeringNotes") or tail_notes,
                        "noteIds": note_ids,
                        "steeringSeq": followup_req.get("steeringSeq"),
                    })
                    followup_opts: dict[str, Any] = {
                        "session_id": session_id,
                        "user_text": followup_req["user_text"],
                        "mode": followup_req["mode"],
                        "workflow_domain": followup_req.get("workflow_domain"),
                        "provider_override": followup_req.get("provider_override"),
                        "model_override": followup_req.get("model_override"),
                        "effort_override": followup_req.get("effort_override"),
                        "project_id": followup_req.get("project_id") or active_pid or None,
                        "request_id": followup_req.get("request_id"),
                        "parentRequestId": followup_req.get("parentRequestId"),
                        "parentRunId": followup_req.get("parentRunId"),
                        "isFollowupTurn": True,
                        "steeringSeq": followup_req.get("steeringSeq"),
                        "steeringNotes": followup_req.get("steeringNotes"),
                        "steerNoteIds": note_ids,
                        "steerMeta": followup_req.get("steerMeta"),
                        "model_frames": bool(followup_req.get("model_frames")),
                        "modelFrames": bool(followup_req.get("modelFrames")),
                        "preview_only": bool(followup_req.get("preview_only")),
                        "read_only": bool(followup_req.get("read_only")),
                        "allow_studio": bool(followup_req.get("allow_studio")),
                        "selection": followup_req.get("selection"),
                        "selection_details": followup_req.get("selection_details"),
                        "pick_ids": followup_req.get("pick_ids"),
                        "focused_part_paths": followup_req.get("focused_part_paths"),
                        "model_context": followup_req.get("model_context"),
                        "locked_fields": followup_req.get("locked_fields"),
                        "locked_objects": followup_req.get("locked_objects"),
                        "locked_part_paths": followup_req.get("locked_part_paths"),
                        "editable_fields": followup_req.get("editable_fields"),
                        "require_approval_tools": followup_req.get("require_approval_tools"),
                        "approvals": followup_req.get("approvals"),
                        "approval_id": followup_req.get("approval_id"),
                        "emit": _send,
                    }
                    if followup_req.get("speed") is not None:
                        followup_opts["speed"] = followup_req["speed"]
                    await orchestrator.run_turn(**followup_opts)
                if deferred_done_event is not None and my_seq == turn_seq:
                    final_ev = deferred_done_event
                    deferred_done_event = None
                    await _send(final_ev, _allow_defer=False)
            except asyncio.CancelledError:
                if my_seq == turn_seq:
                    await _publish_and_send({
                        "type": "cancelled",
                        "operationReceipt": build_operation_receipt(
                            project_id=active_pid,
                            session_id=session_id,
                            operation_id=active_op_id,
                            turn_id=active_turn_id,
                            status="cancelled",
                            mutated=False,
                            reason="cancelled",
                        ),
                    })
            except Exception as exc:
                if my_seq == turn_seq:
                    await _publish_and_send({
                        "type": "error",
                        "error": format_network_error(exc),
                        "operationReceipt": build_operation_receipt(
                            project_id=active_pid,
                            session_id=session_id,
                            operation_id=active_op_id,
                            turn_id=active_turn_id,
                            status="failed",
                            mutated=False,
                            reason=str(exc),
                        ),
                    })
            finally:
                run_stream_hub.finish_run(session_id, req_id)

        def _spawn_run(payload: dict[str, Any]) -> None:
            nonlocal active_task, active_submission, turn_seq
            turn_seq += 1
            active_submission = payload
            req_id = (
                str(payload.get("request_id") or payload.get("requestId") or "").strip()
                or f"req_{uuid.uuid4().hex[:12]}"
            )
            proj_id = _resolve_req_project_id(payload)
            run_stream_hub.start_run(session_id, req_id, project_id=proj_id)
            task = asyncio.create_task(_run(payload, turn_seq, req_id))
            active_task = task
            run_stream_hub.attach_task(session_id, req_id, task)

        try:
            while True:
                raw = await websocket.receive_json()
                if not isinstance(raw, dict):
                    continue
                rtype = raw.get("type")
                if rtype == "attach":
                    await _cleanup_attach()
                    raw_after = raw.get("afterSeq") if "afterSeq" in raw else raw.get("after_seq", 0)
                    try:
                        after_seq = max(0, int(raw_after or 0))
                    except (TypeError, ValueError):
                        after_seq = 0
                    snap, sub_queue, unsub_fn = run_stream_hub.subscribe(session_id, after_seq=after_seq)
                    attached_ok = await _try_send_ws({
                        "type": "stream_attached",
                        "sessionId": session_id,
                        "running": bool(snap["running"]),
                        "requestId": snap["requestId"],
                        "lastSeq": int(snap["lastSeq"]),
                    })
                    if not attached_ok:
                        unsub_fn()
                        break
                    last_replayed_seq = after_seq
                    for missed_ev in snap["events"]:
                        seq_val = int(missed_ev.get("streamSeq") or 0)
                        if seq_val > last_replayed_seq:
                            last_replayed_seq = seq_val
                        if not await _try_send_ws(missed_ev):
                            unsub_fn()
                            return
                    if bool(snap["running"]):
                        attach_unsub = unsub_fn
                        attach_forward_task = asyncio.create_task(
                            _forward_subscription(sub_queue, unsub_fn, last_replayed_seq)
                        )
                    else:
                        unsub_fn()
                    continue
                if rtype == "model_frame_ack":
                    ack_frame_id = str(raw.get("frameId") or "").strip()
                    ack = model_frames.get(ack_frame_id)
                    if ack and not ack.done():
                        ack.set_result(dict(raw))
                    continue
                if rtype == "cancel":
                    orchestrator.steer_broker.clear(session_id)
                    run_stream_hub.cancel_run(session_id)
                    await _stop_active()
                    continue
                if rtype == "steer":
                    msg = str(raw.get("message") or "").strip()
                    if msg:
                        req_note_id = str(raw.get("noteId") or raw.get("note_id") or "").strip()
                        entry = orchestrator.steer_broker.push(session_id, msg)
                        if req_note_id:
                            existing_ids = {
                                str(n.get("id") or "")
                                for n in orchestrator.steer_broker.peek(session_id)
                                if n is not entry
                            }
                            if req_note_id not in existing_ids:
                                entry["id"] = req_note_id
                        entry["noteId"] = entry["id"]
                        hub_snap = run_stream_hub.get_snapshot(session_id)
                        local_running = bool(active_task and not active_task.done())
                        hub_running = bool(hub_snap.get("running"))
                        active_req_id = (
                            (
                                (active_submission or {}).get("request_id")
                                or (active_submission or {}).get("requestId")
                            )
                            if local_running
                            else (
                                hub_snap.get("requestId")
                                if hub_running
                                else (raw.get("request_id") or raw.get("requestId"))
                            )
                        )
                        queued_ev: dict[str, Any] = {
                            "type": "steer_queued",
                            "note": entry,
                            "noteId": entry["id"],
                        }
                        if active_req_id:
                            queued_ev["request_id"] = active_req_id
                        await _try_send_ws(queued_ev)
                        if not local_running and not hub_running:
                            drained = orchestrator.steer_broker.drain(session_id)
                            if drained:
                                joined = "\n".join(n["text"] for n in drained)
                                _spawn_run({**raw, "message": joined})
                    continue
                message = str(raw.get("message") or "").strip()
                pending_op_id = str(raw.get("pending_operation_id") or raw.get("pendingOperationId") or "").strip()
                approval_id_val = str(raw.get("approval_id") or raw.get("approvalId") or "").strip()
                if not message and not pending_op_id and not approval_id_val:
                    continue
                incoming_id = raw.get("request_id") or raw.get("requestId")
                if active_task and not active_task.done() and active_submission is not None:
                    current_id = active_submission.get("request_id") or active_submission.get("requestId")
                    if incoming_id and incoming_id == current_id:
                        # Keep the original sender and pending steering notes alive.
                        # An acknowledgement must not terminate the original stream.
                        same = raw == active_submission
                        await _try_send_ws({
                            "type": "request_ack", "request_id": incoming_id,
                            "code": "REQUEST_IN_FLIGHT" if same else "REQUEST_ID_CONFLICT",
                            "summary": "原请求仍在执行，未重复提交。" if same else "请求编号已占用，未替换原任务。",
                        })
                        continue
                elif incoming_id:
                    cur_snap = run_stream_hub.get_snapshot(session_id)
                    if cur_snap.get("running") and incoming_id == cur_snap.get("requestId"):
                        await _try_send_ws({
                            "type": "request_ack", "request_id": incoming_id,
                            "code": "REQUEST_IN_FLIGHT",
                            "summary": "原请求仍在执行，未重复提交。",
                        })
                        continue
                orchestrator.steer_broker.clear(session_id)
                await _cleanup_attach()
                await _stop_active()
                _spawn_run(raw)
        except WebSocketDisconnect:
            return
        except Exception:
            return
        finally:
            ws_closed = True
            await _cleanup_attach()

    # -- Dual-Speed Workflow: Live Steer, Compaction, Checkpoints, Journal & Critic --
    @app.post("/api/sessions/{session_id}/steer")
    async def session_steer(session_id: str, req: SteerReq):
        _orch = _require_orchestrator()
        if not store_db.get_session(session_id):
            raise HTTPException(status_code=404, detail="Session not found")
        try:
            note = orchestrator.steer_broker.push(session_id, req.message)
            return {"ok": True, "note": note, "pendingCount": len(orchestrator.steer_broker.peek(session_id))}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/sessions/{session_id}/compact")
    async def session_compact(session_id: str):
        sess = store_db.get_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="Session not found")
        mem = update_session_facts_and_compact(
            store_db,
            session_id=session_id,
            project_id=sess["project_id"],
            force_compact=True,
        )
        return {"ok": True, "memory": mem}

    @app.get("/api/sessions/{session_id}/workflow")
    async def session_workflow_state(session_id: str):
        sess = store_db.get_session(session_id)
        if not sess:
            raise HTTPException(status_code=404, detail="Session not found")
        return {
            "sessionId": session_id,
            "memory": store_db.get_session_memory(session_id),
            "journal": store_db.list_journal(session_id=session_id, limit=25),
            "checkpoints": store_db.list_checkpoints(project_id=sess["project_id"], limit=20),
            "pendingSteers": orchestrator.steer_broker.peek(session_id) if orchestrator is not None else [],
        }

    @app.get("/api/checkpoints")
    async def list_checkpoints(project_id: str | None = None, session_id: str | None = None):
        proj = _require_project(project_id)
        return {"checkpoints": store_db.list_checkpoints(project_id=proj["id"], session_id=session_id, limit=25)}

    @app.post("/api/checkpoints")
    async def create_checkpoint_endpoint(req: CheckpointCreateReq):
        _require_orchestrator()
        proj = _require_project(req.project_id)
        cp = await orchestrator.checkpoints.create(
            project_id=proj["id"],
            project_root=Path(proj["root"]),
            session_id=req.session_id,
            label=req.label or "手动存档点",
            save_studio=req.save_studio,
        )
        return {"ok": True, "checkpoint": cp}

    @app.post("/api/checkpoints/{checkpoint_id}/restore")
    async def restore_checkpoint_endpoint(checkpoint_id: str, req: CheckpointRestoreReq):
        _require_orchestrator()
        cp = store_db.get_checkpoint(checkpoint_id)
        if not cp:
            raise HTTPException(status_code=404, detail="Checkpoint not found")
        cp_pid = str(cp.get("project_id") or "").strip()
        req_pid = str(req.project_id or "").strip()
        if req_pid and cp_pid and req_pid != cp_pid:
            raise HTTPException(status_code=409, detail=f"checkpoint_project_mismatch: checkpoint belongs to {cp_pid}, cannot restore into {req_pid}")
        proj = _require_project(req_pid or cp_pid)
        if cp_pid and str(proj.get("id") or "").strip() != cp_pid:
            raise HTTPException(status_code=409, detail=f"checkpoint_project_mismatch: resolved project {proj.get('id')} != {cp_pid}")
        cp_root = str((cp.get("meta") or {}).get("projectRoot") or "").strip()
        if not cp_root:
            if not req.confirm_legacy:
                raise HTTPException(status_code=409, detail="legacy_checkpoint_root_unverified: 旧检查点缺少工程目录记录，请核对后显式确认恢复")
        else:
            try:
                if Path(proj["root"]).resolve() != Path(cp_root).resolve():
                    raise HTTPException(status_code=409, detail="checkpoint_project_root_mismatch")
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(status_code=409, detail="checkpoint_project_root_unverifiable")
        res = await orchestrator.checkpoints.restore(
            checkpoint_id,
            Path(proj["root"]),
            restore_place=req.restore_place,
        )
        if isinstance(res, dict) and res.get("ok") is False:
            return JSONResponse(status_code=409, content=res)
        return res

    @app.post("/api/workflow/critic")
    async def run_visual_critic_endpoint(req: VisualCriticReq):
        snap = store_db.get_snapshot(req.snapshot_id)
        if not snap:
            raise HTTPException(status_code=404, detail="Snapshot not found")
        proj = _require_project(req.project_id or snap["project_id"])
        root = Path(proj["root"])
        cfg = cfg_store.load()
        eng = cfg["engine"]
        director = cfg_store.get_map_director(proj["id"])
        ref_file: Path | None = None
        if director.get("referenceImagePath"):
            try:
                cand = _safe_project_path(root, str(director["referenceImagePath"]))
                if cand.is_file():
                    ref_file = cand
            except Exception:
                pass
        verdict = await run_independent_visual_critic(
            target_image=Path(snap["image_path"]),
            user_goal=req.goal,
            engine_cfg=eng,
            project_root=root,
            active_provider=str(eng.get("provider") or "cli_agy"),
            active_model=str(eng.get("model") or ""),
            reference_image=ref_file,
            reference_palette=director.get("referencePalette"),
            allow_cli_fallback=True,
        )
        return {"ok": True, "critic": verdict}

    # -- Spatial Snapshots & Grounding --
    @app.get("/api/snapshots")
    async def list_snapshots(project_id: str | None = None):
        snaps = [_decorate_snapshot(s) for s in store_db.list_snapshots(project_id)]
        return {"snapshots": snaps}

    @app.get("/api/snapshots/file/{rel_path:path}")
    async def serve_snapshot_file(rel_path: str):
        base = SNAPSHOTS_DIR.resolve()
        target = (base / rel_path).resolve()
        if target != base and base not in target.parents:
            raise HTTPException(status_code=403, detail="Forbidden path")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Snapshot file not found")
        return FileResponse(str(target), headers={"Cache-Control": "no-store"})

    @app.get("/api/snapshots/{snapshot_id}/image")
    async def serve_snapshot_image(snapshot_id: str):
        snap = store_db.get_snapshot(snapshot_id)
        if not snap or not snap.get("image_path"):
            raise HTTPException(status_code=404, detail="Snapshot not found")
        base = SNAPSHOTS_DIR.resolve()
        target = Path(str(snap["image_path"])).resolve()
        if target != base and base not in target.parents:
            raise HTTPException(status_code=403, detail="Forbidden path")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Snapshot image not found")
        return FileResponse(str(target), headers={"Cache-Control": "no-store"})

    @app.get("/api/snapshots/{snapshot_id}")
    async def get_snapshot(snapshot_id: str):
        snap = store_db.get_snapshot(snapshot_id)
        if not snap:
            raise HTTPException(status_code=404, detail="Snapshot not found")
        picks = [_decorate_pick(p) for p in store_db.list_picks(snapshot_id)]
        parent = _decorate_snapshot(store_db.get_snapshot(snap["parent_snapshot_id"])) if snap.get("parent_snapshot_id") else None
        return {"snapshot": _decorate_snapshot(snap), "picks": picks, "parentSnapshot": parent}

    @app.delete("/api/snapshots/{snapshot_id}")
    async def delete_snapshot(snapshot_id: str):
        deleted = store_db.delete_snapshot(snapshot_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Snapshot not found")
        snap = deleted["snapshot"]
        picks = deleted["picks"]
        base = SNAPSHOTS_DIR.resolve()
        candidate_paths: set[str] = set()
        if snap.get("image_path"):
            candidate_paths.add(str(snap["image_path"]))
        for p in picks:
            if p.get("crop_path"):
                candidate_paths.add(str(p["crop_path"]))
            if p.get("annotated_path"):
                candidate_paths.add(str(p["annotated_path"]))
        removed_files = 0
        for raw in candidate_paths:
            try:
                target = Path(raw).resolve()
                if target != base and base in target.parents and target.is_file():
                    target.unlink()
                    removed_files += 1
            except OSError:
                pass
        return {"ok": True, "deletedId": snapshot_id, "removedFiles": removed_files}

    @app.post("/api/snapshots/capture-studio")
    async def capture_studio(req: CaptureStudioReq):
        proj = _require_project(req.project_id)
        restore_cam = None
        preset = req.camera_preset or "current"
        if preset == "reference_match":
            director = cfg_store.get_map_director(proj["id"])
            if isinstance(director.get("referenceCamera"), dict):
                restore_cam = director["referenceCamera"]
            else:
                preset = "current"
        elif req.parent_snapshot_id and req.restore_parent_camera:
            ps = store_db.get_snapshot(req.parent_snapshot_id)
            if ps and (ps.get("meta") or {}).get("camera"):
                restore_cam = ps["meta"]["camera"]
        try:
            if req.multi_angle:
                director = cfg_store.get_map_director(proj["id"])
                ref_file = None
                ref_rel = str(director.get("referenceImagePath") or "").strip()
                if ref_rel:
                    try:
                        cand_r = _safe_project_path(Path(proj["root"]), ref_rel)
                        if cand_r.is_file():
                            ref_file = cand_r
                    except Exception:
                        ref_file = None
                ma = await capture_studio_multi_angle_snapshots(
                    bridge,
                    proj["id"],
                    title=req.title or "多角度实机总览",
                    target_path=req.target_path,
                    reference_camera=restore_cam,
                    reference_image=ref_file,
                    angles=req.angles,
                )
                saved_views = []
                for vp in ma.get("view_payloads") or []:
                    sv = store_db.create_snapshot(
                        snapshot_id=vp["snapshot_id"],
                        project_id=proj["id"],
                        session_id=req.session_id,
                        source="roblox_studio",
                        title=vp["title"],
                        image_path=vp["image_path"],
                        meta=vp["meta"],
                        regions=vp.get("regions") or [],
                        parent_snapshot_id=req.parent_snapshot_id,
                    )
                    saved_views.append(_decorate_snapshot(sv))
                sp = ma["sheet_payload"]
                saved_sheet = store_db.create_snapshot(
                    snapshot_id=sp["snapshot_id"],
                    project_id=proj["id"],
                    session_id=req.session_id,
                    source="roblox_studio",
                    title=sp["title"],
                    image_path=sp["image_path"],
                    meta=sp["meta"],
                    regions=sp.get("regions") or [],
                    parent_snapshot_id=req.parent_snapshot_id,
                )
                return {
                    "ok": True,
                    "multiAngle": True,
                    "snapshot": _decorate_snapshot(saved_sheet),
                    "views": saved_views,
                    "comparePath": ma.get("compare_path") or "",
                }

            payload = await capture_studio_spatial_snapshot(
                bridge,
                proj["id"],
                title=req.title,
                restore_camera=restore_cam,
                camera_preset="current" if restore_cam else preset,
                target_path=req.target_path,
            )
            regions = payload["regions"]
            if req.auto_decompose:
                cfg = cfg_store.load()
                try:
                    vlm_regs = await decompose_snapshot_with_vlm(
                        Path(payload["image_path"]),
                        payload["meta"].get("objects") or [],
                        cfg["engine"],
                        content_kind="terrain_map",
                    )
                    if vlm_regs:
                        regions = vlm_regs + [r for r in regions if not any(v.get("fullName") == r.get("fullName") for v in vlm_regs)]
                except Exception:
                    pass
            saved = store_db.create_snapshot(
                snapshot_id=payload["snapshot_id"],
                project_id=proj["id"],
                session_id=req.session_id,
                source="roblox_studio",
                title=payload["title"],
                image_path=payload["image_path"],
                meta=payload["meta"],
                regions=regions,
                parent_snapshot_id=req.parent_snapshot_id,
            )
            return {"ok": True, "snapshot": _decorate_snapshot(saved)}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/studio/execute-luau")
    async def api_studio_execute_luau(req: ExecuteLuauReq):
        try:
            res = await bridge.execute_luau(req.script, timeout=max(5.0, min(120.0, float(req.timeout or 45.0))))
            # Only treat dict responses as bridge failures when explicitly tagged with errorCode or isError
            # so user Luau returning `{ok = false, error = "not_found"}` is preserved under HTTP ok=True.
            if isinstance(res, dict) and (res.get("errorCode") or res.get("isError") is True):
                return {
                    "ok": False,
                    "error": res.get("error") or "execute_luau_failed",
                    "errorCode": res.get("errorCode") or "mcp_error",
                    "result": res,
                }
            if isinstance(res, str) and res.startswith("[Luau Error]"):
                return {"ok": False, "error": res, "errorCode": "luau_error", "result": res}
            return {"ok": True, "result": res}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/snapshots/open-asset")
    @_disk_endpoint
    def open_asset_snapshot(req: OpenAssetSnapshotReq):
        """Open any project image as an interactive snapshot (reusing cached regions + smart classification)."""
        import shutil, uuid

        proj = _require_project(req.project_id)
        root = Path(proj["root"])
        src = _safe_project_path(root, req.rel_path)
        if not src.is_file():
            raise HTTPException(status_code=404, detail=f"Image not found: {req.rel_path}")

        content_cls = classify_visual_asset(req.rel_path, source="render_2d", title=req.title or src.name)
        # Reuse existing snapshot if already imported for this exact file (auto-upgrade old box-only regions to contours)
        for existing in store_db.list_snapshots(proj["id"], limit=80):
            if (existing.get("meta") or {}).get("sourcePath") == req.rel_path and Path(existing["image_path"]).is_file():
                dec = _decorate_snapshot(existing)
                regs = existing.get("regions") or []
                has_contours = any(isinstance(r.get("polygons"), list) and len(r["polygons"]) > 0 for r in regs)
                needs = bool(content_cls["autoDecompose"] and not has_contours)
                return {"ok": True, "snapshot": dec, "contentClass": content_cls, "needsAutoDecompose": needs}

        snap_dir = SNAPSHOTS_DIR / proj["id"]
        snap_dir.mkdir(parents=True, exist_ok=True)
        sid = f"snapimg_{uuid.uuid4().hex[:10]}"
        dst = snap_dir / f"{sid}{src.suffix.lower() or '.png'}"
        shutil.copy2(src, dst)
        meta: dict[str, Any] = {"sourcePath": req.rel_path, "objects": [], "contentClass": content_cls}
        sibling_meta = src.with_suffix(".meta.json")
        if sibling_meta.is_file():
            try:
                meta.update(json.loads(sibling_meta.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
        saved = store_db.create_snapshot(
            snapshot_id=sid,
            project_id=proj["id"],
            source="render_2d",
            title=req.title or src.name,
            image_path=str(dst),
            meta=meta,
            regions=[],
        )
        return {
            "ok": True,
            "snapshot": _decorate_snapshot(saved),
            "contentClass": content_cls,
            "needsAutoDecompose": bool(content_cls["autoDecompose"]),
        }

    # -- Map Director (Reference Concept Art, Locked Camera Bookmarks, Compare Sheet & Scene Audit) --
    @app.get("/api/map-director")
    async def get_map_director(project_id: str | None = None):
        proj = _require_project(project_id)
        data = cfg_store.get_map_director(proj["id"])
        ref_rel = data.get("referenceImagePath") or ""
        data["referenceUrl"] = f"/api/workspace/raw?path={ref_rel}&project_id={proj['id']}" if ref_rel else ""
        return {"ok": True, "project": proj, "director": data}

    @app.post("/api/map-director/reference")
    async def set_map_reference(req: MapReferenceReq):
        proj = _require_project(req.project_id)
        root = Path(proj["root"])
        target = _safe_project_path(root, req.rel_path)
        if not target.is_file():
            raise HTTPException(status_code=404, detail=f"Reference image not found: {req.rel_path}")
        try:
            palette = extract_palette_summary(target)
        except Exception:
            palette = None
        updated = cfg_store.update_map_director(
            proj["id"],
            {
                "referenceImagePath": req.rel_path,
                "referenceTitle": req.title or target.name,
                "referencePalette": palette,
            },
        )
        updated["referenceUrl"] = f"/api/workspace/raw?path={req.rel_path}&project_id={proj['id']}"
        return {"ok": True, "director": updated}

    @app.post("/api/map-director/lock-camera")
    async def lock_reference_camera(req: LockCameraReq):
        from datetime import datetime, timezone
        import uuid

        proj = _require_project(req.project_id)
        cam_data: dict[str, Any] | None = None
        if req.snapshot_id:
            snap = store_db.get_snapshot(req.snapshot_id)
            if snap and isinstance((snap.get("meta") or {}).get("camera"), dict):
                cam_data = snap["meta"]["camera"]
        if not cam_data:
            meta = await bridge.execute_luau(CAPTURE_METADATA_LUAU, timeout=20)
            if not isinstance(meta, dict) or not meta.get("ok") or not meta.get("camera"):
                raise HTTPException(status_code=400, detail="无法读取当前 Roblox Studio 相机，请确认 Studio 已打开并连接 MCP。")
            cam_data = meta["camera"]

        cur = cfg_store.get_map_director(proj["id"])
        bookmarks = [b for b in (cur.get("cameraBookmarks") or []) if b.get("name") != req.name]
        bookmarks.insert(
            0,
            {
                "id": f"cam_{uuid.uuid4().hex[:8]}",
                "name": req.name or "对齐效果图主视角",
                "camera": cam_data,
                "createdAt": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            },
        )
        updated = cfg_store.update_map_director(
            proj["id"],
            {"referenceCamera": cam_data, "cameraBookmarks": bookmarks[:12]},
        )
        ref_rel = updated.get("referenceImagePath") or ""
        updated["referenceUrl"] = f"/api/workspace/raw?path={ref_rel}&project_id={proj['id']}" if ref_rel else ""
        return {"ok": True, "director": updated}

    @app.post("/api/map-director/compare-sheet")
    @_disk_endpoint
    def create_compare_sheet(req: CompareSheetReq):
        import uuid

        proj = _require_project(req.project_id)
        director = cfg_store.get_map_director(proj["id"])
        ref_rel = director.get("referenceImagePath") or ""
        if not ref_rel:
            raise HTTPException(status_code=400, detail="尚未设定目标效果图，请先在「设计画布」选一张效果图设为目标。")
        ref_path = _safe_project_path(Path(proj["root"]), ref_rel)
        snap = store_db.get_snapshot(req.snapshot_id)
        if not snap or not Path(snap["image_path"]).is_file():
            raise HTTPException(status_code=404, detail="Live snapshot not found")

        sid = f"snapcmp_{uuid.uuid4().hex[:10]}"
        out_path = SNAPSHOTS_DIR / proj["id"] / f"{sid}.png"
        render_side_by_side_compare(ref_path, Path(snap["image_path"]), out_path)
        saved = store_db.create_snapshot(
            snapshot_id=sid,
            project_id=proj["id"],
            source="render_2d",
            title=f"效果图 vs 实机并排对比",
            image_path=str(out_path),
            meta={"sourcePath": f"compare/{sid}.png", "referencePath": ref_rel, "liveSnapshotId": snap["id"], "objects": []},
            regions=[],
            parent_snapshot_id=snap["id"],
        )
        return {"ok": True, "snapshot": _decorate_snapshot(saved)}

    @app.post("/api/map-director/audit")
    async def audit_live_scene(project_id: str | None = None):
        try:
            res = await bridge.execute_luau(AUDIT_SCENE_LUAU, timeout=25)
            return {"ok": True, "audit": res}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"场景体检失败：{exc}")

    @app.post("/api/studio/isolate-render")
    async def studio_isolate_render(req: IsolateRenderReq):
        """Non-destructively isolate and multi-angle render a selected model in Roblox Studio for canvas inspection."""
        proj = _require_project(req.project_id)
        target_path = req.target_path.strip()
        query = req.query.strip()
        source_snap_id = req.source_snapshot_id.strip()

        if req.pick_id and not target_path:
            pick = store_db.get_pick(req.pick_id)
            if pick:
                source_snap_id = source_snap_id or str(pick.get("snapshot_id") or "")
                anc = pick.get("anchor") or {}
                prim = anc.get("primary") or {}
                owner = prim.get("ownerModel") or prim.get("hitInstance") or {}
                target_path = str(anc.get("isolatedFrom") or owner.get("fullName") or "").strip()
                if not query:
                    query = str(owner.get("name") or (anc.get("silhouette") or {}).get("label") or "").strip()

        if not target_path and not query:
            raise HTTPException(status_code=400, detail="请先点选一个模型或提供模型名称/路径。")

        try:
            res = await isolate_render_studio_model(
                bridge,
                proj["id"],
                Path(proj["root"]),
                target_path=target_path,
                query=query,
                source_snapshot_id=source_snap_id,
            )
            saved_views = []
            for vp in res["view_payloads"]:
                sv = store_db.create_snapshot(
                    snapshot_id=vp["snapshot_id"],
                    project_id=proj["id"],
                    source="isolated_model",
                    title=vp["title"],
                    image_path=vp["image_path"],
                    meta=vp["meta"],
                    regions=vp["regions"],
                    parent_snapshot_id=source_snap_id,
                )
                saved_views.append(_decorate_snapshot(sv))

            sp = res["sheet_payload"]
            saved_sheet = store_db.create_snapshot(
                snapshot_id=sp["snapshot_id"],
                project_id=proj["id"],
                source="isolated_model",
                title=sp["title"],
                image_path=sp["image_path"],
                meta=sp["meta"],
                regions=sp["regions"],
                parent_snapshot_id=source_snap_id,
            )
            return {
                "ok": True,
                "sheet": _decorate_snapshot(saved_sheet),
                "views": saved_views,
                "isolation": res["isolation"],
            }
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"实机单独渲染失败：{exc}")

    @app.post("/api/studio/capture-motion")
    async def studio_capture_motion(req: MotionCaptureReq):
        """Capture dynamic multi-frame model/action sequence -> animated WebP + labeled contact sheet PNG."""
        proj = _require_project(req.project_id)
        try:
            res = await capture_studio_motion_preview(
                bridge,
                proj["id"],
                Path(proj["root"]),
                target_path=req.target_path,
                query=req.query,
                step_luau=req.step_luau,
                frame_count=req.frame_count,
                interval_sec=req.interval_sec,
                in_playtest=req.in_playtest,
                title=req.title,
            )
            sp = res["sheet_payload"]
            saved_sheet = store_db.create_snapshot(
                snapshot_id=sp["snapshot_id"],
                project_id=proj["id"],
                source="motion_preview",
                title=sp["title"],
                image_path=sp["image_path"],
                meta=sp["meta"],
                regions=sp["regions"],
            )
            ap = res["anim_payload"]
            saved_anim = store_db.create_snapshot(
                snapshot_id=ap["snapshot_id"],
                project_id=proj["id"],
                source="motion_preview",
                title=ap["title"],
                image_path=ap["image_path"],
                meta=ap["meta"],
                regions=ap["regions"],
                parent_snapshot_id=sp["snapshot_id"],
            )
            return {
                "ok": True,
                "anim": _decorate_snapshot(saved_anim),
                "sheet": _decorate_snapshot(saved_sheet),
                "motion": res["motion"],
            }
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"动态动作采样失败：{exc}")

    @app.post("/api/studio/verify-gameplay")
    async def studio_verify_gameplay(req: GameplayVerifyReq):
        """Boot Roblox Studio Playtest, execute optional gameplay probes, capture frames & check console errors."""
        proj = _require_project(req.project_id)
        try:
            res = await verify_studio_gameplay(
                bridge,
                proj["id"],
                Path(proj["root"]),
                test_goal=req.test_goal,
                navigate_to=req.navigate_to,
                key_actions=req.key_actions,
                client_test_luau=req.client_test_luau,
                server_test_luau=req.server_test_luau,
                capture_motion=req.capture_motion,
                stop_after=req.stop_after,
            )
            sp = res["sheet_payload"]
            saved_sheet = store_db.create_snapshot(
                snapshot_id=sp["snapshot_id"],
                project_id=proj["id"],
                source="gameplay_verify",
                title=sp["title"],
                image_path=sp["image_path"],
                meta=sp["meta"],
                regions=sp["regions"],
            )
            ap = res["anim_payload"]
            saved_anim = store_db.create_snapshot(
                snapshot_id=ap["snapshot_id"],
                project_id=proj["id"],
                source="gameplay_verify",
                title=ap["title"],
                image_path=ap["image_path"],
                meta=ap["meta"],
                regions=ap["regions"],
                parent_snapshot_id=sp["snapshot_id"],
            )
            return {
                "ok": True,
                "passed": res["passed"],
                "errors": res["errors"],
                "warnings": res["warnings"],
                "consoleTail": res["consoleTail"],
                "probeResults": res["probeResults"],
                "anim": _decorate_snapshot(saved_anim),
                "sheet": _decorate_snapshot(saved_sheet),
            }
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"玩法实机检验失败：{exc}")

    # -- Multi-Platform QA Endpoints (Scripts / 3D Model Preflight / Anti-Cheat Security) --
    @app.post("/api/qa/check-scripts")
    async def qa_check_scripts(req: QaCheckScriptsReq):
        """Run offline static script checks for the active project platform (Roblox Luau first)."""
        proj = _require_project(req.project_id)
        adapter = get_platform_adapter(proj.get("kind"))
        try:
            return await adapter.check_scripts(
                Path(proj["root"]),
                all_files=req.all_files,
                changed_files=req.changed_files,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"脚本静态检查失败：{exc}")

    @app.post("/api/qa/install-script-tools")
    async def qa_install_script_tools(req: QaInstallToolsReq):
        """Download missing offline script checkers (selene / luau-lsp / stylua) via configured proxy."""
        proj = _require_project(req.project_id)
        adapter = get_platform_adapter(proj.get("kind"))
        try:
            return await adapter.install_script_tools(tools=req.tools)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"离线检查工具安装失败：{exc}")

    @app.post("/api/qa/check-model")
    async def qa_check_model(req: QaCheckModelReq):
        """Validate one .glb/.gltf model or batch-scan project 3D models against platform budgets."""
        proj = _require_project(req.project_id)
        adapter = get_platform_adapter(proj.get("kind"))
        try:
            return await adapter.check_model(
                Path(proj["root"]),
                rel_path=req.path,
                max_triangles=req.max_triangles,
                max_texture_side=req.max_texture_side,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"3D 模型预检失败：{exc}")

    @app.post("/api/qa/check-security")
    async def qa_check_security(req: QaCheckSecurityReq):
        """Run anti-cheat Remote security audit (static + live Studio Playtest fuzzer)."""
        proj = _require_project(req.project_id)
        adapter = get_platform_adapter(proj.get("kind"))
        try:
            return await adapter.check_security(
                bridge,
                Path(proj["root"]),
                max_remotes=req.max_remotes,
                stop_after=req.stop_after,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"防外挂安全压测失败：{exc}")

    @app.post("/api/qa/check-ui")
    async def qa_check_ui(req: QaCheckUiReq):
        """Run multi-screen (Desktop / iPhone Landscape / Portrait / iPad) responsive UI audit."""
        proj = _require_project(req.project_id)
        adapter = get_platform_adapter(proj.get("kind"))
        try:
            res = await adapter.check_ui(
                bridge,
                Path(proj["root"]),
                project_id=proj["id"],
            )
            saved_snap = None
            sp = res.pop("snapshotPayload", None)
            if isinstance(sp, dict) and sp.get("image_path"):
                saved = store_db.create_snapshot(
                    snapshot_id=sp["snapshot_id"],
                    project_id=proj["id"],
                    source="ui_audit",
                    title=sp["title"],
                    image_path=sp["image_path"],
                    meta=sp.get("meta") or {},
                    regions=sp.get("regions") or [],
                )
                saved_snap = _decorate_snapshot(saved)
            return {**res, "snapshot": saved_snap}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"多屏 UI 适配体检失败：{exc}")

    # -- Open-Source Studio Companion Plugin (Human-Edit Yield / Mobile Safe-Area / Multi-Player Helper) --
    @app.get("/api/studio/companion/status")
    async def studio_companion_status(request: Request):
        port = request.url.port or 47890
        return get_companion_status(port)

    @app.post("/api/studio/companion/install")
    async def studio_companion_install(request: Request):
        port = request.url.port or 47890
        try:
            return install_companion_plugin(port)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"安装 Studio 辅助插件失败：{exc}")

    @app.post("/api/studio/companion/uninstall")
    async def studio_companion_uninstall(request: Request):
        port = request.url.port or 47890
        return uninstall_companion_plugin(port)

    @app.post("/api/studio/companion/heartbeat")
    async def studio_companion_heartbeat(req: CompanionHeartbeatReq):
        st = record_human_heartbeat(
            action=req.action,
            studio_place=req.studio_place,
            plugin_version=req.plugin_version,
            yield_enabled=req.yield_enabled,
        )
        return {"ok": True, "activity": st}

    @app.get("/api/vision/sam-status")
    async def vision_sam_status():
        return {"ok": True, **get_sam_status()}

    @app.post("/api/snapshots/{snapshot_id}/segment-point")
    async def segment_snapshot_point(snapshot_id: str, req: SegmentPointReq):
        """Instant click-to-hug contour extraction at normalized point (u, v)."""
        snap = store_db.get_snapshot(snapshot_id)
        if not snap:
            raise HTTPException(status_code=404, detail="Snapshot not found")
        sil = await asyncio.to_thread(segment_object_at_point, Path(snap["image_path"]), req.u, req.v)
        return {"ok": True, "silhouette": sil}

    @app.post("/api/snapshots/{snapshot_id}/segment-refine")
    async def segment_snapshot_refine(snapshot_id: str, req: SegmentRefineReq):
        """Interactive multi-point (+/-) SAM contour refinement; persists onto existing pick when pick_id is given."""
        snap = store_db.get_snapshot(snapshot_id)
        if not snap:
            raise HTTPException(status_code=404, detail="Snapshot not found")
        img_path = Path(snap["image_path"])
        if not img_path.is_file():
            raise HTTPException(status_code=404, detail="Snapshot image missing")

        pts: list[dict[str, Any]] = []
        for p in req.prompt_points[:24]:
            if not isinstance(p, dict):
                continue
            try:
                pts.append(
                    {
                        "u": max(0.0, min(1.0, float(p["u"]))),
                        "v": max(0.0, min(1.0, float(p["v"]))),
                        "label": 1 if int(p.get("label", 1)) > 0 else 0,
                    }
                )
            except (KeyError, TypeError, ValueError):
                continue
        if not pts and not req.box:
            raise HTTPException(status_code=400, detail="prompt_points or box is required")

        first_pos = next((p for p in pts if p["label"] == 1), pts[0] if pts else {"u": 0.5, "v": 0.5})
        sil = await asyncio.to_thread(
            segment_object_at_point,
            img_path,
            float(first_pos["u"]),
            float(first_pos["v"]),
            box=req.box,
            prompt_points=pts or None,
        )

        updated_pick = None
        if req.pick_id:
            pick = store_db.get_pick(req.pick_id)
            if pick and pick.get("snapshot_id") == snapshot_id:
                anchor = dict(pick.get("anchor") or {})
                old_sil = anchor.get("silhouette") if isinstance(anchor.get("silhouette"), dict) else {}
                new_sil = {
                    **old_sil,
                    **sil,
                    "label": old_sil.get("label") or sil.get("label") or "",
                }
                anchor["silhouette"] = new_sil
                anchor["promptPoints"] = pts
                if sil.get("box"):
                    anchor["box"] = sil["box"]
                out_dir = SNAPSHOTS_DIR / snap["project_id"] / "picks"
                annotated_path, crop_path = await asyncio.to_thread(
                    render_pick_visuals,
                    img_path,
                    float(first_pos["u"]),
                    float(first_pos["v"]),
                    sil.get("box") or req.box,
                    out_dir,
                    label=str(new_sil.get("label") or ""),
                    polygons=sil.get("polygons"),
                )
                saved = store_db.update_pick(
                    req.pick_id,
                    box=sil.get("box") or pick.get("box"),
                    annotated_path=str(annotated_path),
                    crop_path=str(crop_path),
                    anchor=anchor,
                )
                if saved:
                    updated_pick = _decorate_pick(saved)

        return {"ok": True, "silhouette": sil, "pick": updated_pick}

    @app.post("/api/snapshots/upload-image")
    @_disk_endpoint
    def upload_pasted_image(req: UploadImageReq):
        import base64, uuid

        proj = _require_project(req.project_id)
        data_url = req.data_url or ""
        # Bound both the encoded allocation and the decoded bytes (padding).
        separator = data_url.find(",", 0, 256)
        if separator < 0 or not data_url[:separator].lower().endswith(";base64"):
            raise HTTPException(status_code=400, detail="Invalid image data URL")
        if len(data_url) - separator - 1 > 4 * ((_MAX_UPLOAD_IMAGE_BYTES + 2) // 3):
            raise HTTPException(status_code=413, detail="Image exceeds upload limit")
        header, b64 = data_url.split(",", 1)
        ext = ".jpg" if "jpeg" in header or "jpg" in header else ".webp" if "webp" in header else ".png"
        try:
            raw_bytes = base64.b64decode(b64, validate=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid base64 image") from exc
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="Empty image")
        if len(raw_bytes) > _MAX_UPLOAD_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="Image exceeds upload limit")

        snap_dir = SNAPSHOTS_DIR / proj["id"]
        snap_dir.mkdir(parents=True, exist_ok=True)
        sid = f"snappaste_{uuid.uuid4().hex[:10]}"
        dst = snap_dir / f"{sid}{ext}"
        dst.write_bytes(raw_bytes)

        snap = store_db.create_snapshot(
            snapshot_id=sid,
            project_id=proj["id"],
            source="render_2d",
            title=req.title or "粘贴参考图",
            image_path=str(dst),
            meta={"sourcePath": f"clipboard/{sid}{ext}", "objects": []},
            regions=[],
        )
        pick = store_db.create_pick(
            snapshot_id=snap["id"],
            project_id=proj["id"],
            kind="render_2d",
            u=0.5,
            v=0.5,
            box=None,
            annotated_path=str(dst),
            crop_path=str(dst),
            anchor={"kind": "render_2d", "uv": [0.5, 0.5], "primary": {"hitInstance": {"name": snap["title"], "fullName": snap["title"], "className": "Image"}}},
        )
        return {"ok": True, "snapshot": _decorate_snapshot(snap), "pick": _decorate_pick(pick)}

    @app.post("/api/snapshots/import-image")
    @_disk_endpoint
    def import_project_image(req: ImportSnapshotReq):
        proj = _require_project(req.project_id)
        root = Path(proj["root"])
        src = _safe_project_path(root, req.rel_path)
        if not src.is_file():
            raise HTTPException(status_code=404, detail=f"Image not found: {req.rel_path}")
        snap_dir = SNAPSHOTS_DIR / proj["id"]
        snap_dir.mkdir(parents=True, exist_ok=True)
        import shutil, uuid

        sid = f"snapimg_{uuid.uuid4().hex[:10]}"
        dst = snap_dir / f"{sid}{src.suffix.lower() or '.png'}"
        shutil.copy2(src, dst)
        # Check optional sibling spatial meta json exported by Blender runner
        meta: dict[str, Any] = {"sourcePath": req.rel_path, "objects": []}
        sibling_meta = src.with_suffix(".meta.json")
        if sibling_meta.is_file():
            try:
                meta.update(json.loads(sibling_meta.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
        saved = store_db.create_snapshot(
            snapshot_id=sid,
            project_id=proj["id"],
            source="render_2d",
            title=req.title or src.name,
            image_path=str(dst),
            meta=meta,
            regions=[],
        )
        return {"ok": True, "snapshot": _decorate_snapshot(saved)}

    @app.post("/api/snapshots/{snapshot_id}/decompose")
    async def decompose_snapshot(snapshot_id: str, mode: str = Query(default="auto")):
        snap = store_db.get_snapshot(snapshot_id)
        if not snap:
            raise HTTPException(status_code=404, detail="Snapshot not found")
        cfg = cfg_store.load()
        meta = snap.get("meta") or {}
        img_path = Path(snap["image_path"])
        src_path = str(meta.get("sourcePath") or snap.get("title") or "")
        c_cls = classify_visual_asset(src_path, source=str(snap.get("source") or ""), title=str(snap.get("title") or ""))
        sam_ready = is_sam_ready()
        existing_engine = [
            r for r in (snap.get("regions") or [])
            if r.get("source") in ("engine_projection", "studio_raycast", "studio_ray_sam", "studio_hull_sam")
        ]

        # Scheme D Fast Local Path (0 API tokens, <0.5s):
        # Live Studio -> Adaptive 3D Raycast ID Buffer + MobileSAM edge snap
        # 2D Concept Art / 3D Renders -> MobileSAM ONNX full-image object segmentation
        use_local_sam = mode == "sam_local" or (mode == "auto" and sam_ready)
        if use_local_sam:
            if snap.get("source") == "roblox_studio" or meta.get("rayGrid") or meta.get("objects"):
                merged = await asyncio.to_thread(
                    build_hybrid_studio_regions,
                    img_path,
                    meta=meta,
                    base_regions=existing_engine,
                    include_sam_fill=True,
                )
                engine_used = "studio_ray_sam" if meta.get("rayGrid") else "mobilesam_onnx"
            else:
                merged = await asyncio.to_thread(fallback_local_regions, img_path, content_kind=c_cls["kind"])
                engine_used = "mobilesam_onnx" if sam_ready else "opencv_local"
            updated = store_db.update_snapshot_regions(snapshot_id, merged or snap.get("regions") or [])
            return {
                "ok": True,
                "vlmCount": len(merged),
                "engine": engine_used,
                "samStatus": get_sam_status(),
                "contentClass": c_cls,
                "snapshot": _decorate_snapshot(updated),
            }

        # Explicit VLM Semantic Labeling + MobileSAM pixel-hugging contour snap
        vlm_regs = await decompose_snapshot_with_vlm(
            img_path,
            meta.get("objects") or [],
            cfg["engine"],
            content_kind=c_cls["kind"],
        )
        if existing_engine:
            try:
                existing_engine = await asyncio.to_thread(
                    refine_regions_with_contours,
                    img_path,
                    existing_engine,
                    studio_objects=meta.get("objects") or [],
                    ray_grid=meta.get("rayGrid"),
                )
            except Exception:
                pass
        merged = vlm_regs + [r for r in existing_engine if not any(v.get("fullName") == r.get("fullName") for v in vlm_regs)]
        updated = store_db.update_snapshot_regions(snapshot_id, merged or snap.get("regions") or [])
        return {
            "ok": True,
            "vlmCount": len(vlm_regs),
            "engine": "vlm_sam" if sam_ready else "vlm_opencv",
            "samStatus": get_sam_status(),
            "contentClass": c_cls,
            "snapshot": _decorate_snapshot(updated),
        }

    @app.post("/api/snapshots/{snapshot_id}/pick")
    async def pick_snapshot(snapshot_id: str, req: SnapshotPickReq):
        snap = store_db.get_snapshot(snapshot_id)
        if not snap:
            raise HTTPException(status_code=404, detail="Snapshot not found")
        try:
            if snap["source"] == "roblox_studio" and (snap.get("meta") or {}).get("camera"):
                res = await ground_studio_pick(
                    bridge,
                    snap,
                    u=req.u,
                    v=req.v,
                    box=req.box,
                    radius=req.radius,
                )
                kind = "roblox_studio"
            else:
                res = await asyncio.to_thread(ground_2d_render_pick, snap, u=req.u, v=req.v, box=req.box)
                kind = snap["source"]

            saved = store_db.create_pick(
                snapshot_id=snapshot_id,
                project_id=snap["project_id"],
                kind=kind,
                u=req.u,
                v=req.v,
                box=req.box,
                annotated_path=res["annotated_path"],
                crop_path=res["crop_path"],
                anchor=res["anchor"],
            )
            return {"ok": True, "pick": _decorate_pick(saved)}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # -- 3D Model Discovery & Interactive Three.js Pick --
    @app.get("/api/models")
    @_disk_endpoint
    def list_models(project_id: str | None = None):
        proj = _require_project(project_id)
        root = Path(proj["root"])
        models: list[dict[str, Any]] = []
        for folder_name in ("assets", "docs/design"):
            base = root / folder_name
            if not base.is_dir():
                continue
            for p in sorted(base.rglob("*.glb"), key=lambda f: f.stat().st_mtime, reverse=True)[:120]:
                rel = p.relative_to(root).as_posix()
                quad = p.with_name(p.stem + "_quad.png")
                if not quad.is_file():
                    quad = p.parent / "preview.png"
                models.append(
                    {
                        "name": p.name,
                        "path": rel,
                        "group": p.parent.relative_to(root).as_posix(),
                        "bytes": p.stat().st_size,
                        "previewPath": quad.relative_to(root).as_posix() if quad.is_file() else None,
                    }
                )
        return {"project": proj, "models": models}

    @app.get("/api/models/inspect")
    @_disk_endpoint
    def inspect_model(path: str = Query(...), project_id: str | None = None):
        proj = _require_project(project_id)
        target = _safe_project_path(Path(proj["root"]), path)
        try:
            return {"ok": True, **inspect_glb_hierarchy(target)}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/models/pick")
    @_disk_endpoint
    def pick_model_3d(req: Model3DPickReq):
        proj = _require_project(req.project_id)
        try:
            res = save_threejs_model_pick(
                proj["id"],
                model_rel_path=req.model_rel_path,
                screenshot_data_url=req.screenshot_data_url,
                u=req.u,
                v=req.v,
                box=req.box,
                hit_mesh_name=req.hit_mesh_name,
                local_point=req.local_point,
                local_normal=req.local_normal,
                hit_bbox=req.hit_bbox,
                all_parts=req.all_parts,
                camera_state=req.camera_state,
            )
            snap = store_db.create_snapshot(
                snapshot_id=res["snapshot_id"],
                project_id=proj["id"],
                source="model_3d",
                title=f"3D 模型: {Path(req.model_rel_path).name} · {req.hit_mesh_name}",
                image_path=res["image_path"],
                meta={"modelPath": req.model_rel_path, "camera": req.camera_state, "parts": req.all_parts},
                regions=[],
            )
            pick = store_db.create_pick(
                snapshot_id=snap["id"],
                project_id=proj["id"],
                kind="model_3d",
                u=req.u,
                v=req.v,
                box=req.box,
                annotated_path=res["annotated_path"],
                crop_path=res["crop_path"],
                anchor=res["anchor"],
            )
            return {"ok": True, "snapshot": _decorate_snapshot(snap), "pick": _decorate_pick(pick)}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # -- Workspace Files & Builds --
    @app.get("/api/workspace/files")
    @_disk_endpoint
    def workspace_files(path: str = ".", project_id: str | None = None):
        proj = _require_project(project_id)
        root = Path(proj["root"])
        target = _safe_project_path(root, path)
        if not target.is_dir():
            raise HTTPException(status_code=400, detail="Not a directory")
        items = []
        for child in sorted(target.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower()))[:200]:
            if child.name in (".git", "node_modules", "__pycache__"):
                continue
            try:
                is_dir = child.is_dir()
                size_b = child.stat().st_size if not is_dir else 0
            except OSError:
                continue
            items.append(
                {
                    "name": child.name,
                    "path": child.relative_to(root).as_posix(),
                    "isDir": is_dir,
                    "ext": child.suffix.lower() if not is_dir else "",
                    "bytes": size_b,
                }
            )
        return {"project": proj, "cwd": target.relative_to(root).as_posix() if target != root else ".", "items": items}

    # Project files are untrusted even when served by the local UI origin.
    workspace_headers = {
        "Content-Security-Policy": (
            "sandbox; default-src 'none'; img-src 'self' data: blob:; "
            "style-src 'self' 'unsafe-inline'; media-src 'self' blob:; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
        ),
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }

    @app.get("/api/workspace/raw")
    @_disk_endpoint
    def workspace_raw(path: str = Query(...), project_id: str | None = None):
        proj = _require_project(project_id)
        try:
            target = _safe_project_path(Path(proj["root"]), path)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        if not target.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        _audio_mimes = {
            ".wav": "audio/wav",
            ".mp3": "audio/mpeg",
            ".ogg": "audio/ogg",
        }
        media_type = _audio_mimes.get(target.suffix.lower())
        return FileResponse(str(target), media_type=media_type, headers=workspace_headers)

    @app.get("/api/workspace/read")
    async def workspace_read(path: str = Query(...), project_id: str | None = None):
        proj = _require_project(project_id)
        try:
            target = _safe_project_path(Path(proj["root"]), path)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        if not target.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        max_bytes = 220_000

        def _read_bounded() -> tuple[int, bool, str]:
            total_size = target.stat().st_size
            with target.open("rb") as fh:
                chunk = fh.read(max_bytes + 1)
            return total_size, len(chunk) > max_bytes, chunk[:max_bytes].decode("utf-8-sig", errors="replace")

        total_size, truncated, text = await asyncio.to_thread(_read_bounded)
        return {
            "path": target.relative_to(Path(proj["root"])).as_posix(),
            "name": target.name,
            "ext": target.suffix.lower(),
            "bytes": total_size,
            "lines": text.count("\n") + 1,
            "truncated": truncated,
            "content": text,
        }

    @app.get("/api/workspace/search")
    @_disk_endpoint
    def workspace_search(q: str = "", project_id: str | None = None, limit: int = Query(default=40, ge=1, le=120)):
        proj = _require_project(project_id)
        root = Path(proj["root"])
        root_resolved = root.resolve()
        needle = q.strip().lower()
        results: list[dict[str, Any]] = []
        skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "dist", "build", ".genex-cache"}
        stack: list[Path] = [root]
        scanned = 0
        while stack and len(results) < limit and scanned < 2500:
            cur = stack.pop(0)
            try:
                entries = sorted(cur.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower()))
            except OSError:
                continue
            for entry in entries:
                scanned += 1
                if entry.name in skip_dirs or entry.name.startswith("."):
                    continue
                if entry.is_symlink():
                    continue
                try:
                    resolved = entry.resolve()
                    if resolved != root_resolved and root_resolved not in resolved.parents:
                        continue
                except OSError:
                    continue
                if entry.is_dir():
                    stack.append(entry)
                elif entry.is_file():
                    rel = entry.relative_to(root).as_posix()
                    if not needle or needle in rel.lower():
                        try:
                            size_b = entry.stat().st_size
                        except OSError:
                            continue
                        results.append(
                            {
                                "name": entry.name,
                                "path": rel,
                                "ext": entry.suffix.lower(),
                                "bytes": size_b,
                            }
                        )
                        if len(results) >= limit:
                            break
        return {"items": results}

    @app.get("/api/workspace/site/{project_id}/{rel_path:path}")
    @_disk_endpoint
    def workspace_site_file(project_id: str, rel_path: str):
        proj = _require_project(project_id)
        try:
            target = _safe_project_path(Path(proj["root"]), rel_path)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        if not target.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        return FileResponse(str(target), headers=workspace_headers)

    @app.get("/api/workspace/thumb")
    async def workspace_thumb(path: str = Query(...), project_id: str | None = None, w: int = Query(default=420, ge=80, le=960)):
        import hashlib
        from PIL import Image as PilImage

        proj = _require_project(project_id)
        try:
            target = _safe_project_path(Path(proj["root"]), path)
        except PermissionError as exc:
            # Also permit thumbnails of local snapshots & live progress frames under APP_DATA_DIR
            cand = Path(path).resolve()
            snaps_base = SNAPSHOTS_DIR.resolve()
            prog_base = PROGRESS_FRAMES_DIR.resolve()
            if snaps_base in cand.parents or prog_base in cand.parents:
                target = cand
            else:
                raise HTTPException(status_code=403, detail=str(exc))
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Image not found")
        ext = target.suffix.lower()
        if ext == ".svg":
            return FileResponse(str(target), headers=workspace_headers)
        if ext == ".gif":
            return FileResponse(str(target), media_type="image/gif", headers=workspace_headers)
        if ext not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
            raise HTTPException(status_code=400, detail="Not an image")

        st = target.stat()
        cache_dir = SNAPSHOTS_DIR.parent / "thumbcache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        key = hashlib.md5(f"{target}:{st.st_mtime_ns}:{st.st_size}:{w}".encode("utf-8")).hexdigest()
        cached = cache_dir / f"{key}.webp"
        if not cached.is_file():
            def _make_thumb() -> str:
                with PilImage.open(target) as im:
                    if getattr(im, "is_animated", False):
                        return "animated"
                    im.thumbnail((w, w))
                    tmp = cached.with_name(f"{cached.stem}.{uuid.uuid4().hex[:6]}.tmp")
                    im.save(tmp, format="WEBP", quality=80)
                    tmp.replace(cached)
                return "cached"

            try:
                status_t = await asyncio.to_thread(_make_thumb)
                if status_t == "animated":
                    return FileResponse(str(target), media_type=f"image/{ext.lstrip('.')}", headers=workspace_headers)
            except Exception:
                return FileResponse(str(target), headers=workspace_headers)
        return FileResponse(str(cached), media_type="image/webp", headers=workspace_headers)

    # -- Genex / Gemini-Bridge 1:1 Design (250) + Assets (480) + Board Sync --
    def _attach_3d_previews(items: list[dict[str, Any]], image_paths: set[str], root_prefix: str) -> list[dict[str, Any]]:
        for entry in items:
            if entry["ext"] in {".glb", ".gltf", ".fbx", ".obj", ".blend"}:
                rel_posix = entry["path"]
                rel_sub = rel_posix[len(root_prefix) + 1 :] if rel_posix.startswith(root_prefix + "/") else rel_posix
                parent_rel = Path(rel_sub).parent.as_posix()
                prefix = f"{root_prefix}/{parent_rel}" if parent_rel != "." else root_prefix
                stem = Path(rel_sub).stem
                base = stem[:-8] if stem.endswith("_preview") else stem
                for cand in (
                    f"{prefix}/{base}_quad.png",
                    f"{prefix}/{base}_quad.webp",
                    f"{prefix}/{base}_cycles.png",
                    f"{prefix}/{base}_preview.png",
                    f"{prefix}/{stem}_preview.png",
                    f"{prefix}/{base}.png",
                    f"{prefix}/{stem}.png",
                    f"{prefix}/preview.png",
                ):
                    if cand in image_paths:
                        entry["previewImage"] = cand
                        break
        return items

    @app.get("/api/genex/state")
    def genex_state(project_id: str | None = None):
        proj = _require_project(project_id)
        root = Path(proj["root"])

        design_exts = {".html", ".htm", ".png", ".jpg", ".jpeg", ".webp", ".glb", ".gltf", ".svg", ".md"}
        # 1. Design items (all subfolder depths, newest first, generous 2000 cap so older concept art is never cut off)
        design_items: list[dict[str, Any]] = []
        design_root = root / "docs" / "design"
        if design_root.is_dir():
            img_paths: set[str] = set()
            raw_design: list[tuple[float, dict[str, Any]]] = []
            for p in design_root.rglob("*"):
                if not p.is_file() or p.name.startswith("."):
                    continue
                rel = p.relative_to(design_root)
                if any(part.startswith(".") for part in rel.parts):
                    continue
                ext = p.suffix.lower()
                if ext not in design_exts:
                    continue
                rel_posix = f"docs/design/{rel.as_posix()}"
                if ext in {".png", ".jpg", ".jpeg", ".webp"}:
                    img_paths.add(rel_posix)
                group = "/".join(rel.parts[:-1]) if len(rel.parts) > 1 else "root"
                try:
                    st = p.stat()
                except OSError:
                    continue
                raw_design.append(
                    (
                        st.st_mtime,
                        {
                            "path": rel_posix,
                            "name": p.name,
                            "group": group,
                            "ext": ext,
                            "bytes": st.st_size,
                            "mtime": int(st.st_mtime),
                            "contentClass": classify_visual_asset(rel_posix, title=p.name),
                        },
                    )
                )
            raw_design.sort(key=lambda x: x[0], reverse=True)
            design_items = _attach_3d_previews([d for _, d in raw_design[:2000]], img_paths, "docs/design")

        # 2. File cards and editor handles have different access paths.
        asset_items = canvas_files(root)
        creations = []
        pid = str(proj["id"])
        if pid == _active_workbench_project_id():
            creations = asset_workbench.canvas_entries(pid) + vfx_workbench.canvas_entries(pid)
            creations.sort(key=lambda item: item.get("date") or "", reverse=True)
            by_path = {f["path"]: f for f in asset_items}
            standalone = []
            for creation in creations:
                path = creation.pop("modelPath", None)
                card = by_path.get(path) if isinstance(path, str) else None
                if card and card["ext"] == ".glb" and "creation" not in card:
                    card["creation"] = creation
                    card["name"] = creation["name"]
                else:
                    standalone.append(creation)
            creations = standalone[:2000]

        # 3. Board state (.genex-board.json)
        board: dict[str, Any] = {"v": 1, "places": {}, "picks": {}, "asset_picks": {}, "notes": [], "stickies": [], "choices": []}
        board_path = design_root / ".genex-board.json"
        if board_path.is_file():
            try:
                loaded = json.loads(board_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    board.update(loaded)
            except (OSError, ValueError):
                pass
        if not isinstance(board.get("stickies"), list):
            board["stickies"] = []

        # 4. Builds & proofs
        builds: dict[str, Any] = {"summary": "", "updatedAt": "", "steps": []}
        builds_path = design_root / ".genex-builds.json"
        if builds_path.is_file():
            try:
                raw_b = json.loads(builds_path.read_text(encoding="utf-8"))
                if isinstance(raw_b, dict):
                    builds["summary"] = str(raw_b.get("summary") or "")
                    builds["updatedAt"] = str(raw_b.get("updatedAt") or "")
                    builds["steps"] = raw_b.get("steps") or []
            except (OSError, ValueError):
                pass

        found_proofs: list[tuple[float, dict[str, str]]] = []
        for base in (root / "docs" / "proof", root / ".genex" / "proof"):
            if not base.is_dir():
                continue
            for img in base.rglob("*"):
                if img.is_file() and img.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} and not img.name.startswith("_debug"):
                    try:
                        mt = img.stat().st_mtime
                    except OSError:
                        continue
                    found_proofs.append((mt, {"name": img.name, "path": img.relative_to(root).as_posix()}))
        found_proofs.sort(key=lambda x: x[0], reverse=True)
        proofs = [item for _, item in found_proofs[:24]]

        return {
            "project": proj,
            "board": board,
            "builds": builds,
            "designItems": design_items,
            "assetItems": asset_items,
            "creations": creations,
            "proofs": proofs,
        }

    _board_lock = threading.RLock()

    @app.patch("/api/genex/board")
    async def genex_board_patch(req: GenexBoardPatchReq):
        proj = _require_project(req.project_id)
        root = Path(proj["root"])
        board_path = _safe_project_path(root, "docs/design/.genex-board.json")

        def _patch_sync() -> dict[str, Any]:
            with _board_lock:
                board_path.parent.mkdir(parents=True, exist_ok=True)
                data: dict[str, Any] = {"v": 1, "places": {}, "picks": {}, "asset_picks": {}, "notes": [], "stickies": [], "choices": []}
                if board_path.is_file():
                    try:
                        loaded = json.loads(board_path.read_text(encoding="utf-8-sig"))
                        if isinstance(loaded, dict):
                            data.update(loaded)
                    except (OSError, ValueError):
                        pass
                if not isinstance(data.get("stickies"), list):
                    data["stickies"] = []

                if req.path and req.pick in {"use", "cut", "clear"}:
                    bucket = "asset_picks" if req.kind == "asset" else "picks"
                    picks = data.setdefault(bucket, {})
                    if req.pick == "clear":
                        picks.pop(req.path, None)
                    else:
                        picks[req.path] = {"pick": req.pick, "told": False}

                if req.path and isinstance(req.place, dict):
                    data.setdefault("places", {})[req.path] = {
                        "x": int(round(float(req.place.get("x", 0)))),
                        "y": int(round(float(req.place.get("y", 0)))),
                    }

                if isinstance(req.places, dict):
                    places = data.setdefault("places", {})
                    for k, v in req.places.items():
                        if isinstance(k, str) and isinstance(v, dict):
                            places[k] = {"x": int(round(float(v.get("x", 0)))), "y": int(round(float(v.get("y", 0))))}

                if isinstance(req.sticky, dict) and isinstance(req.sticky.get("id"), str):
                    sid = req.sticky["id"]
                    stickies = [s for s in data["stickies"] if isinstance(s, dict) and s.get("id") != sid]
                    stickies.append(
                        {
                            "id": sid,
                            "x": int(round(float(req.sticky.get("x", 40)))),
                            "y": int(round(float(req.sticky.get("y", 40)))),
                            "text": str(req.sticky.get("text", ""))[:500],
                            "tone": str(req.sticky.get("tone") or "yellow"),
                            "told": False,
                        }
                    )
                    data["stickies"] = stickies

                if req.deleteStickyId:
                    data["stickies"] = [s for s in data["stickies"] if isinstance(s, dict) and s.get("id") != req.deleteStickyId]

                if req.markTold:
                    for bucket in ("picks", "asset_picks"):
                        for entry in (data.get(bucket) or {}).values():
                            if isinstance(entry, dict):
                                entry["told"] = True
                    for st in data["stickies"]:
                        if isinstance(st, dict):
                            st["told"] = True

                if req.note and req.note.strip():
                    data.setdefault("notes", []).append(req.note.strip())

                tmp = board_path.with_name(f"{board_path.name}.{uuid.uuid4().hex[:6]}.tmp")
                tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                tmp.replace(board_path)
                return data

        data = await asyncio.to_thread(_patch_sync)
        return {"ok": True, "board": data}

    @app.patch("/api/genex/builds/step")
    async def genex_build_step(req: GenexBuildStepReq):
        proj = _require_project(req.project_id)
        try:
            res = update_build_step(Path(proj["root"]), step_id=req.step_id, status=req.status)
            return {"ok": True, "builds": res["builds"]}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/builds")
    @_disk_endpoint
    def workspace_builds(project_id: str | None = None):
        proj = _require_project(project_id)
        root = Path(proj["root"])
        raw = load_builds(root)
        steps: list[dict[str, Any]] = list(raw.get("steps") or [])
        summary = str(raw.get("summary") or "")
        updated_at = str(raw.get("updatedAt") or "")
        boards = []
        ddir = root / "docs" / "design"
        if ddir.is_dir():
            html_entries: list[tuple[float, Path]] = []
            for html in ddir.rglob("*.html"):
                try:
                    if html.is_file():
                        html_entries.append((html.stat().st_mtime, html))
                except OSError:
                    continue
            html_entries.sort(key=lambda item: item[0], reverse=True)
            for _, html in html_entries:
                rel = html.relative_to(root).as_posix()
                boards.append(
                    {
                        "name": html.name,
                        "path": rel,
                        "url": f"/api/workspace/site/{quote(proj['id'], safe='')}/{quote(rel, safe='/')}",
                    }
                )
                if len(boards) >= 24:
                    break
        proofs = []
        pdir = root / "docs" / "proof"
        if pdir.is_dir():
            proof_entries: list[tuple[float, Path]] = []
            for img in pdir.rglob("*"):
                try:
                    if img.is_file() and img.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and not img.name.startswith("_debug"):
                        proof_entries.append((img.stat().st_mtime, img))
                except OSError:
                    continue
            proof_entries.sort(key=lambda item: item[0], reverse=True)
            for _, img in proof_entries[:28]:
                proofs.append({"name": img.name, "path": img.relative_to(root).as_posix()})
        return {
            "project": proj,
            "summary": summary,
            "updatedAt": updated_at,
            "steps": steps,
            "boards": boards,
            "proofs": proofs,
        }

    @app.post("/api/builds/plan")
    async def builds_plan_upsert(req: BuildPlanReq):
        proj = _require_project(req.project_id)
        try:
            return upsert_feature_plan(
                Path(proj["root"]),
                goal=req.goal,
                summary=req.summary,
                steps=req.steps,
                mode=req.mode,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/builds/step")
    async def builds_step_upsert(req: BuildStepUpsertReq):
        proj = _require_project(req.project_id)
        try:
            return update_build_step(
                Path(proj["root"]),
                step_id=req.step_id,
                status=req.status,
                title=req.title,
                note=req.note,
                proof_path=req.proof_path,
                summary=req.summary,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.delete("/api/builds/step/{step_id}")
    async def builds_step_delete(step_id: str, project_id: str | None = None):
        proj = _require_project(project_id)
        return delete_build_step(Path(proj["root"]), step_id)

    @app.get("/api/builds/next")
    async def builds_next(project_id: str | None = None):
        proj = _require_project(project_id)
        root = Path(proj["root"])
        data = load_builds(root)
        nxt = get_next_resumable_step(root)
        return {
            "ok": True,
            "nextStep": nxt,
            "stats": builds_stats(data),
            "summary": data.get("summary") or "",
        }

    # -- AI-Native Studio Primitives (Spatial Graph, Atomic Batch Patch, Quantitative Evidence) --
    @app.post("/api/studio/scene-graph")
    async def api_studio_scene_graph(req: SceneGraphReq):
        try:
            return await export_scene_spatial_graph(
                bridge,
                focus_center=req.focus_center,
                focus_radius=req.focus_radius,
                max_objects=req.max_objects,
                grid_n=req.grid_n,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @app.post("/api/studio/scene-patch")
    async def api_studio_scene_patch(req: ScenePatchReq):
        try:
            return await apply_declarative_scene_patch(bridge, req.patch)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/studio/evidence")
    async def api_studio_evidence(req: EvidencePacketReq):
        proj = _require_project(req.project_id)
        root = Path(proj["root"])
        actual_img: Path | None = None
        if req.snapshot_id:
            snap = store_db.get_snapshot(req.snapshot_id)
            if snap and snap.get("image_path"):
                cand = Path(snap["image_path"])
                if cand.is_file():
                    actual_img = cand
        else:
            snaps = store_db.list_snapshots(proj["id"], limit=1)
            if snaps and snaps[0].get("image_path"):
                cand = Path(snaps[0]["image_path"])
                if cand.is_file():
                    actual_img = cand
        director = cfg_store.get_map_director(proj["id"])
        ref_img: Path | None = None
        if director.get("referenceImagePath"):
            try:
                cand_ref = _safe_project_path(root, str(director["referenceImagePath"]))
                if cand_ref.is_file():
                    ref_img = cand_ref
            except Exception:
                pass
        return await build_ai_evidence_packet(
            bridge,
            actual_image=actual_img,
            reference_image=ref_img,
            run_studio_assertions=req.run_studio_assertions,
        )

    # -------------------------------------------------------------------------
    # Quick-Peek & Live Tuning Workbench API (Configs / Lighting / 3D / UI / Live Frame)
    # -------------------------------------------------------------------------
    async def _capture_ephemeral_quick_frame(studio_id: str | None = None, max_width: int = 960) -> dict[str, Any]:
        QUICK_FRAMES_DIR.mkdir(parents=True, exist_ok=True)
        tmp_png = QUICK_FRAMES_DIR / f"qf_{uuid.uuid4().hex[:10]}.png"
        try:
            await bridge.capture_image(tmp_png, studio_id=studio_id)
            data_url, w, h = await asyncio.to_thread(compress_quick_frame_to_data_url, tmp_png, max_width, 82)
            return {"ok": True, "dataUrl": data_url, "width": w, "height": h, "capturedAt": time.time()}
        finally:
            try:
                if tmp_png.is_file():
                    tmp_png.unlink()
            except Exception:
                pass

    @app.get("/api/tuning/overview")
    async def api_tuning_overview(project_id: str | None = None):
        proj = _require_project(project_id)
        root = Path(proj["root"])
        configs = await asyncio.to_thread(scan_project_configs, root)
        snaps = store_db.list_snapshots(proj["id"], limit=40)
        showcase = await asyncio.to_thread(collect_showcase_media, root, snaps)
        for item in showcase:
            if item.get("relPath"):
                item["url"] = f"/api/workspace/raw?project_id={proj['id']}&path={item['relPath']}"
        return {
            "ok": True,
            "projectId": proj["id"],
            "configs": configs,
            "timePresets": [
                {"id": k, "label": v["label"], "clockTime": v["clockTime"]}
                for k, v in TIME_OF_DAY_PRESETS.items()
            ],
            "showcaseMedia": showcase,
        }

    @app.post("/api/tuning/config/apply")
    async def api_tuning_config_apply(payload: dict[str, Any]):
        proj = _require_project(payload.get("project_id"))
        root = Path(proj["root"])
        rel_path = str(payload.get("file") or "").strip()
        key = str(payload.get("key") or "").strip()
        line_no = int(payload.get("line") or 0)
        param_type = str(payload.get("type") or "number")
        value = payload.get("value")
        sync_studio = bool(payload.get("sync_studio", True))
        if not rel_path or not key or line_no <= 0:
            raise HTTPException(status_code=400, detail="Missing file, key, or line")
        try:
            res = await asyncio.to_thread(
                patch_luau_config_param, root, rel_path, line_no, key, value, param_type
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        studio_synced = False
        if sync_studio:
            try:
                config_name = str(payload.get("configName") or Path(rel_path).stem)
                luau = build_live_tuning_attr_luau(config_name, key, res["newValue"], param_type)
                await bridge.execute_luau(luau, timeout=8)
                studio_synced = True
            except Exception:
                studio_synced = False
        res["studioSynced"] = studio_synced
        return res

    @app.get("/api/tuning/studio/lighting")
    async def api_tuning_read_lighting():
        try:
            res = await bridge.execute_luau(READ_LIGHTING_LUAU, timeout=15)
            return res if isinstance(res, dict) else {"ok": False, "error": "Invalid lighting response"}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/tuning/studio/lighting")
    async def api_tuning_apply_lighting(payload: dict[str, Any]):
        preset = str(payload.get("preset") or "").strip()
        patch = dict(TIME_OF_DAY_PRESETS.get(preset, {})) if preset else {}
        if isinstance(payload.get("patch"), dict):
            patch.update(payload["patch"])
        patch.pop("label", None)
        if not patch:
            raise HTTPException(status_code=400, detail="No lighting fields to apply")
        try:
            await bridge.execute_luau(build_apply_lighting_luau(patch), timeout=15)
            cur = await bridge.execute_luau(READ_LIGHTING_LUAU, timeout=15)
            out: dict[str, Any] = {"ok": True, "lighting": cur}
            if bool(payload.get("capture_frame", False)):
                out["frame"] = await _capture_ephemeral_quick_frame()
            return out
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/tuning/studio/objects")
    async def api_tuning_list_objects(q: str = "", target_path: str = "", limit: int = 36):
        try:
            res = await bridge.execute_luau(
                build_list_studio_objects_luau(query=q, target_path=target_path, limit=limit),
                timeout=15,
            )
            return res if isinstance(res, dict) else {"ok": False, "objects": []}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/tuning/studio/object/apply")
    async def api_tuning_apply_object(payload: dict[str, Any]):
        target_path = str(payload.get("target_path") or "").strip()
        patch = payload.get("patch") if isinstance(payload.get("patch"), dict) else {}
        if not target_path:
            raise HTTPException(status_code=400, detail="Missing target_path")
        try:
            res = await bridge.execute_luau(build_apply_studio_object_luau(target_path, patch), timeout=15)
            if isinstance(res, dict) and not res.get("ok", True):
                raise RuntimeError(str(res.get("error") or "Apply failed"))
            refreshed = await bridge.execute_luau(
                build_list_studio_objects_luau(target_path=target_path, limit=6),
                timeout=15,
            )
            out: dict[str, Any] = {
                "ok": True,
                "object": (refreshed or {}).get("focused") if isinstance(refreshed, dict) else None,
            }
            if bool(payload.get("capture_frame", False)):
                out["frame"] = await _capture_ephemeral_quick_frame()
            return out
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/tuning/studio/ui")
    async def api_tuning_read_ui():
        try:
            res = await bridge.execute_luau(READ_STUDIO_UI_LUAU, timeout=15)
            return res if isinstance(res, dict) else {"ok": False, "screenGuis": []}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/tuning/studio/ui/apply")
    async def api_tuning_apply_ui(payload: dict[str, Any]):
        gui_name = str(payload.get("name") or "").strip()
        patch = payload.get("patch") if isinstance(payload.get("patch"), dict) else {}
        if not gui_name:
            raise HTTPException(status_code=400, detail="Missing ScreenGui name")
        try:
            res = await bridge.execute_luau(build_apply_studio_ui_luau(gui_name, patch), timeout=15)
            if isinstance(res, dict) and not res.get("ok", True):
                raise RuntimeError(str(res.get("error") or "UI apply failed"))
            refreshed = await bridge.execute_luau(READ_STUDIO_UI_LUAU, timeout=15)
            out: dict[str, Any] = {
                "ok": True,
                "screenGuis": (refreshed or {}).get("screenGuis", []) if isinstance(refreshed, dict) else [],
            }
            if bool(payload.get("capture_frame", False)):
                out["frame"] = await _capture_ephemeral_quick_frame()
            return out
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/tuning/studio/quick-frame")
    async def api_tuning_quick_frame(payload: dict[str, Any] | None = None):
        max_w = int((payload or {}).get("max_width") or 960)
        try:
            return await _capture_ephemeral_quick_frame(max_width=max(480, min(1440, max_w)))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/tuning/progress-frame/{project_id}/{filename}")
    async def api_tuning_progress_frame(project_id: str, filename: str):
        p = get_progress_frame_path(project_id, filename)
        if not p:
            raise HTTPException(status_code=404, detail="Progress frame not found")
        mt = "image/webp" if p.suffix.lower() == ".webp" else ("image/gif" if p.suffix.lower() == ".gif" else "image/jpeg")
        return FileResponse(str(p), media_type=mt, headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/api/tuning/evolutions")
    async def api_tuning_evolutions(project_id: str | None = None, limit: int = 12):
        proj = _require_project(project_id)
        evos = await asyncio.to_thread(list_evolutions, proj["id"], max(1, min(30, limit)))
        return {"ok": True, "projectId": proj["id"], "evolutions": evos}

    # -- Built-In MCP Gateway & Gemini Web Native Sync --
    @app.websocket("/ws/events")
    async def ws_global_events(websocket: WebSocket):
        ok, reason = validate_ws_connection(websocket, server_port=_ws_server_port(websocket))
        if not ok:
            await websocket.close(code=1008, reason=reason)
            return
        await websocket.accept()
        event_subscribers.add(websocket)
        try:
            await websocket.send_json({"type": "mcp_gateway_status", "gateway": mcp_gateway.status()})
            await websocket.send_json({"type": "voice_status", "voice": voice_adapter.status()})
            await websocket.send_json({"type": "voice_live_status", "live": voice_realtime.status()})
            while True:
                msg = await websocket.receive_text()
                if msg == "ping":
                    await websocket.send_text("pong")
        except (WebSocketDisconnect, Exception):
            pass
        finally:
            event_subscribers.discard(websocket)

    # -- AI-Native Voice Control Port (HTTP + Bidirectional WS + Mutual Exclusion) --
    @app.get("/api/voice-agent/status")
    async def api_voice_agent_status(request: Request):
        http_base = str(request.base_url).rstrip("/")
        return {
            "ok": True,
            **voice_adapter.status(),
            "adapterKit": voice_adapter.build_adapter_kit(http_base=http_base),
        }

    @app.post("/api/voice-agent/onboarding-state")
    async def api_voice_agent_onboarding_state(request: Request):
        body = await request.json()
        return {"ok": True, "onboarding": voice_adapter.update_onboarding_state(body if isinstance(body, dict) else {})}

    @app.get("/api/voice-agent/handoff-context")
    async def api_voice_agent_handoff_context(for_agent: str = "external"):
        return voice_adapter.build_handoff_packet(for_agent=for_agent)

    @app.post("/api/voice-agent/policy")
    async def api_voice_agent_policy(payload: dict[str, Any]):
        pol = str(payload.get("policy") or "").strip()
        try:
            st = await voice_adapter.set_policy(pol)
            return {"ok": True, **st}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/voice-agent/call/{tool_name}")
    async def api_voice_agent_call(tool_name: str, request: Request, payload: dict[str, Any] | None = None):
        body = payload or {}
        cname = str(request.headers.get("x-gamecraft-voice-client") or body.get("client_name") or "Voice HTTP").strip()
        res = await voice_adapter.call_tool(tool_name, body, client_name=cname, transport="http")
        res.pop("_mcpImageBase64", None)
        res.pop("_mcpImageMime", None)
        return res

    @app.post("/api/voice-agent/proposals/{proposal_id}/respond")
    async def api_voice_proposal_respond(proposal_id: str, payload: dict[str, Any]):
        action = str(payload.get("action") or "preview").strip()
        choice = str(payload.get("choice") or "").strip()
        tweaks = str(payload.get("tweaks") or "").strip()
        try:
            return await voice_adapter.handle_ui_proposal_action(
                proposal_id=proposal_id,
                action=action,
                choice=choice,
                tweaks=tweaks,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Proposal not found")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/voice-agent/approvals/{approval_id}/resolve")
    async def api_voice_approval_resolve(approval_id: str, payload: dict[str, Any] | None = None):
        approved = bool((payload or {}).get("approved", True))
        return await voice_adapter.resolve_approval(approval_id=approval_id, approved=approved, via="ui")

    @app.post("/api/voice-agent/human-actions/{action_id}/complete")
    async def api_voice_human_action_complete(action_id: str, payload: dict[str, Any] | None = None):
        try:
            act = await voice_adapter.complete_human_action(action_id, payload or {})
            return {"ok": True, "humanAction": act}
        except KeyError:
            raise HTTPException(status_code=404, detail="Human action not found")

    @app.post("/api/voice-agent/disconnect")
    async def api_voice_agent_disconnect(payload: dict[str, Any] | None = None):
        cid = str((payload or {}).get("clientId") or "").strip()
        st = await voice_adapter.disconnect_client(cid)
        return {"ok": True, **st}

    @app.post("/api/voice-live/prepare")
    async def api_voice_live_prepare():
        # Local only. Never trigger a download or a cloud request during warm-up.
        return {"ok": await asyncio.to_thread(voice_realtime._ensure_sensevoice) is not None}

    @app.post("/api/voice-live/wake-probe")
    async def api_voice_live_wake_probe(request: Request):
        pcm = await request.body()
        return await voice_realtime.probe_wake_pcm(pcm)

    @app.post("/api/voice-live/onboarding-listen")
    async def api_voice_live_onboarding_listen(request: Request, phase: str = "pick_name", expected_name: str = ""):
        pcm = await request.body()
        return await voice_realtime.onboarding_listen_pcm(pcm, phase=phase, expected_name=expected_name)

    @app.post("/api/voice-live/tts")
    async def api_voice_live_tts(payload: dict[str, Any]):
        body = payload or {}
        text = str(body.get("text") or "").strip()
        if not text:
            return {"ok": False, "error": "empty_text", "data": ""}
        voice = str(body.get("voice") or "").strip() or None
        raw_max = body.get("maxChars")
        try:
            max_chars = int(raw_max) if raw_max is not None else 220
        except (TypeError, ValueError):
            max_chars = 220
        max_chars = max(1, min(280, max_chars))
        return await voice_realtime.synthesize_tts_preview(text, voice=voice, max_chars=max_chars)

    @app.post("/api/system/open-mic-settings")
    @_disk_endpoint
    def api_system_open_mic_settings():
        try:
            if sys.platform == "win32":
                os.startfile("ms-settings:privacy-microphone")
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"])
            else:
                return {"ok": False, "detail": "Unsupported OS"}
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "detail": str(exc)}

    @app.get("/api/voice-agent/media/{filename}")
    async def api_voice_agent_media(filename: str):
        safe_name = Path(filename).name
        if not safe_name or safe_name != filename or ".." in safe_name:
            raise HTTPException(status_code=400, detail="Invalid filename")
        target = SNAPSHOTS_DIR / "voice_proposals" / safe_name
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Media not found")
        return FileResponse(target)

    @app.websocket("/ws/voice-agent")
    async def ws_voice_agent(websocket: WebSocket):
        ok, reason = validate_ws_connection(websocket, server_port=_ws_server_port(websocket))
        if not ok:
            await websocket.close(code=1008, reason=reason)
            return
        await websocket.accept()
        client_name = str(websocket.query_params.get("client") or "Voice WS").strip()[:40]
        cid = voice_adapter.register_ws(websocket, client_name=client_name)
        await _broadcast_event({"type": "voice_status", "voice": voice_adapter.status()})
        try:
            await websocket.send_json({"type": "hello", "clientId": cid, "status": voice_adapter.status()})
            while True:
                raw = await websocket.receive_json()
                if not isinstance(raw, dict):
                    continue
                mtype = str(raw.get("type") or "").strip().lower()
                req_id = raw.get("id")
                if mtype == "ping":
                    voice_adapter.touch_client(client_name=client_name, transport="ws", client_id=cid, ws_connected=True)
                    await websocket.send_json({"type": "pong", "id": req_id, "cursor": voice_adapter._event_cursor})
                elif mtype == "barge_in_stop":
                    res = await voice_adapter.call_tool(
                        "gamecraft_voice_steer_or_stop",
                        {"action": "stop"},
                        client_name=client_name,
                        transport="ws",
                        client_id=cid,
                    )
                    await websocket.send_json({"type": "result", "id": req_id, "result": res})
                elif mtype == "call":
                    tname = str(raw.get("tool") or "").strip()
                    targs = raw.get("args") if isinstance(raw.get("args"), dict) else {}
                    res = await voice_adapter.call_tool(
                        tname,
                        targs,
                        client_name=client_name,
                        transport="ws",
                        client_id=cid,
                    )
                    res.pop("_mcpImageBase64", None)
                    res.pop("_mcpImageMime", None)
                    await websocket.send_json({"type": "result", "id": req_id, "result": res})
        except (WebSocketDisconnect, Exception):
            pass
        finally:
            await voice_adapter.unregister_ws(websocket, cid)

    # -- Built-In Native Dual-Engine Realtime Voice (Local Zero-Mode + Cloud Gemini Live) --
    @app.get("/api/voice-live/status")
    async def api_voice_live_status():
        return {"ok": True, **voice_realtime.status()}

    @app.get("/api/voice-live/transcript")
    async def api_voice_live_transcript(limit: int = 80):
        from .engines.voice_realtime import VOICE_TRANSCRIPT_LOG_PATH
        entries = await voice_realtime.get_recent_transcript_log_async(limit=limit)
        return {"ok": True, "path": str(VOICE_TRANSCRIPT_LOG_PATH), "entries": entries}

    @app.post("/api/voice-live/config")
    async def api_voice_live_config(payload: dict[str, Any]):
        st = await voice_realtime.update_settings(payload or {})
        return {"ok": True, **st}

    @app.post("/api/voice-live/models/download")
    async def api_voice_live_download_models():
        ms = await voice_realtime.start_model_download()
        return {"ok": True, "models": ms}

    @app.post("/api/voice-live/voiceprint/enroll")
    async def api_voice_live_enroll_voiceprint(request: Request):
        raw = await request.body()
        if not raw:
            raise HTTPException(status_code=400, detail="Empty audio payload")
        # Support either raw PCM16 bytes or JSON { pcmBase64 }
        ct = (request.headers.get("content-type") or "").lower()
        if "application/json" in ct:
            try:
                body = json.loads(raw.decode("utf-8"))
                pcm = base64.b64decode(body["pcmBase64"], validate=True)
            except (KeyError, TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail="声纹音频格式不正确，请重新录入。") from exc
        else:
            pcm = raw
        if not pcm or len(pcm) % 2:
            raise HTTPException(status_code=400, detail="声纹音频不完整，请重新录入。")
        return await voice_realtime.enroll_owner_voiceprint(pcm)

    @app.delete("/api/voice-live/voiceprint")
    async def api_voice_live_clear_voiceprint():
        return await voice_realtime.clear_owner_voiceprint()

    @app.post("/api/voice-live/suggestion/{suggestion_id}/accept")
    async def api_voice_live_accept_suggestion(suggestion_id: str):
        return await voice_realtime.accept_active_suggestion(suggestion_id)

    @app.post("/api/voice-live/simulate")
    @app.post("/api/voice-live/utterance")
    async def api_voice_live_simulate(payload: dict[str, Any]):
        """Simulate a spoken turn (owner or bystander) through the real Zero-Mode Decision-2 Gate."""
        return await voice_realtime.process_local_utterance(
            text=str(payload.get("text") or ""),
            speaker=str(payload.get("speaker") or "owner"),
            similarity=float(payload.get("similarity", 1.0)),
            emotion=str(payload.get("emotion") or "NEUTRAL"),
            force_addressed=bool(payload.get("forceAddressed", False)),
        )

    @app.websocket("/ws/voice-live")
    async def ws_voice_live(websocket: WebSocket):
        ok, reason = validate_ws_connection(websocket, server_port=_ws_server_port(websocket))
        if not ok:
            await websocket.close(code=1008, reason=reason)
            return
        await voice_realtime.handle_live_websocket(websocket)

    async def _safe_studio_call(coro):
        try:
            return await coro
        except Exception as exc:
            return {"ok": False, "error": "studio_disconnected", "detail": str(exc)}

    async def _safe_list_studios():
        try:
            return await bridge.list_studios(poll_attempts=1, poll_delay=0.06)
        except Exception:
            return []

    inspector = EntityInspector(bridge, lambda: (_require_project(None)["id"], mcp_gateway._active_session_id), viewport_stream)

    @app.post("/api/workbench/entities")
    async def inspect_entities(payload: dict[str, Any]):
        return await inspector.handle(payload)

    @app.get("/api/scene-tx/list")
    async def api_scene_tx_list(limit: int = 20):
        mgr = voice_adapter._get_scene_tx()
        return {"ok": True, "transactions": mgr.list_transactions(limit=limit)}

    @app.post("/api/scene-tx/setup-three-lamps")
    async def api_scene_tx_setup_three_lamps():
        from .engines.scene_transaction import build_three_lamps_fixture_luau
        studios = await _safe_list_studios()
        if len(studios) != 1:
            return {"ok": False, "error": f"Expected 1 connected Roblox Studio, found {len(studios)}"}
        studio_id = str(studios[0]["id"])
        res = await bridge.execute_luau(build_three_lamps_fixture_luau(), studio_id=studio_id, timeout=12.0)
        return {"ok": bool(isinstance(res, dict) and res.get("ok")), "studioId": studio_id, "result": res}

    @app.post("/api/scene-tx/preview")
    async def api_scene_tx_preview(payload: dict[str, Any]):
        mgr = voice_adapter._get_scene_tx()
        return await mgr.preview(
            bridge,
            str(payload.get("txId") or ""),
            str(payload.get("optionKey") or "A"),
            extra_tweaks=str(payload.get("tweaks") or ""),
        )

    @app.post("/api/scene-tx/commit")
    async def api_scene_tx_commit(payload: dict[str, Any]):
        mgr = voice_adapter._get_scene_tx()
        return await mgr.commit(
            bridge,
            str(payload.get("txId") or ""),
            option_key=payload.get("optionKey"),
        )

    @app.post("/api/scene-tx/cancel")
    async def api_scene_tx_cancel(payload: dict[str, Any]):
        return await voice_adapter._get_scene_tx().cancel(bridge, str(payload.get("txId") or ""))

    @app.post("/api/scene-tx/undo")
    async def api_scene_tx_undo(payload: dict[str, Any] | None = None):
        body = payload or {}
        mgr = voice_adapter._get_scene_tx()
        return await mgr.undo(
            bridge,
            body.get("txId"),
            force=bool(body.get("force", False)),
        )

    from .config import APP_DATA_DIR as _MAP_DATA_DIR
    from .agent.creator_workbench_tools import workbench_service
    from .engines.map_editor import MapEditorEngine, build_camp_fixture_luau, scatter_request
    map_editor = workbench_service(MapEditorEngine, _MAP_DATA_DIR)
    voice_adapter.map_editor = map_editor
    map_editor.on_undo = voice_adapter.reconcile_map_undo

    @app.get("/api/map-editor/state")
    async def api_map_editor_state():
        return {"ok": True, **map_editor.snapshot_state()}

    @app.get("/api/map-editor/assets")
    async def api_map_editor_assets(q: str = "", category: str = ""):
        return {"ok": True, "assets": map_editor.library.search_assets(query=q, category=category), "presets": map_editor.library.list_presets()}

    @app.post("/api/map-editor/assets/register")
    async def api_map_editor_register_asset(payload: dict[str, Any]):
        return map_editor.library.register_asset(payload)

    @app.post("/api/map-editor/setup-camp")
    async def api_map_editor_setup_camp():
        studios = await _safe_list_studios()
        if len(studios) != 1:
            return {"ok": False, "error": f"Expected 1 connected Roblox Studio, found {len(studios)}"}
        sid = str(studios[0]["id"])
        res = await bridge.execute_luau(build_camp_fixture_luau(), studio_id=sid, timeout=12.0)
        if isinstance(res, dict) and res.get("ok"):
            map_editor.register_locked_object("gc_camp_cabin_1", pos=[-16, 0, -8], radius=9.0, name="Cabin")
            map_editor.register_road_corridor("gc_camp_road_main", [[0, -55], [0, 55]], width=8.0)
        return {"ok": bool(isinstance(res, dict) and res.get("ok")), "studioId": sid, "result": res}

    @app.post("/api/map-editor/lock")
    async def api_map_editor_lock(payload: dict[str, Any]):
        studios = await _safe_list_studios()
        sid = str(studios[0]["id"]) if len(studios) == 1 else ""
        return await _safe_studio_call(map_editor.set_locks(bridge if sid else None, sid, list(payload.get("objects") or []), locked=bool(payload.get("locked", True))))

    @app.post("/api/map-editor/road")
    async def api_map_editor_road(payload: dict[str, Any]):
        return map_editor.register_road_corridor(str(payload.get("id") or ""), list(payload.get("points") or []), width=float(payload.get("width") or 8.0))

    @app.post("/api/map-editor/place")
    async def api_map_editor_place(payload: dict[str, Any]):
        res = await _safe_studio_call(
            map_editor.place_asset(
                bridge,
                asset_id=str(payload.get("assetId") or ""),
                pos=list(payload.get("pos") or [0, 0, 0]),
                rot_y=float(payload.get("rotY") or 0.0),
                scale=float(payload.get("scale") or 1.0),
                layer=str(payload.get("layer") or "default"),
                locked=bool(payload.get("locked", False)),
                snap_to_ground=bool(payload.get("snapToGround", True)),
                name=str(payload.get("name") or ""),
            )
        )
        if isinstance(res, dict) and res.get("ok"):
            from .engines.creation_flow import link_map_placement_result
            link_map_placement_result(creation_flow, map_editor, res, project_id=str(payload.get("projectId") or ""))
        return res

    @app.post("/api/map-editor/scatter/estimate")
    async def api_map_editor_scatter_estimate(payload: dict[str, Any]):
        live_b = bridge if (bridge is not None and (not callable(getattr(bridge, "has_live_connection", None)) or bridge.has_live_connection())) else None
        return await scatter_request(map_editor, payload, bridge=live_b)

    @app.post("/api/map-editor/scatter/apply")
    async def api_map_editor_scatter_apply(payload: dict[str, Any]):
        res = await _safe_studio_call(scatter_request(map_editor, payload, apply=True, bridge=bridge))
        if isinstance(res, dict) and res.get("ok"):
            from .engines.creation_flow import link_placed_map_objects
            link_placed_map_objects(creation_flow, map_editor, res, project_id=str(payload.get("projectId") or ""))
        return res

    @app.post("/api/map-editor/undo")
    async def api_map_editor_undo(payload: dict[str, Any] | None = None):
        body = payload or {}
        if body.get("projectId") and body.get("batchId"):
            pid = body["projectId"]
            batch = next((b for b in map_editor.snapshot_state(pid)["batches"]
                          if b["batchId"] == body["batchId"]), None)
            if cfg_store.load().get("activeProjectId") != pid or not batch:
                return {"ok": False, "error": "项目已切换或批次失效，未撤销。"}
        return await _safe_studio_call(
            map_editor.undo_last_batch(
            bridge,
            body.get("batchId"),
            skip_conflicts=bool(body.get("skipConflicts", False)),
            force=bool(body.get("force", False)),
            )
        )

    @app.post("/api/map-editor/presets/save")
    async def api_map_editor_save_preset(payload: dict[str, Any]):
        return map_editor.library.save_preset(
            str(payload.get("name") or "个人组合"),
            list(payload.get("items") or []),
            tags=list(payload.get("tags") or []),
        )

    @app.post("/api/map-editor/presets/place")
    async def api_map_editor_place_preset(payload: dict[str, Any]):
        res = await _safe_studio_call(
            map_editor.place_preset(
                bridge,
                preset_id=str(payload.get("presetId") or ""),
                anchor_pos=list(payload.get("anchorPos") or [0, 0, 0]),
                rot_y=float(payload.get("rotY") or 0.0),
                snap_to_ground=bool(payload.get("snapToGround", True)),
            )
        )
        if isinstance(res, dict) and res.get("ok"):
            from .engines.creation_flow import link_map_placement_result
            link_map_placement_result(creation_flow, map_editor, res, project_id=str(payload.get("projectId") or ""))
        return res


    @app.get("/api/map-editor/catalog")
    async def api_map_editor_catalog():
        return map_editor.get_catalog()

    @app.post("/api/map-editor/terrain/sculpt")
    async def api_map_editor_terrain_sculpt(payload: dict[str, Any]):
        return await _safe_studio_call(
            map_editor.sculpt_terrain(
                bridge,
                op=str(payload.get("op") or "raise"),
                center=payload.get("center"),
                radius=float(payload.get("radius", 16.0)),
                height=float(payload.get("height", 8.0)),
                material=str(payload.get("material") or "Grass"),
                points=payload.get("points"),
                width=float(payload.get("width", 10.0)),
                label=str(payload.get("label") or ""),
            )
        )

    @app.post("/api/map-editor/terrain/undo")
    async def api_map_editor_terrain_undo(payload: dict[str, Any] | None = None):
        body = payload or {}
        return await _safe_studio_call(map_editor.undo_terrain_op(bridge, body.get("opId")))

    @app.post("/api/map-editor/validate-spatial")
    async def api_map_editor_validate_spatial(payload: dict[str, Any] | None = None):
        body = payload or {}
        return map_editor.validate_spatial_layout(
            min_clearance=float(body.get("minClearance", 4.0)),
            max_ground_gap=float(body.get("maxGroundGap", 1.5)),
        )

    @app.post("/api/map-editor/atmosphere")
    async def api_map_editor_atmosphere(payload: dict[str, Any]):
        active_pid = str(cfg_store.load().get("activeProjectId") or "").strip()
        return await _safe_studio_call(
            map_editor.apply_atmosphere_preset(
                bridge,
                str(payload.get("presetId") or "rainy_night_camp"),
                overrides=payload.get("overrides"),
                project_id=active_pid,
            )
        )

    @app.post("/api/map-editor/atmosphere/undo")
    async def api_map_editor_atmosphere_undo(payload: dict[str, Any] | None = None):
        body = payload or {}
        active_pid = str(cfg_store.load().get("activeProjectId") or "").strip()
        return await _safe_studio_call(
            map_editor.undo_atmosphere_op(
                bridge,
                body.get("opId") or body.get("op_id"),
                project_id=active_pid,
            )
        )

    @app.post("/api/map-editor/undo-batch-item")
    async def api_map_editor_undo_batch_item(payload: dict[str, Any]):
        body = payload or {}
        force_val = body.get("force", False)
        if "force" in body and not isinstance(force_val, bool):
            return JSONResponse(
                status_code=400,
                content={
                    "ok": False,
                    "undoDomain": "objects",
                    "status": "invalid_force_type",
                    "error": "force 必须为严格布尔值",
                },
            )
        active_pid = str(cfg_store.load().get("activeProjectId") or "").strip()
        return await _safe_studio_call(
            map_editor.undo_batch_item(
                bridge,
                str(body.get("objectId") or body.get("object_id") or ""),
                batch_id=body.get("batchId") or body.get("batch_id"),
                force=bool(force_val),
                project_id=active_pid,
            )
        )

    @app.post("/api/map-editor/layers/manage")
    async def api_map_editor_manage_layer(payload: dict[str, Any]):
        return map_editor.manage_layer(
            str(payload.get("layerName") or "default"),
            visible=payload.get("visible"),
            locked=payload.get("locked"),
        )

    @app.post("/api/map-editor/undo-batches")
    async def api_map_editor_undo_batches(payload: dict[str, Any] | None = None):
        body = payload or {}
        return await _safe_studio_call(
            map_editor.undo_batches(
                bridge,
                batch_ids=body.get("batchIds"),
                count=int(body.get("count", 1)),
                skip_conflicts=bool(body.get("skipConflicts", False)),
                force=bool(body.get("force", False)),
            )
        )

    @app.post("/api/map-editor/redo")
    async def api_map_editor_redo():
        return await _safe_studio_call(map_editor.redo_last_batch(bridge))

    @app.get("/api/map-editor/handoff/{object_id}")
    async def api_map_editor_handoff(object_id: str):
        return map_editor.handoff_object_context(object_id)

    @app.post("/api/map-editor/terrain/inspect")
    async def api_map_editor_terrain_inspect(payload: dict[str, Any] | None = None):
        body = payload or {}
        return map_editor.inspect_terrain_region(
            region=body.get("region"),
            project_id=str(body.get("projectId") or ""),
        )

    @app.post("/api/map-editor/spatial/find-buildable")
    async def api_map_editor_find_buildable(payload: dict[str, Any] | None = None):
        body = payload or {}
        return await _safe_studio_call(
            map_editor.find_buildable_areas_live(
                _live_flow_bridge(),
                center=body.get("center") or body.get("near"),
                search_radius=float(body.get("searchRadius", 60.0)),
                min_size=body.get("minSize"),
                avoid=body.get("avoid"),
                limit=int(body.get("limit", 5)),
                step=float(body.get("step", 8.0)),
                max_slope=float(body.get("maxSlope", 15.0)),
            )
        )

    @app.post("/api/map-editor/spatial/probe")
    async def api_map_editor_spatial_probe(payload: dict[str, Any] | None = None):
        body = payload or {}
        return await _safe_studio_call(
            map_editor.probe_spatial_points(
                _live_flow_bridge(),
                points=body.get("points"),
                los_from=body.get("losFrom"),
                los_to=body.get("losTo"),
                clearance_height=float(body.get("clearanceHeight", 8.0)),
                exclude_object_ids=body.get("excludeObjectIds"),
            )
        )

    from .engines.playable_template import (
        FEEL_VARIANTS,
        PlaytestTuningManager,
        build_playable_scoping_questions,
    )
    playtest_mgr = workbench_service(PlaytestTuningManager, _MAP_DATA_DIR)

    @app.get("/api/playable/templates")
    async def api_playable_templates(idea: str = ""):
        return {
            "ok": True,
            "templates": playtest_mgr.list_templates(),
            "scopingQuestions": build_playable_scoping_questions(idea),
            "feelVariants": list(FEEL_VARIANTS.values()),
        }

    @app.get("/api/playable/sessions")
    async def api_playable_sessions():
        return {"ok": True, "sessions": playtest_mgr.list_sessions()}

    @app.post("/api/playable/create")
    async def api_playable_create(payload: dict[str, Any]):
        created = playtest_mgr.create_session(
            template_id=str(payload.get("templateId") or "rainy_night_wayfinding"),
            idea=str(payload.get("idea") or ""),
            choices=payload.get("choices") if isinstance(payload.get("choices"), dict) else None,
        )
        if payload.get("deployNow") and created.get("ok"):
            dep = await _safe_studio_call(playtest_mgr.deploy_playable(bridge, created["session"]["sessionId"]))
            created["deploy"] = dep
            if not dep.get("ok"):
                created.update(ok=False, status="created_not_deployed",
                               error=dep.get("error") or "已保存样板，部署未成功。")
        return created

    @app.post("/api/playable/{session_id}/deploy")
    async def api_playable_deploy(session_id: str):
        return await _safe_studio_call(playtest_mgr.deploy_playable(bridge, session_id))

    @app.post("/api/playable/{session_id}/tune")
    async def api_playable_tune(session_id: str, payload: dict[str, Any]):
        return await _safe_studio_call(playtest_mgr.tune_live_feel(bridge, session_id, dict(payload.get("patch") or payload)))

    @app.post("/api/playable/{session_id}/variant")
    async def api_playable_variant(session_id: str, payload: dict[str, Any]):
        return await _safe_studio_call(playtest_mgr.compare_feel_variant(bridge, session_id, str(payload.get("variant") or "responsive")))

    @app.post("/api/playable/{session_id}/commit")
    async def api_playable_commit(session_id: str, payload: dict[str, Any]):
        return await _safe_studio_call(playtest_mgr.commit_live_selection(bridge, session_id, list(payload.get("keys") or [])))

    @app.post("/api/playable/{session_id}/discard")
    async def api_playable_discard(session_id: str):
        return await _safe_studio_call(playtest_mgr.discard_uncommitted(bridge, session_id))

    @app.post("/api/playable/{session_id}/observe")
    async def api_playable_observe(session_id: str, payload: dict[str, Any]):
        return playtest_mgr.record_observation(
            session_id,
            understood_goal_sec=payload.get("understoodGoalSec"),
            completed=bool(payload.get("completed", False)),
            retries=int(payload.get("retries") or 0),
            notes=str(payload.get("notes") or ""),
        )

    @app.post("/api/playable/{session_id}/isolated-copy")
    async def api_playable_isolated_copy(session_id: str, payload: dict[str, Any] | None = None):
        body = payload or {}
        return playtest_mgr.create_isolated_copy(
            session_id,
            project_id=str(body.get("projectId") or body.get("project_id") or ""),
            studio_id=str(body.get("studioId") or body.get("studio_id") or ""),
            idea=str(body.get("idea") or ""),
            choices=body.get("choices") if isinstance(body.get("choices"), dict) else None,
        )

    @app.post("/api/playable/{session_id}/recover")
    async def api_playable_recover(session_id: str):
        return await _safe_studio_call(
            playtest_mgr.recover_session(session_id, bridge=_live_flow_bridge())
        )



    from .engines.asset_vfx_workbench import AssetWorkbenchManager, VfxWorkbenchManager
    from .engines.creation_flow import CreationFlowManager
    asset_workbench = workbench_service(AssetWorkbenchManager, _MAP_DATA_DIR)
    vfx_workbench = workbench_service(VfxWorkbenchManager, _MAP_DATA_DIR)
    creation_flow = workbench_service(CreationFlowManager, _MAP_DATA_DIR)

    @app.post("/api/workbench/context")
    async def api_workbench_context(payload: dict[str, Any]):
        data = dict(payload or {})
        frame_b64 = str(data.pop("stageFrameJpegB64", "") or "").strip()
        if frame_b64.startswith("data:"):
            frame_b64 = frame_b64.split(",", 1)[-1]
        if data.get("open") is False:
            data["selectedPart"] = ""
            data["selectedPartName"] = ""
        data["updatedAt"] = time.time()
        cp = getattr(voice_adapter, "control_plane", None)
        if cp is not None and isinstance(cp.ui_state, dict):
            cp.ui_state["creatorWorkbench"] = data
            proj_key = str(data.get("project") or data.get("projectId") or "").strip()
            by_proj = cp.ui_state.setdefault("creatorWorkbenchByProject", {})
            if isinstance(by_proj, dict):
                if proj_key:
                    by_proj[proj_key] = data
                elif data.get("open") is False:
                    for k, prev in list(by_proj.items()):
                        if isinstance(prev, dict) and prev.get("open") is not False:
                            by_proj[k] = {**prev, **data, "project": k, "open": False, "selectedPart": "", "selectedPartName": ""}
        frame_id = 0
        if frame_b64:
            try:
                raw_jpeg = base64.b64decode(frame_b64)
                if raw_jpeg:
                    frame_id = voice_realtime.update_workbench_stage_frame(
                        raw_jpeg, editor=str(data.get("activeEditor") or "")
                    )
            except Exception:
                pass
        return {"ok": True, "frameId": frame_id}

    def _active_workbench_project_id() -> str:
        try:
            return str(cfg_store.load().get("activeProjectId") or "").strip()
        except Exception:
            return ""

    def _guard_workbench_draft(draft_id: str, *, allow_shared_read: bool = False) -> JSONResponse | None:
        if not str(draft_id or "").strip():
            return None
        active_pid = _active_workbench_project_id()
        if not active_pid and not allow_shared_read:
            return JSONResponse(
                status_code=403,
                content={
                    "ok": False,
                    "error": "missing_active_project",
                    "status": "missing_active_project",
                    "draftId": draft_id,
                    "activeProjectId": "",
                    "detail": "当前未激活工程，禁止修改工作台草稿。",
                },
            )
        _draft, err = asset_workbench.check_draft_project_access(
            draft_id, active_pid, allow_shared_read=allow_shared_read
        )
        if err is not None:
            return JSONResponse(status_code=403, content=err)
        return None

    @app.get("/api/workbench/assets")
    async def api_workbench_list_assets(
        project_id: str | None = None,
        include_shared: bool = False,
    ):
        active_pid = _active_workbench_project_id()
        req_pid = str(project_id or "").strip()
        if not active_pid:
            return {
                "ok": True,
                "projectId": "",
                "activeProjectMissing": True,
                "drafts": asset_workbench.list_drafts(
                    project_id="",
                    include_shared=include_shared,
                ),
            }
        if req_pid and req_pid != active_pid:
            return JSONResponse(
                status_code=403,
                content={
                    "ok": False,
                    "error": "wrong_project",
                    "status": "wrong_project",
                    "activeProjectId": active_pid,
                    "requestedProjectId": req_pid,
                    "drafts": [],
                    "detail": "请求工程与当前激活工程不一致，请刷新工作台状态。",
                },
            )
        return {
            "ok": True,
            "projectId": active_pid,
            "drafts": asset_workbench.list_drafts(
                project_id=active_pid,
                include_shared=include_shared,
            ),
        }

    @app.get("/api/workbench/assets/{draft_id}/canvas-geometry")
    def api_canvas_geometry(draft_id: str, project_id: str, version_id: str):
        if not project_id or project_id != _active_workbench_project_id():
            raise HTTPException(status_code=409, detail="当前工程已切换。")
        geometry = asset_workbench.canvas_geometry(project_id, draft_id, version_id)
        if geometry is None or project_id != _active_workbench_project_id():
            return Response(status_code=204)
        return JSONResponse(geometry, headers={"Cache-Control": "no-store"})

    @app.get("/api/workbench/assets/{draft_id}/draft")
    async def api_workbench_get_draft(draft_id: str):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=True)
        if denied is not None:
            return denied
        draft = asset_workbench.get_draft(draft_id)
        if draft is None:
            raise HTTPException(status_code=404, detail="草稿不存在或已移除")
        return {"ok": True, "draft": draft}

    @app.post("/api/workbench/assets/draft")
    async def api_workbench_create_draft(payload: dict[str, Any]):
        from .agent.editor_tasks import _valid_field
        parts = payload.get("parts")
        if (any(k in payload for k in ("presetId", "propPresetId", "treeRecipe", "paletteId"))
                or not isinstance(parts, list) or not parts or not all(
                    isinstance(p, dict) and p.get("name") and _valid_field("size", p.get("size"))
                    and _valid_field("pos", p.get("pos")) for p in parts)):
            raise HTTPException(status_code=422, detail="请提交实际模型部件。")
        active_pid = _active_workbench_project_id()
        req_pid = str(payload.get("projectId") or "").strip()
        if not active_pid:
            return JSONResponse(
                status_code=403,
                content={
                    "ok": False,
                    "error": "missing_active_project",
                    "status": "missing_active_project",
                    "activeProjectId": "",
                    "requestedProjectId": req_pid,
                    "detail": "当前无已确认的激活工程，禁止创建工作台草稿。",
                },
            )
        if req_pid and req_pid != active_pid:
            return JSONResponse(
                status_code=403,
                content={
                    "ok": False,
                    "error": "wrong_project",
                    "status": "wrong_project",
                    "activeProjectId": active_pid,
                    "requestedProjectId": req_pid,
                    "detail": "禁止向非当前激活工程创建草稿。",
                },
            )
        dims = payload.get("dimensions") or [
            max(p["pos"][i] + p["size"][i]/2 for p in parts) - min(p["pos"][i] - p["size"][i]/2 for p in parts)
            for i in range(3)]
        draft = asset_workbench.create_asset_draft(
            name=str(payload.get("name") or "Untitled Asset"),
            category=str(payload.get("category") or "props"),
            dimensions=list(dims),
            color_hex=str(payload.get("colorHex") or parts[0].get("color") or "#c8a97e"),
            origin_anchor=str(payload.get("originAnchor") or "bottom_center"),
            collision_mode=str(payload.get("collisionMode") or "box"),
            uv_verified=bool(payload.get("uvVerified", True)),
            vfx_sockets=list(payload.get("vfxSockets") or []),
            tags=list(payload.get("tags") or []),
            parts=payload.get("parts") if isinstance(payload.get("parts"), list) else None,
            scale_xyz=payload.get("scaleXYZ") if isinstance(payload.get("scaleXYZ"), list) else None,
            tint_hex=str(payload.get("tintHex") or ""),
            loaded_target=payload.get("loadedTarget") if isinstance(payload.get("loadedTarget"), dict) else None,
            project_id=active_pid or req_pid or None,
        )
        await _broadcast_event({"type": "canvas_updated", "projectId": active_pid})
        return {"ok": True, "draft": draft}

    @app.post("/api/workbench/assets/replace-in-place")
    async def api_workbench_replace_in_place(payload: dict[str, Any]):
        draft_id = str(payload.get("draftId") or "")
        denied = _guard_workbench_draft(draft_id, allow_shared_read=True)
        if denied is not None:
            return denied
        return await _safe_studio_call(
            asset_workbench.replace_in_place(
            bridge,
            target_object_ids=list(payload.get("targetObjectIds") or []),
            draft_id=draft_id,
            scope=str(payload.get("scope") or "instance_only"),
            register_to_library=bool(payload.get("registerToLibrary", False)),
            library=map_editor.library,
            )
        )

    @app.post("/api/workbench/assets/rollback")
    async def api_workbench_rollback(payload: dict[str, Any]):
        return await _safe_studio_call(
            asset_workbench.rollback_replacement(
                bridge,
                replacement_id=payload.get("replacementId"),
                target_object_id=payload.get("targetObjectId"),
                target_path=payload.get("targetPath"),
            )
        )

    def _guard_workbench_vfx(vfx_id: str, *, allow_shared_read: bool = False) -> JSONResponse | None:
        if not str(vfx_id or "").strip():
            return None
        active_pid = _active_workbench_project_id()
        if not active_pid:
            return JSONResponse(
                status_code=403,
                content={
                    "ok": False,
                    "code": "SCOPE_CHANGED",
                    "error": "missing_active_project",
                    "vfxId": vfx_id,
                    "activeProjectId": "",
                    "detail": "当前未激活工程，禁止访问或修改特效预设。",
                },
            )
        checker = getattr(vfx_workbench, "check_preset_project_access", None)
        if callable(checker):
            try:
                _preset, err = checker(vfx_id, active_pid, allow_shared_read=allow_shared_read)
            except TypeError:
                _preset, err = checker(vfx_id, active_pid)
            if err is not None:
                return JSONResponse(status_code=403, content=err)
            return None
        if hasattr(vfx_workbench, "reload_state"):
            try:
                vfx_workbench.reload_state()
            except Exception:
                pass
        preset = vfx_workbench.get_preset(vfx_id) if hasattr(vfx_workbench, "get_preset") else None
        if isinstance(preset, dict):
            owner_pid = str(preset.get("projectId") or "").strip()
            if not owner_pid:
                if allow_shared_read and preset.get("shared") is True:
                    return None
                return JSONResponse(
                    status_code=403,
                    content={"ok": False, "code": "UNOWNED_PRESET", "error": "unowned_preset", "vfxId": vfx_id},
                )
            if owner_pid != active_pid:
                return JSONResponse(
                    status_code=403,
                    content={"ok": False, "code": "WRONG_PROJECT", "error": "wrong_project", "vfxId": vfx_id},
                )
        return None

    def _workbench_result_response(res: Any) -> Any:
        if isinstance(res, dict) and res.get("ok") is False:
            code = str(res.get("code") or "")
            err_s = str(res.get("error") or "")
            if code in ("WRONG_PROJECT", "UNOWNED_PRESET", "UNOWNED_DRAFT", "SCOPE_CHANGED", "SHARED_READONLY") or err_s in ("wrong_project", "unowned_preset", "unowned_draft", "missing_active_project", "shared_preset_readonly"):
                return JSONResponse(status_code=403, content=res)
            if code in ("VERSION_CONFLICT", "VFX_ID_CONFLICT", "DRAFT_ID_CONFLICT", "STALE_VERSION", "STAGING_CONFLICT") or err_s in ("version_conflict", "vfx_id_conflict"):
                return JSONResponse(status_code=409, content=res)
            if code in ("INVALID_ARGUMENT", "INVALID_PAYLOAD", "UNVERIFIED"):
                return JSONResponse(status_code=400, content=res)
        return res

    @app.get("/api/workbench/vfx")
    async def api_workbench_list_vfx():
        active_pid = _active_workbench_project_id()
        if not active_pid:
            return JSONResponse(
                status_code=403,
                content={"ok": False, "code": "SCOPE_CHANGED", "error": "missing_active_project", "presets": []},
            )
        try:
            presets = vfx_workbench.list_presets(project_id=active_pid)
        except TypeError:
            if hasattr(vfx_workbench, "reload_state"):
                vfx_workbench.reload_state()
            presets = [
                p for p in vfx_workbench.list_presets()
                if str((p or {}).get("projectId") or "").strip() == active_pid
            ]
        return {"ok": True, "projectId": active_pid, "presets": presets}

    @app.post("/api/workbench/vfx/create")
    async def api_workbench_create_vfx(payload: dict[str, Any]):
        active_pid = _active_workbench_project_id()
        if not active_pid:
            return JSONResponse(
                status_code=403,
                content={"ok": False, "code": "SCOPE_CHANGED", "error": "missing_active_project"},
            )
        try:
            try:
                preset = vfx_workbench.create_vfx_preset(
                    name=str(payload.get("name") or "Custom VFX"),
                    layers=list(payload.get("layers") or []),
                    description=str(payload.get("description") or ""),
                    vfx_id=payload.get("vfxId"),
                    project_id=active_pid,
                )
            except TypeError:
                preset = vfx_workbench.create_vfx_preset(
                    name=str(payload.get("name") or "Custom VFX"),
                    layers=list(payload.get("layers") or []),
                    description=str(payload.get("description") or ""),
                    vfx_id=payload.get("vfxId"),
                )
        except ValueError as exc:
            msg = str(exc)
            code = "VFX_ID_CONFLICT" if "VFX_ID_CONFLICT" in msg else "UNVERIFIED"
            status_code = 409 if code == "VFX_ID_CONFLICT" else 400
            return JSONResponse({"ok": False, "code": code, "error": msg}, status_code=status_code)
        resp = _workbench_result_response(preset)
        if isinstance(resp, JSONResponse):
            return resp
        await _broadcast_event({"type": "canvas_updated", "projectId": active_pid})
        return {"ok": True, "preset": preset}

    @app.post("/api/workbench/vfx/{vfx_id}/preview")
    async def api_workbench_preview_vfx(vfx_id: str):
        denied = _guard_workbench_vfx(vfx_id, allow_shared_read=True)
        if denied is not None:
            return denied
        active_pid = _active_workbench_project_id()
        try:
            res = vfx_workbench.preview_offline(vfx_id, project_id=active_pid)
        except TypeError:
            res = vfx_workbench.preview_offline(vfx_id)
        return _workbench_result_response(res)

    @app.post("/api/workbench/vfx/{vfx_id}/layer/{layer_id}")
    async def api_workbench_update_vfx_layer(vfx_id: str, layer_id: str, payload: dict[str, Any]):
        denied = _guard_workbench_vfx(vfx_id, allow_shared_read=False)
        if denied is not None:
            return denied
        active_pid = _active_workbench_project_id()
        patch_data = dict(payload.get("patch") or payload)
        expected_ver = str(payload.get("expectedVersionId") or payload.get("expectedVersion") or "").strip() or None
        try:
            res = vfx_workbench.update_vfx_layer(
                vfx_id,
                layer_id,
                patch_data,
                project_id=active_pid,
                expected_version_id=expected_ver,
            )
        except TypeError:
            try:
                res = vfx_workbench.update_vfx_layer(vfx_id, layer_id, patch_data, project_id=active_pid)
            except TypeError:
                res = vfx_workbench.update_vfx_layer(vfx_id, layer_id, patch_data)
        return _workbench_result_response(res)

    @app.post("/api/workbench/vfx/{vfx_id}/attach")
    async def api_workbench_attach_vfx(vfx_id: str, payload: dict[str, Any]):
        denied = _guard_workbench_vfx(vfx_id, allow_shared_read=True)
        if denied is not None:
            return denied
        active_pid = _active_workbench_project_id()
        return await _safe_studio_call(
            vfx_workbench.attach_vfx_to_socket(
                bridge,
                vfx_id=vfx_id,
                target_object_id=str(payload.get("targetObjectId") or ""),
                socket_name=str(payload.get("socketName") or "lantern_flame"),
                register_to_library=bool(payload.get("registerToLibrary", False)),
                asset_name=payload.get("assetName"),
                library=map_editor.library,
                layers=payload.get("layers"),
                expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
                expected_project_id=str(payload.get("projectId") or "").strip() or active_pid,
                instance_refs=creation_flow._state.get("instanceRefs"),
            )
        )


    @app.get("/api/workbench/assets/capabilities")
    async def api_workbench_assets_capabilities(allow_cloud: bool = False):
        studios = await _safe_list_studios()
        has_studio = any(isinstance(s, dict) and s.get("id") and s.get("mode") != "Unavailable" for s in studios)
        return AssetWorkbenchManager.probe_modeling_capabilities(
            allow_cloud=bool(allow_cloud),
            has_studio_bridge=has_studio,
        )

    @app.get("/api/workbench/assets/catalog")
    async def api_workbench_assets_catalog():
        return asset_workbench.get_catalog()

    @app.post("/api/workbench/assets/{draft_id}/versions/save")
    async def api_workbench_asset_save_version(draft_id: str, payload: dict[str, Any] | None = None):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=False)
        if denied is not None:
            return denied
        body = payload or {}
        return asset_workbench.save_version(
            draft_id,
            label=str(body.get("label") or ""),
            note=str(body.get("note") or ""),
            author=str(body.get("author") or "user"),
            parts=body.get("parts"),
            scale_xyz=body.get("scaleXYZ"),
            tint_hex=str(body.get("tintHex") or ""),
            vfx_sockets=body.get("vfxSockets"),
            expected_version_id=str(body.get("expectedVersionId") or ""),
        )

    @app.get("/api/workbench/assets/{draft_id}/versions")
    async def api_workbench_asset_list_versions(draft_id: str):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=True)
        if denied is not None:
            return denied
        return asset_workbench.list_versions(draft_id)

    @app.get("/api/workbench/assets/{draft_id}/versions/{version_id}")
    async def api_workbench_asset_get_version(draft_id: str, version_id: str):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=True)
        if denied is not None:
            return denied
        res = asset_workbench.get_draft_version(draft_id, version_id)
        if not res.get("ok"):
            return JSONResponse(status_code=404, content=res)
        return res

    @app.post("/api/workbench/assets/{draft_id}/versions/restore")
    async def api_workbench_asset_restore_version(draft_id: str, payload: dict[str, Any]):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=False)
        if denied is not None:
            return denied
        return asset_workbench.restore_version(draft_id, str(payload.get("versionId") or ""), force=bool(payload.get("force", False)))

    @app.post("/api/workbench/assets/{draft_id}/versions/diff")
    async def api_workbench_asset_diff_versions(draft_id: str, payload: dict[str, Any]):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=True)
        if denied is not None:
            return denied
        return asset_workbench.diff_versions(draft_id, str(payload.get("fromVersionId") or ""), str(payload.get("toVersionId") or ""))

    @app.post("/api/workbench/assets/{draft_id}/versions/lock")
    async def api_workbench_asset_lock_version(draft_id: str, payload: dict[str, Any]):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=False)
        if denied is not None:
            return denied
        return asset_workbench.set_version_lock(draft_id, bool(payload.get("locked", True)), reason=str(payload.get("reason") or ""))

    @app.post("/api/workbench/assets/{draft_id}/material")
    async def api_workbench_asset_update_material(draft_id: str, payload: dict[str, Any]):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=False)
        if denied is not None:
            return denied
        if payload.get("presetId"):
            raise HTTPException(status_code=422, detail="请提交具体材质参数。")
        active_pid = _active_workbench_project_id()
        expected_ver = str(payload.get("expectedVersionId") or payload.get("baseVersion") or "").strip() or None
        kwargs: dict[str, Any] = dict(
            material_id=str(payload.get("materialId") or "primary"),
            base_color=str(payload.get("baseColor") or ""),
            metallic=payload.get("metallic"),
            roughness=payload.get("roughness"),
            normal_strength=payload.get("normalStrength"),
            emissive_color=str(payload.get("emissiveColor") or ""),
            emissive_strength=payload.get("emissiveStrength"),
            roblox_material=str(payload.get("robloxMaterial") or ""),
            target_part=str(payload.get("targetPart") or ""),
            object_id=str(payload.get("objectId") or ""),
        )
        try:
            res = asset_workbench.update_material_profile(
                draft_id,
                project_id=active_pid,
                expected_version_id=expected_ver,
                **kwargs,
            )
        except TypeError:
            res = asset_workbench.update_material_profile(draft_id, **kwargs)
        return _workbench_result_response(res)

    @app.post("/api/workbench/assets/{draft_id}/rig")
    async def api_workbench_asset_configure_rig(draft_id: str, payload: dict[str, Any]):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=False)
        if denied is not None:
            return denied
        return asset_workbench.configure_rig_and_sockets(
            draft_id,
            rig_type=str(payload.get("rigType") or ""),
            bones=payload.get("bones"),
            sockets=payload.get("sockets"),
        )

    @app.get("/api/workbench/assets/{draft_id}/rig/validate")
    async def api_workbench_asset_validate_rig(draft_id: str):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=True)
        if denied is not None:
            return denied
        return asset_workbench.validate_rig_integrity(draft_id)

    @app.post("/api/workbench/assets/{draft_id}/damage-states")
    async def api_workbench_asset_damage_states(draft_id: str, payload: dict[str, Any]):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=False)
        if denied is not None:
            return denied
        return asset_workbench.configure_damage_states(draft_id, list(payload.get("states") or []))

    @app.get("/api/workbench/assets/{draft_id}/export")
    async def api_workbench_asset_export(draft_id: str, fmt: str = "json_bundle", include_versions: bool = True):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=True)
        if denied is not None:
            return denied
        return asset_workbench.export_roundtrip_package(draft_id, fmt=fmt, include_versions=include_versions)

    @app.post("/api/workbench/assets/import")
    async def api_workbench_asset_import(payload: dict[str, Any]):
        overwrite_id = str(payload.get("overwriteDraftId") or "")
        if overwrite_id:
            denied = _guard_workbench_draft(overwrite_id, allow_shared_read=False)
            if denied is not None:
                return denied
        active_pid = str(cfg_store.load().get("activeProjectId") or "").strip()
        pkg = dict(payload.get("package") or payload)
        try:
            res = asset_workbench.import_roundtrip_package(
                pkg,
                overwrite_draft_id=overwrite_id,
                project_id=active_pid,
                overwrite=bool(payload.get("overwrite", False)),
                expected_version_id=str(payload.get("expectedVersionId") or ""),
            )
        except TypeError:
            res = asset_workbench.import_roundtrip_package(pkg, overwrite_draft_id=overwrite_id)
        if isinstance(res, dict) and res.get("ok") is False:
            code = str(res.get("code") or "")
            status_code = 409 if code in ("DRAFT_ID_CONFLICT", "STALE_VERSION", "STAGING_CONFLICT") else 400
            return JSONResponse(res, status_code=status_code)
        return res

    @app.get("/api/workbench/assets/{draft_id}/audit")
    async def api_workbench_asset_audit(draft_id: str):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=True)
        if denied is not None:
            return denied
        return asset_workbench.audit_asset_quality(draft_id)

    @app.get("/api/workbench/vfx/catalog")
    async def api_workbench_vfx_catalog():
        return vfx_workbench.get_catalog()

    @app.post("/api/workbench/vfx/{vfx_id}/timeline")
    async def api_workbench_vfx_timeline(vfx_id: str, payload: dict[str, Any]):
        denied = _guard_workbench_vfx(vfx_id, allow_shared_read=False)
        if denied is not None:
            return denied
        active_pid = _active_workbench_project_id()
        try:
            duration_sec = float(payload.get("durationSec", 2.0))
            fps = int(payload.get("fps", 30))
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "code": "INVALID_ARGUMENT", "error": "invalid numeric field in timeline payload"}, status_code=400)
        raw_loop = payload.get("loop", True)
        if not isinstance(raw_loop, bool):
            return JSONResponse({"ok": False, "code": "INVALID_ARGUMENT", "error": "loop must be a boolean"}, status_code=400)
        raw_replace_cues = payload.get("replaceCues") if "replaceCues" in payload else None
        if raw_replace_cues is not None and not isinstance(raw_replace_cues, bool):
            return JSONResponse({"ok": False, "code": "INVALID_ARGUMENT", "error": "replaceCues must be a boolean"}, status_code=400)
        expected_ver = str(payload.get("expectedVersionId") or payload.get("expectedVersion") or "").strip() or None
        extra_kwargs: dict[str, Any] = {}
        if "cues" in payload:
            extra_kwargs["cues"] = payload.get("cues")
        if "replaceCues" in payload:
            extra_kwargs["replace_cues"] = raw_replace_cues
        if "eventBindings" in payload:
            extra_kwargs["event_bindings"] = payload.get("eventBindings")
        if expected_ver is not None:
            extra_kwargs["expected_version_id"] = expected_ver
        try:
            res = vfx_workbench.configure_timeline(
                vfx_id,
                duration_sec=duration_sec,
                loop=raw_loop,
                fps=fps,
                phases=payload.get("phases"),
                project_id=active_pid,
                **extra_kwargs,
            )
        except TypeError:
            try:
                res = vfx_workbench.configure_timeline(
                    vfx_id,
                    duration_sec=duration_sec,
                    loop=raw_loop,
                    fps=fps,
                    phases=payload.get("phases"),
                    project_id=active_pid,
                    expected_version_id=expected_ver,
                )
            except TypeError:
                res = vfx_workbench.configure_timeline(
                    vfx_id,
                    duration_sec=duration_sec,
                    loop=raw_loop,
                    fps=fps,
                    phases=payload.get("phases"),
                    project_id=active_pid,
                )
        return _workbench_result_response(res)

    @app.post("/api/workbench/vfx/{vfx_id}/timeline/cue")
    async def api_workbench_vfx_timeline_cue(vfx_id: str, payload: dict[str, Any]):
        denied = _guard_workbench_vfx(vfx_id, allow_shared_read=False)
        if denied is not None:
            return denied
        active_pid = _active_workbench_project_id()
        try:
            time_sec = float(payload.get("timeSec", 0.0))
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "code": "INVALID_ARGUMENT", "error": "invalid timeSec value"}, status_code=400)
        expected_ver = str(payload.get("expectedVersionId") or payload.get("expectedVersion") or "").strip() or None
        try:
            res = vfx_workbench.add_timeline_cue(
                vfx_id,
                time_sec=time_sec,
                action_type=str(payload.get("actionType") or "emit"),
                layer_id=str(payload.get("layerId") or ""),
                params=payload.get("params"),
                phase=str(payload.get("phase") or ""),
                label=str(payload.get("label") or ""),
                project_id=active_pid,
                expected_version_id=expected_ver,
            )
        except TypeError:
            res = vfx_workbench.add_timeline_cue(
                vfx_id,
                time_sec=time_sec,
                action_type=str(payload.get("actionType") or "emit"),
                layer_id=str(payload.get("layerId") or ""),
                params=payload.get("params"),
                phase=str(payload.get("phase") or ""),
                label=str(payload.get("label") or ""),
                project_id=active_pid,
            )
        return _workbench_result_response(res)

    @app.get("/api/workbench/vfx/{vfx_id}/timeline/preview")
    async def api_workbench_vfx_timeline_preview(vfx_id: str, sample_count: int = 8):
        denied = _guard_workbench_vfx(vfx_id, allow_shared_read=True)
        if denied is not None:
            return denied
        active_pid = _active_workbench_project_id()
        try:
            res = vfx_workbench.preview_timeline_frames(vfx_id, sample_count=sample_count, project_id=active_pid)
        except TypeError:
            res = vfx_workbench.preview_timeline_frames(vfx_id, sample_count=sample_count)
        return _workbench_result_response(res)

    @app.post("/api/workbench/vfx/{vfx_id}/events/bind")
    async def api_workbench_vfx_bind_event(vfx_id: str, payload: dict[str, Any]):
        denied = _guard_workbench_vfx(vfx_id, allow_shared_read=False)
        if denied is not None:
            return denied
        active_pid = _active_workbench_project_id()
        try:
            cooldown_sec = float(payload.get("cooldownSec", 0.0))
            pool_size = int(payload.get("poolSize", 8))
            auto_cleanup_sec = float(payload.get("autoCleanupSec", 3.0))
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "code": "INVALID_ARGUMENT", "error": "invalid numeric field in event binding payload"}, status_code=400)
        expected_ver = str(payload.get("expectedVersionId") or payload.get("expectedVersion") or "").strip() or None
        try:
            res = vfx_workbench.bind_event_trigger(
                vfx_id,
                event_type=str(payload.get("eventType") or "OnHit"),
                source_tag=str(payload.get("sourceTag") or ""),
                socket_name=str(payload.get("socketName") or "Socket_VFX"),
                cooldown_sec=cooldown_sec,
                pool_size=pool_size,
                auto_cleanup_sec=auto_cleanup_sec,
                conditions=payload.get("conditions"),
                project_id=active_pid,
                expected_version_id=expected_ver,
            )
        except TypeError:
            res = vfx_workbench.bind_event_trigger(
                vfx_id,
                event_type=str(payload.get("eventType") or "OnHit"),
                source_tag=str(payload.get("sourceTag") or ""),
                socket_name=str(payload.get("socketName") or "Socket_VFX"),
                cooldown_sec=cooldown_sec,
                pool_size=pool_size,
                auto_cleanup_sec=auto_cleanup_sec,
                conditions=payload.get("conditions"),
                project_id=active_pid,
            )
        return _workbench_result_response(res)

    @app.get("/api/workbench/vfx/{vfx_id}/events")
    async def api_workbench_vfx_list_events(vfx_id: str):
        denied = _guard_workbench_vfx(vfx_id, allow_shared_read=True)
        if denied is not None:
            return denied
        active_pid = _active_workbench_project_id()
        try:
            res = vfx_workbench.list_event_bindings(vfx_id, project_id=active_pid)
        except TypeError:
            res = vfx_workbench.list_event_bindings(vfx_id)
        return _workbench_result_response(res)

    @app.get("/api/workbench/vfx/{vfx_id}/export")
    async def api_workbench_vfx_export(vfx_id: str, include_bindings: bool = True):
        denied = _guard_workbench_vfx(vfx_id, allow_shared_read=True)
        if denied is not None:
            return denied
        active_pid = _active_workbench_project_id()
        try:
            res = vfx_workbench.export_vfx_bundle(vfx_id, include_bindings=include_bindings, project_id=active_pid)
        except TypeError:
            res = vfx_workbench.export_vfx_bundle(vfx_id, include_bindings=include_bindings)
        return _workbench_result_response(res)

    @app.post("/api/workbench/vfx/import")
    async def api_workbench_vfx_import(payload: dict[str, Any]):
        active_pid = _active_workbench_project_id()
        if not active_pid:
            return JSONResponse(
                status_code=403,
                content={"ok": False, "code": "SCOPE_CHANGED", "error": "missing_active_project"},
            )
        bundle = dict(payload.get("bundle") or payload)
        try:
            try:
                res = vfx_workbench.import_vfx_bundle(
                    bundle,
                    new_vfx_id=str(payload.get("newVfxId") or ""),
                    new_name=str(payload.get("newName") or ""),
                    project_id=active_pid,
                )
            except TypeError:
                res = vfx_workbench.import_vfx_bundle(
                    bundle,
                    new_vfx_id=str(payload.get("newVfxId") or ""),
                    new_name=str(payload.get("newName") or ""),
                )
        except ValueError as exc:
            msg = str(exc)
            code = "VFX_ID_CONFLICT" if "VFX_ID_CONFLICT" in msg else "UNVERIFIED"
            status_code = 409 if code == "VFX_ID_CONFLICT" else 400
            return JSONResponse({"ok": False, "code": code, "error": msg}, status_code=status_code)
        return _workbench_result_response(res)

    @app.post("/api/workbench/vfx/{vfx_id}/clone")
    async def api_workbench_vfx_clone(vfx_id: str, payload: dict[str, Any] | None = None):
        denied = _guard_workbench_vfx(vfx_id, allow_shared_read=True)
        if denied is not None:
            return denied
        active_pid = _active_workbench_project_id()
        body = payload or {}
        try:
            res = vfx_workbench.clone_vfx_preset(
                vfx_id,
                new_name=str(body.get("newName") or ""),
                target_scene=str(body.get("targetScene") or ""),
                project_id=active_pid,
            )
        except TypeError:
            res = vfx_workbench.clone_vfx_preset(
                vfx_id,
                new_name=str(body.get("newName") or ""),
                target_scene=str(body.get("targetScene") or ""),
            )
        return _workbench_result_response(res)

    def _live_flow_bridge():
        if bridge is None:
            return None
        if hasattr(bridge, "has_live_connection"):
            return bridge if bridge.has_live_connection() else None
        return bridge

    @app.post("/api/workbench/vfx/{vfx_id}/batch-attach")
    async def api_workbench_vfx_batch_attach(vfx_id: str, payload: dict[str, Any]):
        denied = _guard_workbench_vfx(vfx_id, allow_shared_read=True)
        if denied is not None:
            return denied
        active_pid = _active_workbench_project_id()
        return await vfx_workbench.batch_attach_vfx(
            vfx_id,
            list(payload.get("targets") or []),
            studio=_live_flow_bridge(),
            library=map_editor.library,
            expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
            expected_project_id=str(payload.get("projectId") or "").strip() or active_pid,
            instance_refs=creation_flow._state.get("instanceRefs"),
        )

    @app.get("/api/workbench/vfx/{vfx_id}/audit")
    async def api_workbench_vfx_audit(vfx_id: str, platform: str = "mobile"):
        denied = _guard_workbench_vfx(vfx_id, allow_shared_read=True)
        if denied is not None:
            return denied
        active_pid = _active_workbench_project_id()
        try:
            res = vfx_workbench.audit_vfx_budget(vfx_id, target_platform=platform, project_id=active_pid)
        except TypeError:
            res = vfx_workbench.audit_vfx_budget(vfx_id, target_platform=platform)
        return _workbench_result_response(res)

    @app.get("/api/workbench/flow/state")
    async def api_workbench_flow_state(flow_id: str = ""):
        return creation_flow.get_state(flow_id)

    @app.post("/api/workbench/flow/start")
    async def api_workbench_flow_start(payload: dict[str, Any]):
        return creation_flow.start_flow(
            entry_mode=str(payload.get("entryMode") or "direct_3d_map"),
            prompt=str(payload.get("prompt") or ""),
            domain=str(payload.get("domain") or ""),
            recipe=payload.get("recipe"),
            seed=payload.get("seed"),
            reference_images=payload.get("referenceImages"),
        )

    @app.post("/api/workbench/flow/promote-to-map")
    async def api_workbench_flow_promote_to_map(payload: dict[str, Any]):
        draft_id = str(payload.get("draftId") or "")
        denied = _guard_workbench_draft(draft_id, allow_shared_read=True)
        if denied is not None:
            return denied
        try:
            max_items = int(payload.get("maxItems", 12))
            min_spacing = float(payload.get("minSpacing", 6.0))
            seed = int(payload.get("seed", 42))
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "error": "invalid numeric field in promote-to-map payload"}, status_code=400)
        return await creation_flow.promote_asset_to_map(
            draft_id=draft_id,
            map_editor=map_editor,
            asset_wb=asset_workbench,
            bridge=_live_flow_bridge(),
            mode=str(payload.get("mode") or "place"),
            position=payload.get("position"),
            region=payload.get("region"),
            max_items=max_items,
            min_spacing=min_spacing,
            seed=seed,
            layer=str(payload.get("layer") or "default"),
            recipe=payload.get("recipe"),
            draft_version_id=str(payload.get("draftVersionId") or payload.get("draft_version_id") or ""),
            project_id=_active_workbench_project_id(),
        )

    @app.post("/api/workbench/flow/extract-from-map")
    async def api_workbench_flow_extract_from_map(payload: dict[str, Any]):
        return creation_flow.extract_map_object_to_workbench(
            object_id=str(payload.get("objectId") or ""),
            map_editor=map_editor,
            asset_wb=asset_workbench,
        )

    @app.post("/api/workbench/flow/writeback")
    async def api_workbench_flow_writeback(payload: dict[str, Any]):
        draft_id = str(payload.get("draftId") or "")
        denied = _guard_workbench_draft(draft_id, allow_shared_read=False)
        if denied is not None:
            return denied
        return await creation_flow.writeback_draft_to_map(
            draft_id=draft_id,
            map_editor=map_editor,
            asset_wb=asset_workbench,
            bridge=_live_flow_bridge(),
            scope=str(payload.get("scope") or "single"),
            target_object_ids=payload.get("targetObjectIds"),
            draft_version_id=str(payload.get("draftVersionId") or payload.get("draft_version_id") or ""),
            expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
            expected_project_id=str(payload.get("projectId") or "").strip() or _active_workbench_project_id(),
            part_patches=payload.get("partPatches"),
            idempotency_key=str(payload.get("idempotencyKey") or ""),
        )

    @app.post("/api/workbench/flow/undo-instance-edit")
    async def api_workbench_flow_undo_instance_edit(payload: dict[str, Any]):
        return await creation_flow.undo_instance_edit(
            object_id=str(payload.get("objectId") or ""),
            asset_wb=asset_workbench,
            replacement_id=str(payload.get("replacementId") or ""),
            bridge=_live_flow_bridge(),
            expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
            expected_project_id=str(payload.get("projectId") or "").strip() or _active_workbench_project_id(),
        )

    @app.post("/api/workbench/flow/attach-vfx")
    async def api_workbench_flow_attach_vfx(payload: dict[str, Any]):
        draft_id = str(payload.get("draftId") or "")
        if draft_id:
            denied = _guard_workbench_draft(draft_id, allow_shared_read=False)
            if denied is not None:
                return denied
        return await creation_flow.attach_vfx_and_sync(
            vfx_id=str(payload.get("vfxId") or ""),
            draft_id=draft_id,
            socket_name=str(payload.get("socketName") or "Socket_VFX"),
            propagate_to_map=bool(payload.get("propagateToMap", True)),
            vfx_wb=vfx_workbench,
            asset_wb=asset_workbench,
            map_editor=map_editor,
            bridge=_live_flow_bridge(),
            expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
            expected_project_id=str(payload.get("projectId") or "").strip() or _active_workbench_project_id(),
            target_object_ids=payload.get("targetObjectIds"),
            scope=str(payload.get("scope") or "draft_all"),
            sync_draft_socket=payload.get("syncDraftSocket"),
        )

    @app.get("/api/workbench/vfx/mounts")
    async def api_workbench_vfx_list_mounts(
        targetObjectId: str = "",
        vfxId: str = "",
        activeOnly: bool = True,
    ):
        return {
            "ok": True,
            "mounts": vfx_workbench.list_mounts(
                target_object_id=targetObjectId,
                vfx_id=vfxId,
                active_only=activeOnly,
            ),
        }

    @app.post("/api/workbench/vfx/{vfx_id}/enabled")
    async def api_workbench_vfx_set_enabled(vfx_id: str, payload: dict[str, Any]):
        denied = _guard_workbench_vfx(vfx_id, allow_shared_read=True)
        if denied is not None:
            return denied
        active_pid = _active_workbench_project_id()
        return await vfx_workbench.set_vfx_enabled(
            _live_flow_bridge(),
            vfx_id=vfx_id,
            target_object_id=str(payload.get("targetObjectId") or ""),
            socket_name=str(payload.get("socketName") or "Socket_VFX"),
            enabled=bool(payload.get("enabled", True)),
            expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
            expected_project_id=str(payload.get("projectId") or "").strip() or active_pid,
            instance_refs=creation_flow._state.get("instanceRefs"),
        )

    @app.post("/api/workbench/vfx/{vfx_id}/detach")
    async def api_workbench_vfx_detach(vfx_id: str, payload: dict[str, Any]):
        denied = _guard_workbench_vfx(vfx_id, allow_shared_read=True)
        if denied is not None:
            return denied
        active_pid = _active_workbench_project_id()
        return await vfx_workbench.detach_vfx_from_socket(
            _live_flow_bridge(),
            vfx_id=vfx_id,
            target_object_id=str(payload.get("targetObjectId") or ""),
            socket_name=str(payload.get("socketName") or "Socket_VFX"),
            expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
            expected_project_id=str(payload.get("projectId") or "").strip() or active_pid,
            instance_refs=creation_flow._state.get("instanceRefs"),
        )

    @app.get("/api/workbench/world-state")
    async def api_workbench_world_state(projectId: str = "", targetObjectIds: str = ""):
        t_ids = [x.strip() for x in targetObjectIds.split(",") if x.strip()] or None
        return await creation_flow.build_world_state_snapshot(
            map_editor=map_editor,
            asset_wb=asset_workbench,
            vfx_wb=vfx_workbench,
            bridge=_live_flow_bridge(),
            project_id=projectId,
            target_object_ids=t_ids,
        )

    @app.get("/api/workbench/assets/{draft_id}/manual-overlay")
    async def api_workbench_get_manual_overlay(draft_id: str):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=True)
        if denied is not None:
            return denied
        return asset_workbench.get_manual_overlay(draft_id)

    @app.put("/api/workbench/assets/{draft_id}/manual-overlay")
    async def api_workbench_put_manual_overlay(draft_id: str, payload: dict[str, Any]):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=False)
        if denied is not None:
            return denied
        overlay = payload.get("overlay") if isinstance(payload.get("overlay"), dict) else payload
        return asset_workbench.set_manual_overlay(
            draft_id,
            overlay,
            merge=bool(payload.get("merge", False)),
        )

    @app.delete("/api/workbench/assets/{draft_id}/manual-overlay")
    async def api_workbench_delete_manual_overlay(draft_id: str):
        denied = _guard_workbench_draft(draft_id, allow_shared_read=False)
        if denied is not None:
            return denied
        return asset_workbench.clear_manual_overlay(draft_id)

    @app.post("/api/workbench/assets/apply-stage-parts")
    async def api_workbench_apply_stage_parts(payload: dict[str, Any]):
        return await _safe_studio_call(
            asset_workbench.apply_stage_parts_in_place(
                bridge,
                target_object_id=str(payload.get("targetObjectId") or ""),
                target_path=str(payload.get("targetPath") or ""),
                parts=list(payload.get("parts") or []),
                sockets=list(payload.get("sockets") or []),
                scale_xyz=payload.get("scaleXYZ") if isinstance(payload.get("scaleXYZ"), list) else None,
                tint_hex=str(payload.get("tintHex") or ""),
                selected_part_name=str(payload.get("selectedPartName") or ""),
                scope=str(payload.get("scope") or "instance_only"),
                register_to_library=bool(payload.get("registerToLibrary", False)),
                asset_name=str(payload.get("assetName") or ""),
                library=map_editor.library,
                expected_snapshot=payload.get("expectedSnapshot") if isinstance(payload.get("expectedSnapshot"), dict) else None,
                baseline_version_id=str(payload.get("baselineVersionId") or ""),
                expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
            )
        )

    @app.post("/api/workbench/studio-mesh-snapshot")
    async def api_workbench_studio_mesh_snapshot(payload: dict[str, Any]):
        from .engines.asset_vfx_workbench import _extract_bridge_json, _single_studio, build_studio_mesh_snapshot_luau
        use_selection = bool(payload.get("useSelection", False))
        req_path = "" if use_selection else str(payload.get("path") or "").strip()
        req_oid = "" if use_selection else str(payload.get("objectId") or "").strip()
        assign_id = bool(payload.get("assignId", True if use_selection else bool(req_path or req_oid)))
        luau = build_studio_mesh_snapshot_luau(
            path=req_path,
            object_id=req_oid,
            assign_id=assign_id,
        )
        async def _run():
            sid = await _single_studio(bridge)
            if not sid:
                return {"ok": False, "error": "请先连接唯一的 Studio。"}
            res = await bridge.execute_luau(luau, studio_id=sid)
            parsed = _extract_bridge_json(res)
            if parsed is not None:
                if parsed.get("ok") and hasattr(asset_workbench, "record_studio_baseline"):
                    bl_ver = asset_workbench.record_studio_baseline(parsed, studio_id=sid)
                    if bl_ver:
                        parsed["baselineVersionId"] = bl_ver
                    parsed["studioId"] = sid
                return parsed
            return res if isinstance(res, dict) else {"ok": False, "error": "studio_snapshot_failed"}
        return await _safe_studio_call(_run())

    from .engines.multi_engine_adapter import MultiEngineCommandRouter, check_engine_capability
    multi_engine_router = MultiEngineCommandRouter(_MAP_DATA_DIR, roblox_bridge=bridge)

    @app.get("/api/multi-engine/capabilities")
    async def api_multi_engine_capabilities():
        return await multi_engine_router.probe_adapters()

    @app.get("/api/multi-engine/probe")
    async def api_multi_engine_probe():
        return await multi_engine_router.probe_adapters()

    @app.post("/api/multi-engine/check")
    async def api_multi_engine_check(payload: dict[str, Any]):
        return check_engine_capability(
            str(payload.get("engine") or "godot"),
            str(payload.get("operation") or ""),
        )

    @app.post("/api/multi-engine/godot/fixture")
    async def api_multi_engine_godot_fixture():
        path = multi_engine_router.reset_godot_fixture()
        return {"ok": True, "engine": "godot", "scenePath": str(path), "objects": multi_engine_router.godot.list_objects()}

    async def _list_me_scene(eng_id: str):
        return {"ok": True, "engine": eng_id, "objects": await multi_engine_router.list_scene_objects(eng_id)}

    @app.get("/api/multi-engine/scene/{engine_id}")
    async def api_multi_engine_scene(engine_id: str):
        return await _safe_studio_call(_list_me_scene(engine_id))

    @app.post("/api/multi-engine/execute")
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

    from .engines.adaptive_builder import AdaptiveBuildManager
    m4_builder = workbench_service(AdaptiveBuildManager, _MAP_DATA_DIR)
    voice_adapter.m4_builder = m4_builder

    @app.post("/api/m4/creative-card")
    async def api_m4_upsert_card(payload: dict[str, Any]):
        card = m4_builder.cards.upsert_card(
            project_id=str(payload.get("projectId") or "default"),
            player_role=str(payload.get("playerRole") or ""),
            core_loop=str(payload.get("coreLoop") or ""),
            target_emotion=str(payload.get("targetEmotion") or ""),
            unique_rule=str(payload.get("uniqueRule") or ""),
            must_preserve=list(payload.get("mustPreserve") or []),
        )
        return {"ok": True, "card": card}

    @app.get("/api/m4/creative-card/{project_id}")
    async def api_m4_read_card(project_id: str):
        return {
            "ok": True,
            "card": m4_builder.cards.get_card(project_id),
            "decisions": m4_builder.cards.list_decisions(project_id),
            "branches": m4_builder.cards.list_branches(project_id),
        }

    @app.post("/api/m4/creative-card/{project_id}/evaluate")
    async def api_m4_eval_card(project_id: str, payload: dict[str, Any]):
        return m4_builder.cards.evaluate_expansion(
            project_id,
            str(payload.get("proposal") or ""),
            list(payload.get("touches") or []),
        )

    @app.post("/api/m4/creative-card/{project_id}/decision")
    async def api_m4_card_decision(project_id: str, payload: dict[str, Any]):
        res = m4_builder.cards.record_decision(
            project_id=project_id,
            decision=str(payload.get("decision") or ""),
            proposal_summary=str(payload.get("proposalSummary") or ""),
            conflicts=list(payload.get("conflicts") or []) if isinstance(payload.get("conflicts"), list) else [],
            updated_card=payload.get("updatedCard") if isinstance(payload.get("updatedCard"), dict) else None,
            branch_name=str(payload.get("branchName") or ""),
        )
        if not res.get("ok"):
            code = int(res.pop("statusCode", 400))
            return JSONResponse(status_code=code, content=res)
        return res

    @app.get("/api/m4/compare")
    async def api_m4_compare(task_type: str = "camp_playable", model_id: str | None = None):
        return m4_builder.ledger.compare_strategies(task_type=task_type, model_id=model_id)

    @app.post("/api/m4/run")
    async def api_m4_run(payload: dict[str, Any]):
        return m4_builder.run_timeboxed_build(
            project_id=str(payload.get("projectId") or "default"),
            model_id=str(payload.get("modelId") or "gemini-pro"),
            task_type=str(payload.get("taskType") or "camp_playable"),
            task_profile=str(payload.get("taskProfile") or "new_project_with_track_record"),
            modules=list(payload.get("modules") or []),
            original_snapshot=dict(payload.get("originalSnapshot") or {}),
            budget=payload.get("budget"),
            requested_actions=list(payload.get("requestedActions") or []),
            dimension=str(payload.get("dimension") or "code"),
        )

    @app.post("/api/m4/runs/{run_id}/rollback")
    async def api_m4_rollback(run_id: str):
        return m4_builder.rollback_to_original(run_id)

    @app.get("/api/m4/runs")
    async def api_m4_list_runs():
        return {"ok": True, "runs": m4_builder.list_runs()}

    @app.get("/api/viewport-stream/status")
    async def api_viewport_stream_status():
        return viewport_stream.status()

    @app.post("/api/viewport-stream/config")
    async def api_viewport_stream_config(payload: dict[str, Any]):
        return viewport_stream.update_config(
            fps=payload.get("fps"),
            quality=payload.get("quality"),
            max_width=payload.get("maxWidth"),
            crop_mode=payload.get("cropMode"),
            crop_rect=payload.get("cropRect"),
            smart_throttle=payload.get("smartThrottle"),
        )

    @app.post("/api/viewport-stream/studio-switch")
    async def api_viewport_stream_studio_switch(payload: dict[str, Any]):
        sid = str(payload.get("studioId") or payload.get("studio_id") or "").strip()
        generation = viewport_stream.notify_studio_switched(sid)
        return {"ok": True, "studioId": sid, "generation": generation, "status": viewport_stream.status()}

    @app.post("/api/viewport-stream/studio-disconnect")
    async def api_viewport_stream_studio_disconnect(payload: dict[str, Any] | None = None):
        body = payload or {}
        reason = str(body.get("reason") or "disconnected")
        generation = viewport_stream.handle_studio_disconnect(reason)
        return {"ok": True, "reason": reason, "generation": generation, "status": viewport_stream.status()}

    @app.post("/api/viewport-stream/calibrate")
    async def api_viewport_stream_calibrate():
        return await viewport_stream.calibrate_from_studio()

    @app.post("/api/viewport-stream/camera")
    async def api_viewport_stream_camera(payload: dict[str, Any]):
        return await viewport_stream.control_camera(
            action=str(payload.get("action") or ""),
            yaw_deg=float(payload.get("yawDeg") or 0.0),
            pitch_deg=float(payload.get("pitchDeg") or 0.0),
            delta=float(payload.get("delta") or 0.0),
            dx=float(payload.get("dx") or 0.0),
            dy=float(payload.get("dy") or 0.0),
            preset=str(payload.get("preset") or ""),
        )

    @app.post("/api/viewport-stream/pick")
    async def api_viewport_stream_pick(payload: dict[str, Any]):
        raw_fid = payload.get("frameId")
        raw_gen = payload.get("generation")
        res = await viewport_stream.pick_at_uv(
            float(payload.get("u", 0.5)),
            float(payload.get("v", 0.5)),
            frame_id=int(raw_fid) if raw_fid is not None else None,
            generation=int(raw_gen) if raw_gen is not None else None,
            sync_selection=bool(payload.get("syncSelection", False)),
        )
        if not res.get("ok") and res.get("errorCode") in ("STALE_FRAME", "CAMERA_DRIFTED"):
            return JSONResponse(status_code=409, content=res)
        return res

    @app.post("/api/viewport-stream/locate")
    async def api_viewport_stream_locate(payload: dict[str, Any]):
        return await viewport_stream.locate_and_focus(
            query=str(payload.get("query") or ""),
            region=str(payload.get("region") or ""),
            candidate_index=payload.get("candidateIndex"),
        )

    @app.post("/api/viewport-stream/segment")
    async def api_viewport_stream_segment(payload: dict[str, Any]):
        return await viewport_stream.segment_live_target(
            action=str(payload.get("action") or "select"),
            query=str(payload.get("query") or ""),
            candidate_index=payload.get("candidateIndex"),
            merge_indices=payload.get("mergeIndices"),
            point_uv=payload.get("pointUv"),
        )

    @app.post("/api/viewport-stream/previous")
    async def api_viewport_stream_previous():
        return await viewport_stream.focus_previous_target()

    @app.post("/api/viewport-stream/snapshot-freeze")
    async def api_viewport_stream_snapshot_freeze(payload: dict[str, Any] | None = None):
        from .agent.runtime.evidence import _image_dimensions

        body = payload or {}
        proj = _require_project(body.get("projectId") or body.get("project_id"))
        pid = str(proj["id"])
        req_fid = body.get("frameId")
        req_gen = body.get("generation")
        bound_frame: dict[str, Any] | None = None
        if req_fid is not None:
            bound_frame = viewport_stream.get_frame(
                int(req_fid),
                generation=int(req_gen) if req_gen is not None else None,
            )
            if bound_frame is None:
                raise HTTPException(status_code=409, detail=f"STALE_FRAME: 帧 {req_fid} 已失效或流已切换")
            jpg_bytes = bound_frame["jpeg"]
            fw, fh = bound_frame["imageSizePx"][0], bound_frame["imageSizePx"][1]
        else:
            got = viewport_stream.get_latest_frame_jpeg()
            if not got:
                raise HTTPException(status_code=400, detail="实时视口流尚未捕获到有效画面")
            jpg_bytes, fw, fh = got
        if not isinstance(jpg_bytes, (bytes, bytearray)) or len(jpg_bytes) < 4 or bytes(jpg_bytes[:2]) != b"\xff\xd8":
            raise HTTPException(status_code=400, detail="实时视口流画面不是有效的 JPEG 图像")
        parsed_w, parsed_h, _mime = _image_dimensions(bytes(jpg_bytes))
        real_w = parsed_w if isinstance(parsed_w, int) and parsed_w > 0 else (int(fw) if isinstance(fw, int) and fw > 0 else None)
        real_h = parsed_h if isinstance(parsed_h, int) and parsed_h > 0 else (int(fh) if isinstance(fh, int) and fh > 0 else None)
        if not real_w or not real_h:
            raise HTTPException(status_code=400, detail="无法解析实时视口流图像尺寸")
        snap_id = f"snap_{uuid.uuid4().hex[:10]}"
        out_dir = SNAPSHOTS_DIR / pid
        out_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = out_dir / f".{snap_id}.tmp.jpg"
        out_path = out_dir / f"{snap_id}.jpg"
        st = viewport_stream.status()
        af = st.get("activeFocus") or {}
        title = str(body.get("title") or "").strip()
        if not title:
            title = f"实时定格 · {af['name']}" if af.get("name") else "实时 3D 视口定格"
        raw_cam = st.get("camera")
        camera = (
            raw_cam
            if isinstance(raw_cam, dict)
            and isinstance(raw_cam.get("position"), list)
            and isinstance(raw_cam.get("lookAt"), list)
            else None
        )
        meta: dict[str, Any] = {
            "liveFreeze": True,
            "imageWidth": real_w,
            "imageHeight": real_h,
            "activeFocus": af or None,
            "camera": camera,
            "alignment": "camera_aligned" if camera else "image_only",
        }
        if bound_frame is not None:
            meta["frameId"] = bound_frame["frameId"]
            meta["generation"] = bound_frame["generation"]
        try:
            await asyncio.to_thread(tmp_path.write_bytes, bytes(jpg_bytes))
            os.replace(tmp_path, out_path)
            snap = store_db.create_snapshot(
                project_id=pid,
                title=title,
                source="roblox_studio",
                image_path=str(out_path),
                meta=meta,
                snapshot_id=snap_id,
            )
        except Exception:
            tmp_path.unlink(missing_ok=True)
            out_path.unlink(missing_ok=True)
            raise
        snap["imageUrl"] = f"/api/snapshots/{snap['id']}/image"
        await _broadcast_event({"type": "snapshot_created", "projectId": pid, "snapshot": snap})
        return {"ok": True, "snapshot": snap}

    @app.websocket("/ws/viewport-stream")
    async def ws_viewport_stream(websocket: WebSocket):
        ok, reason = validate_ws_connection(websocket, server_port=_ws_server_port(websocket))
        if not ok:
            await websocket.close(code=1008, reason=reason)
            return
        await viewport_stream.handle_websocket(websocket)

    @app.get("/api/mcp-gateway/status")
    async def api_mcp_gateway_status():
        return {"ok": True, **mcp_gateway.status()}

    @app.get("/api/mcp-gateway/endpoints")
    async def api_mcp_gateway_endpoints():
        return {"ok": True, **mcp_gateway.status(include_secrets=True)}

    @app.post("/api/mcp-gateway/start")
    async def api_mcp_gateway_start(payload: dict[str, Any] | None = None):
        body = payload or {}
        with_tunnel = bool(body.get("withTunnel", True))
        t_mode = str(body.get("tunnelMode") or "").strip() or None
        persist_auto = bool(body.get("persistAutoStart", True))
        try:
            st = await mcp_gateway.start(with_tunnel=with_tunnel, tunnel_mode=t_mode)
            if persist_auto:
                cfg_store.update({"mcpGateway": {"autoStart": True}})
                st = mcp_gateway.status()
                await _broadcast_event({"type": "mcp_gateway_status", "gateway": st})
            return {"ok": True, **st}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/mcp-gateway/stop")
    async def api_mcp_gateway_stop(payload: dict[str, Any] | None = None):
        body = payload or {}
        keep_tunnel = bool(body.get("keepTunnel", False))
        st = await mcp_gateway.stop(keep_tunnel=keep_tunnel)
        if not keep_tunnel:
            cfg_store.update({"mcpGateway": {"autoStart": False}})
            st = mcp_gateway.status()
            await _broadcast_event({"type": "mcp_gateway_status", "gateway": st})
        return {"ok": True, **st}

    @app.post("/api/mcp-gateway/rotate-secret")
    async def api_mcp_gateway_rotate_secret():
        st = mcp_gateway.rotate_secret()
        await _broadcast_event({"type": "mcp_gateway_status", "gateway": st})
        return {"ok": True, **st}

    @app.post("/api/mcp-gateway/settings")
    async def api_mcp_gateway_settings(payload: dict[str, Any]):
        allowed_keys = {
            "autoStart",
            "keepTunnelAlive",
            "port",
            "authMode",
            "permissionMode",
            "tunnelMode",
            "namedTunnelToken",
            "namedTunnelOrigin",
            "autoWatchDownloads",
        }
        patch = {k: v for k, v in payload.items() if k in allowed_keys}
        if "authMode" in patch and patch["authMode"] not in ("secret_url", "oauth"):
            raise HTTPException(status_code=400, detail="Unsupported authMode")
        if "permissionMode" in patch and patch["permissionMode"] not in ("auto", "confirm_write"):
            raise HTTPException(status_code=400, detail="Unsupported permissionMode")
        if "tunnelMode" in patch and patch["tunnelMode"] not in ("quick", "named", "none"):
            raise HTTPException(status_code=400, detail="Unsupported tunnelMode")
        if patch:
            cfg_store.update({"mcpGateway": patch})
        st = mcp_gateway.status()
        await _broadcast_event({"type": "mcp_gateway_status", "gateway": st})
        return {"ok": True, **st}

    @app.post("/api/mcp-gateway/approve/{req_id}")
    async def api_mcp_gateway_approve(req_id: str, payload: dict[str, Any] | None = None):
        approved = (payload or {}).get("approved") is True
        try:
            return await mcp_gateway.resolve_approval(req_id, approved)
        except KeyError:
            raise HTTPException(status_code=404, detail="Approval request not found")

    @app.post("/api/mcp-gateway/active-session")
    async def api_mcp_gateway_active_session(payload: dict[str, Any]):
        sid = str(payload.get("sessionId") or "").strip()
        if sid:
            mcp_gateway.set_active_session(sid)
        return {"ok": True, "activeSessionId": sid}

    @app.get("/api/sessions/{session_id}/handoff-brief")
    async def api_session_handoff_brief(
        session_id: str,
        project_id: str = "",
        pick_ids: str = "",
        note: str = "",
    ):
        pids = [x.strip() for x in pick_ids.split(",") if x.strip()] if pick_ids else []
        return await asyncio.to_thread(
            build_session_handoff_brief,
            store_db,
            cfg_store,
            session_id=session_id,
            project_id=project_id,
            pick_ids=pids,
            extra_note=note,
        )

    @app.post("/api/gemini-web/stage-handoff")
    async def api_gemini_web_stage_handoff(payload: dict[str, Any]):
        sid = str(payload.get("sessionId") or "").strip()
        pid = str(payload.get("projectId") or "").strip()
        pids = payload.get("pickIds") if isinstance(payload.get("pickIds"), list) else []
        note = str(payload.get("note") or "")
        copy_os = bool(payload.get("copyToClipboard", False))
        explicit_img = str(payload.get("imagePath") or "").strip()
        snap_id = str(payload.get("snapshotId") or "").strip()
        if not explicit_img and snap_id:
            srec = store_db.get_snapshot(snap_id)
            if srec and srec.get("image_path"):
                explicit_img = str(srec["image_path"])
        brief = await asyncio.to_thread(
            build_session_handoff_brief,
            store_db,
            cfg_store,
            session_id=sid,
            project_id=pid,
            pick_ids=[str(x) for x in pids],
            extra_note=note,
        )
        if explicit_img:
            # Resolve relative project paths cleanly AND restrict to active project or SNAPSHOTS_DIR
            proj = _require_project(pid or None)
            proj_root = Path(proj["root"]).resolve()
            cand_p = Path(explicit_img)
            if not cand_p.is_absolute():
                cand_p = proj_root / explicit_img.lstrip("/\\")
            if cand_p.is_file():
                p_res = cand_p.resolve()
                allowed_bases = (proj_root, SNAPSHOTS_DIR.resolve())
                if any(p_res == b or b in p_res.parents for b in allowed_bases):
                    brief["primaryImagePath"] = str(p_res)
        if copy_os:
            copy_mode = str(payload.get("copyMode") or "auto")
            brief["clipboard"] = await asyncio.to_thread(
                copy_handoff_to_os_clipboard,
                str(brief.get("primaryImagePath") or ""),
                str(brief.get("handoffText") or ""),
                copy_mode=copy_mode,
            )
            auto_paste = bool(payload.get("autoPaste", False))
            if auto_paste and (brief["clipboard"].get("copiedImage") or brief["clipboard"].get("copiedText")):
                from .engines.gemini_dock import paste_to_gemini_window

                paste_res = await asyncio.to_thread(paste_to_gemini_window, 110)
                brief["autoPasted"] = paste_res
                brief["focusedGemini"] = {
                    "ok": bool(paste_res.get("focused")),
                    "focused": bool(paste_res.get("focused")),
                    "title": str(paste_res.get("title") or ""),
                }
            elif bool(payload.get("focusGemini", True)):
                from .engines.gemini_dock import focus_gemini_window

                brief["focusedGemini"] = await asyncio.to_thread(focus_gemini_window)
        return brief

    @app.get("/api/gemini-embed/status")
    async def api_gemini_embed_status():
        from .engines.gemini_dock import embed_status

        return {"ok": True, **(await asyncio.to_thread(embed_status))}

    @app.post("/api/gemini-embed/bounds")
    async def api_gemini_embed_bounds(payload: dict[str, Any]):
        from .engines.gemini_dock import sync_embed_bounds

        visible = bool(payload.get("visible", False))
        auto_launch = bool(payload.get("autoLaunch", False))
        if visible:
            mcp_gateway.ensure_downloads_watcher()
        try:
            return await asyncio.to_thread(
                sync_embed_bounds,
                visible=visible,
                x=float(payload.get("x") or 0),
                y=float(payload.get("y") or 0),
                width=float(payload.get("width") or 0),
                height=float(payload.get("height") or 0),
                dpr=float(payload.get("dpr") or 1.0),
                url=str(payload.get("url") or ""),
                auto_launch=auto_launch,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/gemini-embed/attach")
    async def api_gemini_embed_attach(payload: dict[str, Any] | None = None):
        from .engines.gemini_dock import attach_existing_gemini_window

        body = payload or {}
        mcp_gateway.ensure_downloads_watcher()
        try:
            return await asyncio.to_thread(
                attach_existing_gemini_window,
                x=float(body.get("x") or 0),
                y=float(body.get("y") or 0),
                width=float(body.get("width") or 0),
                height=float(body.get("height") or 0),
                dpr=float(body.get("dpr") or 1.0),
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/gemini-embed/detach")
    async def api_gemini_embed_detach(payload: dict[str, Any] | None = None):
        from .engines.gemini_dock import detach_gemini_embed

        close_spawned = bool((payload or {}).get("closeSpawned", True))
        return await asyncio.to_thread(detach_gemini_embed, close_spawned=close_spawned)

    @app.post("/api/gemini-embed/focus")
    async def api_gemini_embed_focus():
        from .engines.gemini_dock import focus_gemini_window

        return await asyncio.to_thread(focus_gemini_window)

    @app.post("/api/gemini-embed/reload")
    async def api_gemini_embed_reload():
        from .engines.gemini_dock import reload_gemini_embed

        return await asyncio.to_thread(reload_gemini_embed)

    @app.get("/api/gemini-dock/status")
    async def api_gemini_dock_status():
        from .engines.gemini_dock import dock_status

        return {"ok": True, **(await asyncio.to_thread(dock_status))}

    @app.post("/api/gemini-dock/open")
    async def api_gemini_dock_open(payload: dict[str, Any] | None = None):
        from .engines.gemini_dock import open_and_dock_gemini

        body = payload or {}
        url = str(body.get("url") or "").strip()
        ratio = float(body.get("ratio") or 0.38)
        mcp_gateway.ensure_downloads_watcher()
        try:
            res = await asyncio.to_thread(open_and_dock_gemini, url=url, ratio=ratio)
            return res
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/gemini-dock/undock")
    async def api_gemini_dock_undock():
        from .engines.gemini_dock import undock_gemini

        return await asyncio.to_thread(undock_gemini)

    @app.post("/api/gemini-dock/focus")
    async def api_gemini_dock_focus():
        from .engines.gemini_dock import focus_gemini_window

        return await asyncio.to_thread(focus_gemini_window)

    @app.post("/api/gemini-web/ingest-latest-download")
    async def api_gemini_web_ingest_latest_download(payload: dict[str, Any] | None = None):
        body = payload or {}
        def latest_download() -> Path:
            dl_dir = Path.home() / "Downloads"
            if not dl_dir.is_dir():
                raise HTTPException(status_code=404, detail="Downloads directory not found")
            images = (p for p in dl_dir.iterdir() if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
                      and p.is_file() and p.stat().st_size >= 2048)
            newest = max(images, key=lambda p: p.stat().st_mtime, default=None)
            if newest is None:
                raise HTTPException(status_code=404, detail="下载目录里未找到图片文件")
            return newest

        newest = await asyncio.to_thread(latest_download)
        try:
            res = await ingest_gemini_web_image(
                store_db,
                cfg_store,
                project_id=str(body.get("projectId") or ""),
                session_id=str(body.get("sessionId") or ""),
                src_path=str(newest),
                note=f"手动导入最新下载图 ({newest.name})",
                broadcast=_broadcast_event,
            )
            if isinstance(res.get("snapshot"), dict):
                res["snapshot"] = _decorate_snapshot(res["snapshot"])
            return res
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/gemini-web/ingest-image")
    async def api_gemini_web_ingest_image(payload: dict[str, Any]):
        proj = _require_project(str(payload.get("projectId") or "") or None)
        session_id = str(payload.get("sessionId") or "")
        if session_id and (store_db.get_session(session_id) or {}).get("project_id") != proj["id"]:
            raise HTTPException(status_code=403, detail="Session outside project")
        root = Path(proj["root"])
        src = str(payload.get("srcPath") or "")
        if src:
            src = str(_safe_project_path(root, src))
        _safe_project_path(root, "docs/design/gemini_web_refs")
        _safe_project_path(SNAPSHOTS_DIR, proj["id"])
        try:
            res = await ingest_gemini_web_image(
                store_db,
                cfg_store,
                project_id=proj["id"],
                session_id=session_id,
                src_path=src,
                data_b64=str(payload.get("dataBase64") or ""),
                filename=str(payload.get("filename") or ""),
                note=str(payload.get("note") or ""),
                broadcast=_broadcast_event,
            )
            if isinstance(res.get("snapshot"), dict):
                res["snapshot"] = _decorate_snapshot(res["snapshot"])
            return res
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # GameCraft Phase 1: Immutable Evolution Watchdog, Local Fleet Discovery & Voice Control Plane
    from .engines.control_plane import ControlPlaneHub, register_control_plane_routes
    from .engines.evolution_watchdog import EvolutionWatchdog, resolve_evolution_source_root
    from .engines.local_fleet import LocalFleetManager

    _evo_cfg = cfg_store.load()
    _evo_cfg_root = str((_evo_cfg.model_dump() if hasattr(_evo_cfg, "model_dump") else (_evo_cfg if isinstance(_evo_cfg, dict) else {})).get("evolutionSourceRoot") or "")
    _evo_source_root = resolve_evolution_source_root(bundle_root(), SNAPSHOTS_DIR.parent, _evo_cfg_root)
    _runtime_dist_dir = frontend_dist or (bundle_root() / "frontend" / "dist")
    _evo_watchdog = EvolutionWatchdog(
        project_root=_evo_source_root,
        data_dir=SNAPSHOTS_DIR.parent,
        base_version=__version__,
    )
    _local_fleet = LocalFleetManager(
        data_dir=SNAPSHOTS_DIR.parent,
        settings_provider=lambda: (cfg_store.load().model_dump() if hasattr(cfg_store.load(), 'model_dump') else cfg_store.load()),
    )
    _control_plane = ControlPlaneHub(watchdog=_evo_watchdog, fleet=_local_fleet)
    from .engines.evolution_runner import EvolutionRunner

    _evo_runner = EvolutionRunner(
        project_root=_evo_source_root,
        watchdog=_evo_watchdog,
        fleet=_local_fleet,
        notify_ui=lambda action, pl: _control_plane.dispatch_command(action, pl, wait_ack=False, source="evolution"),
        runtime_dist_dir=_runtime_dist_dir,
    )
    app.state.control_plane = _control_plane
    if orchestrator is not None:
        orchestrator.control_plane = _control_plane
    app.state.evolution_watchdog = _evo_watchdog
    from .engines.overlay_loader import OverlayManager
    from .engines.base_upgrader import BaseUpgrader

    _overlay_mgr = OverlayManager(data_dir=SNAPSHOTS_DIR.parent)
    _base_upgrader = BaseUpgrader(
        project_root=_evo_source_root,
        watchdog=_evo_watchdog,
        fleet=_local_fleet,
        overlays=_overlay_mgr,
    )
    app.state.evolution_runner = _evo_runner
    app.state.overlay_manager = _overlay_mgr
    app.state.base_upgrader = _base_upgrader
    voice_adapter.bind_evolution(_control_plane, _evo_runner, _overlay_mgr, _base_upgrader)
    from .engines.adapters import EngineRegistry
    _engine_registry = EngineRegistry(studio_bridge=bridge, viewport_stream=viewport_stream)
    app.state.engine_registry = _engine_registry
    voice_adapter.bind_runtime(
        worker_manager=worker_manager, rules_store=rules_store,
        mcp_gateway=mcp_gateway, engine_registry=_engine_registry,
    )
    register_control_plane_routes(app, _control_plane)

    # Serve built frontend SPA & brand icon when available
    root_dir = bundle_root()
    # ═══════════════════════════════════════════════════════════════
    # Wave 1.4: Web Game Desktop Preview, Takeover, Build & Export API
    # ═══════════════════════════════════════════════════════════════
    # -- Web preview / build / export endpoints --
    from .agent.runtime.web import (
        emit_web_preview_event as _emit_web_preview_event,
        get_preview_manager as _get_web_preview_mgr,
        set_web_event_broadcaster as _set_web_event_broadcaster,
    )
    from .engines.web import (
        build_web_project as _build_web_project,
        export_web_project as _export_web_project,
        inspect_web_project as _inspect_web_project,
    )
    from .engines.web.builder import ArtifactError, resolve_artifact_dir
    from .engines.web.builder import verify_artifact_integrity as _verify_web_artifact

    _set_web_event_broadcaster(_broadcast_event)

    def _pget(proj: Any, key: str, default: str = "") -> str:
        if isinstance(proj, dict):
            return str(proj.get(key) or default)
        return str(getattr(proj, key, default) or default)

    def _resolve_web_project(project_id: str | None, *, require_web_engine: bool = False) -> tuple[Any, Path]:
        explicit_pid = str(project_id or "").strip()
        proj = _require_project(explicit_pid or None)
        if require_web_engine:
            ek = str(
                _pget(proj, "engineKind")
                or _pget(proj, "engine_kind")
                or _pget(proj, "kind")
                or "roblox"
            ).strip().lower()
            if ek not in ("web", "mini_wx", "mini_tt"):
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "ENGINE_MISMATCH",
                        "error": f"当前工程类型（{ek}）不支持 Web 构建、预览或导出。",
                    },
                )
        root = Path(_pget(proj, "root")).resolve()
        if not root.is_dir():
            raise HTTPException(status_code=404, detail=f"Project root not found: {root}")
        return proj, root

    def _safe_exports_dir(root: Path) -> Path | None:
        raw_exports = root / "exports"
        try:
            if not raw_exports.exists() or raw_exports.is_symlink() or not raw_exports.is_dir():
                return None
            root_boundary = root.resolve()
            resolved = raw_exports.resolve()
            if not resolved.is_relative_to(root_boundary):
                return None
            return resolved
        except (OSError, RuntimeError):
            return None

    def _safe_export_zip(raw_zip: str, exports_dir: Path | None) -> Path | None:
        if not raw_zip or exports_dir is None:
            return None
        try:
            cand = Path(raw_zip)
            if cand.is_symlink():
                return None
            if cand.parent != exports_dir and cand.parent.is_symlink():
                return None
            resolved = cand.resolve()
            boundary = exports_dir.resolve()
            if resolved.is_file() and boundary in resolved.parents:
                return resolved
        except (OSError, RuntimeError):
            return None
        return None

    def _recent_web_exports(exports_dir: Path | None, *, root_boundary: Path | None = None) -> list[str]:
        if exports_dir is None:
            return []
        entries: list[tuple[int, str]] = []
        try:
            if not exports_dir.is_dir() or exports_dir.is_symlink():
                return []
            boundary = exports_dir.resolve()
            if root_boundary is not None and not boundary.is_relative_to(root_boundary.resolve()):
                return []
        except (OSError, RuntimeError):
            return []
        for pat in ("*.zip", "*/*.zip"):
            try:
                it = list(exports_dir.glob(pat))
            except (OSError, RuntimeError):
                continue
            for f in it:
                try:
                    if f.is_symlink():
                        continue
                    if f.parent != exports_dir and f.parent.is_symlink():
                        continue
                    if f.is_file() and f.resolve().is_relative_to(boundary):
                        entries.append((f.stat().st_mtime_ns, str(f)))
                except (OSError, RuntimeError):
                    continue
        entries.sort(reverse=True)
        return [path for _, path in entries[:10]]

    def _recent_web_builds(root: Path, pid: str) -> list[Path]:
        builds = root / ".gamecraft" / "builds"
        try:
            if builds.resolve() != builds or not builds.is_dir():
                return []
            candidates = sorted(builds.iterdir(), reverse=True)[:10]
        except (OSError, RuntimeError):
            return []
        result = []
        for candidate in candidates:
            try:
                result.append(resolve_artifact_dir(root, candidate.name, project_id=pid))
            except ArtifactError:
                continue
        return result

    def _compose_web_state(proj: Any, root: Path) -> dict[str, Any]:
        pid = _pget(proj, "id")
        mgr = _get_web_preview_mgr()
        st = mgr.status(project_id=pid)
        insp = _inspect_web_project(root, project_id=pid)
        cur_rev = str(insp.get("sourceRevision") or "")
        running_rev = str(st.get("sourceRevision") or "")
        stale = bool(st.get("running") and cur_rev and running_rev and cur_rev != running_rev)
        safe_exports_dir = _safe_exports_dir(root)
        builds = [item.name for item in _recent_web_builds(root, pid)]
        exports = _recent_web_exports(safe_exports_dir, root_boundary=root)
        latest_art = str(st.get("latestArtifactId") or "")
        if latest_art not in builds:
            latest_art = builds[0] if builds else ""
        mem_export = _safe_export_zip(str(st.get("lastExportZipPath") or "").strip(), safe_exports_dir)
        last_export = str(mem_export) if mem_export is not None else (exports[0] if exports else "")
        return {
            **st,
            "pageConnected": bool(st.get("pageConnected", False)),
            "frameVisible": bool(st.get("frameVisible", False)),
            "focusOwner": str(st.get("focusOwner") or "none"),
            "userTakenOver": bool(st.get("userTakenOver", st.get("focusOwner") == "user")),
            "lastClientAckSeq": int(st.get("lastClientAckSeq") or 0),
            "projectName": _pget(proj, "name"),
            "projectKind": _pget(proj, "kind"),
            "projectRoot": str(root),
            "hasIndexHtml": bool(insp.get("hasIndexHtml") or (root / "index.html").is_file()),
            "fileCount": int(insp.get("fileCount") or 0),
            "currentSourceRevision": cur_rev,
            "stale": stale,
            "latestArtifactId": latest_art,
            "lastExportZipPath": last_export,
            "recentBuilds": builds,
            "recentExports": exports,
        }

    @app.get("/api/web/state")
    async def api_web_state(projectId: str | None = None):
        proj, root = _resolve_web_project(projectId)
        return await asyncio.to_thread(_compose_web_state, proj, root)

    @app.get("/api/web/preview/status")
    async def api_web_preview_status(projectId: str | None = None):
        proj, root = _resolve_web_project(projectId)
        return await asyncio.to_thread(_compose_web_state, proj, root)

    @app.post("/api/web/build")
    async def api_web_build(body: dict[str, Any] = Body(default={})):
        proj, root = _resolve_web_project(body.get("projectId"), require_web_engine=True)
        pid = _pget(proj, "id")
        mgr = _get_web_preview_mgr()
        seq = mgr.next_build_seq(project_id=pid)
        built = await asyncio.to_thread(_build_web_project, root, project_id=pid)
        mgr.record_build(project_id=pid, build_result=built, build_seq=seq)
        _emit_web_preview_event(pid, "build" if built.get("ok") else "build_failed", root=root)
        state = await asyncio.to_thread(_compose_web_state, proj, root)
        return {"ok": bool(built.get("ok")), "build": built, "state": state}

    @app.post("/api/web/preview/start")
    async def api_web_preview_start(body: dict[str, Any] = Body(default={})):
        proj, root = _resolve_web_project(body.get("projectId"), require_web_engine=True)
        pid = _pget(proj, "id")
        mgr = _get_web_preview_mgr()
        artifact_id = str(body.get("artifactId") or "").strip()
        auto_build = bool(body.get("autoBuild", True))
        force_reload = bool(body.get("forceReload", False))
        source_rev = ""
        artifact_dig = ""
        if artifact_id:
            try:
                serve_dir = await asyncio.to_thread(resolve_artifact_dir, root, artifact_id, project_id=pid)
            except ArtifactError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        build_seq, control_epoch = mgr.begin_start_intent(project_id=pid)
        if artifact_id:
            intact, mf, err_msg = await asyncio.to_thread(_verify_web_artifact, serve_dir)
            if not intact:
                raise HTTPException(status_code=400, detail=f"Invalid build artifact: {err_msg}")
            source_rev = str(mf.get("sourceRevision") or "")
            artifact_dig = str(mf.get("artifactDigest") or "")
        else:
            existing = [] if auto_build else await asyncio.to_thread(_recent_web_builds, root, pid)
            if existing:
                serve_dir = existing[0]
                intact, mf, err_msg = await asyncio.to_thread(_verify_web_artifact, serve_dir)
                if intact:
                    artifact_id = serve_dir.name
                    source_rev = str(mf.get("sourceRevision") or "")
                    artifact_dig = str(mf.get("artifactDigest") or "")
            if auto_build or not artifact_id:
                built = await asyncio.to_thread(_build_web_project, root, project_id=pid)
                mgr.record_build(project_id=pid, build_result=built, build_seq=build_seq)
                if not built.get("ok"):
                    _emit_web_preview_event(pid, "build_failed", root=root)
                    state = await asyncio.to_thread(_compose_web_state, proj, root)
                    return {"ok": False, "error": built.get("error") or "Web build failed", "build": built, "state": state}
                artifact_id = str(built["artifactId"])
                source_rev = str(built.get("sourceRevision") or "")
                artifact_dig = str(built.get("artifactDigest") or "")
                serve_dir = Path(built["snapshotDir"])
        started = mgr.start(
            project_id=pid,
            serve_dir=serve_dir,
            artifact_id=artifact_id,
            source_revision=source_rev,
            artifact_digest=artifact_dig,
            build_seq=build_seq,
            expected_control_epoch=control_epoch,
            force_reload=force_reload,
        )
        state = await asyncio.to_thread(_compose_web_state, proj, root)
        if not started.get("ok"):
            return {
                "ok": False,
                "code": started.get("code") or "STALE_REVISION",
                "error": started.get("error") or "Preview start was invalidated.",
                "preview": started,
                "state": state,
            }
        _emit_web_preview_event(pid, "start", root=root)
        return {"ok": True, "preview": started, "state": state}

    @app.post("/api/web/preview/reload")
    async def api_web_preview_reload(body: dict[str, Any] = Body(default={})):
        return await api_web_preview_start({**body, "artifactId": "", "autoBuild": True, "forceReload": True})

    @app.post("/api/web/preview/stop")
    async def api_web_preview_stop(body: dict[str, Any] = Body(default={})):
        proj, root = _resolve_web_project(body.get("projectId"))
        pid = _pget(proj, "id")
        mgr = _get_web_preview_mgr()
        stopped = mgr.stop(project_id=pid)
        _emit_web_preview_event(pid, "stop", root=root)
        state = await asyncio.to_thread(_compose_web_state, proj, root)
        return {"ok": True, "preview": stopped, "state": state}

    @app.post("/api/web/preview/takeover")
    async def api_web_preview_takeover(body: dict[str, Any] = Body(default={})):
        proj, root = _resolve_web_project(body.get("projectId"))
        pid = _pget(proj, "id")
        mgr = _get_web_preview_mgr()
        if "takenOver" in body:
            taken_over = body.get("takenOver")
            if not isinstance(taken_over, bool):
                raise HTTPException(status_code=400, detail="takenOver must be a boolean")
            reason = str(body.get("reason") or "")
            if hasattr(mgr, "set_user_takeover"):
                res = mgr.set_user_takeover(project_id=pid, taken_over=taken_over, reason=reason)
            else:
                res = mgr.takeover(project_id=pid, owner="user" if taken_over else "none")
        else:
            owner = str(body.get("owner") or "user").strip().lower()
            if owner == "none" and body.get("expectedEpoch") is not None:
                res = mgr.release_input(project_id=pid, expected_epoch=int(body["expectedEpoch"]))
            else:
                res = mgr.takeover(project_id=pid, owner=owner)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=str(res.get("error") or "Invalid takeover owner"))
        _emit_web_preview_event(pid, "takeover", root=root)
        state = await asyncio.to_thread(_compose_web_state, proj, root)
        return {"ok": True, "takeover": res, "state": state}

    @app.post("/api/web/preview/open-window")
    async def api_web_preview_open_window(body: dict[str, Any] = Body(default={})):
        proj, root = _resolve_web_project(body.get("projectId"))
        pid = _pget(proj, "id")
        mgr = _get_web_preview_mgr()
        st = mgr.status(project_id=pid)
        if not st.get("running"):
            start_res = await api_web_preview_start({"projectId": pid, "autoBuild": True})
            if not start_res.get("ok"):
                return start_res
        opened = mgr.open_isolated_window(project_id=pid)
        _emit_web_preview_event(pid, "open_window", root=root)
        state = await asyncio.to_thread(_compose_web_state, proj, root)
        return {"ok": bool(opened.get("ok")), "window": opened, "state": state}

    @app.post("/api/web/export")
    async def api_web_export(body: dict[str, Any] = Body(default={})):
        proj, root = _resolve_web_project(body.get("projectId"), require_web_engine=True)
        pid = _pget(proj, "id")
        mgr = _get_web_preview_mgr()
        artifact_id = str(body.get("artifactId") or "").strip()
        # The builder owns path, project and integrity checks. Never join a
        # caller-supplied artifact ID here or read the snapshot a second time.
        res = await asyncio.to_thread(_export_web_project, root, artifact_id=artifact_id, project_id=pid)
        if res.get("ok") and res.get("exportZipPath"):
            mgr.record_export(project_id=pid, zip_path=str(res["exportZipPath"]))
            _emit_web_preview_event(pid, "export", root=root)
        state = await asyncio.to_thread(_compose_web_state, proj, root)
        response = {"ok": bool(res.get("ok")), "export": res, "state": state}
        if not res.get("ok"):
            response.update(code=res.get("code"), error=res.get("error"))
        return response

    @app.post("/api/web/export/open-dir")
    @_disk_endpoint
    def api_web_export_open_dir(body: dict[str, Any] = Body(default={})):
        proj, root = _resolve_web_project(body.get("projectId"))
        pid = _pget(proj, "id")
        safe_exports_dir = _safe_exports_dir(root)
        target = safe_exports_dir if safe_exports_dir is not None else root.resolve()
        explicit_zip = str(body.get("exportZipPath") or "").strip()
        if explicit_zip:
            chosen = _safe_export_zip(explicit_zip, safe_exports_dir)
            if chosen is not None:
                target = chosen.parent
        else:
            st = _get_web_preview_mgr().status(project_id=pid)
            chosen = _safe_export_zip(str(st.get("lastExportZipPath") or "").strip(), safe_exports_dir)
            if chosen is None:
                recent = _recent_web_exports(safe_exports_dir, root_boundary=root)
                chosen = _safe_export_zip(recent[0], safe_exports_dir) if recent else None
            if chosen is not None:
                target = chosen.parent
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif os.name == "nt":
                os.startfile(str(target))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to open export directory: {exc}")
        return {"ok": True, "path": str(target)}

    @app.get("/api/web/logs")
    async def api_web_logs(projectId: str | None = None, limit: int = 50):
        proj, _root = _resolve_web_project(projectId)
        return _get_web_preview_mgr().logs(project_id=_pget(proj, "id"), limit=limit)

    app.include_router(
        create_stage2_ui_router(
            cfg_store,
            data_dir=Path(cfg_store.path).resolve().parent,
            mcp_manager=ui_mcp_manager,
            mcp_manager_getter=lambda: getattr(orchestrator, "_mcp_client_manager", None),
        )
    )
    app.include_router(create_stage3_pipelines_router(cfg_store))
    _stage4_data_dir = Path(cfg_store.path).resolve().parent
    app.include_router(create_stage4_onboarding_router(cfg_store, data_dir=_stage4_data_dir))
    try:
        from .api_stage4_godot import create_stage4_godot_router
    except ImportError:  # pragma: no cover - optional until Stage 4A module lands
        create_stage4_godot_router = None  # type: ignore[assignment]
    if create_stage4_godot_router is not None:
        app.include_router(create_stage4_godot_router(cfg_store, data_dir=_stage4_data_dir))

    brand_png = root_dir / "assets" / "gamecraft_app.png"

    @app.get("/icon.png")
    async def serve_brand_icon():
        dist_icon = (frontend_dist or (root_dir / "frontend" / "dist")) / "icon.png"
        target_icon = dist_icon if dist_icon.is_file() else brand_png
        if not target_icon.is_file():
            raise HTTPException(status_code=404, detail="Icon not found")
        return FileResponse(str(target_icon), media_type="image/png", headers={"Cache-Control": "no-store"})

    dist = frontend_dist or (root_dir / "frontend" / "dist")

    def _active_dist_dir() -> Path:
        slot = _evo_watchdog.get_active_frontend_dist()
        return slot if (slot is not None and (slot / "index.html").is_file()) else dist

    if dist.is_dir() or _active_dist_dir().is_dir():
        @app.get("/assets/{asset_path:path}")
        async def serve_asset(asset_path: str):
            base = (_active_dist_dir() / "assets").resolve()
            cur = (base / asset_path).resolve()
            if (cur == base or base in cur.parents) and cur.is_file():
                return FileResponse(str(cur))
            raise HTTPException(status_code=404, detail="Asset not found")

        @app.get("/")
        async def serve_index():
            idx_path = _active_dist_dir() / "index.html"
            if not idx_path.is_file():
                raise HTTPException(status_code=404, detail="index.html not found")
            tok = get_local_auth_token()
            html_text = await asyncio.to_thread(idx_path.read_text, encoding="utf-8")
            meta_tag = f'<meta name="gc-auth-token" content="{html.escape(tok, quote=True)}">'
            if "<head>" in html_text:
                html_text = html_text.replace("<head>", f"<head>\n    {meta_tag}", 1)
            elif re.search(r"<head\b[^>]*>", html_text, flags=re.IGNORECASE):
                html_text = re.sub(r"(<head\b[^>]*>)", rf"\1\n    {meta_tag}", html_text, count=1, flags=re.IGNORECASE)
            resp = HTMLResponse(content=html_text, headers={"Cache-Control": "no-store"})
            resp.set_cookie(
                key="gc_token",
                value=tok,
                path="/",
                samesite="strict",
                httponly=True,
            )
            return resp

    return app


_LAZY_APP: FastAPI | None = None


def __getattr__(name: str) -> Any:
    global _LAZY_APP
    if name == "app":
        if _LAZY_APP is None:
            _LAZY_APP = create_app()
        return _LAZY_APP
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
