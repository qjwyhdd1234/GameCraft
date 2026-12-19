"""Main Agent toolchain registration & dispatcher for Batches 2-6 (M3/M4 Creator Workbench)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from ..engines.adaptive_builder import AdaptiveBuildManager
from ..engines.asset_vfx_workbench import AssetWorkbenchManager, VfxWorkbenchManager
from ..engines.map_editor import MapEditorEngine, scatter_arguments
from ..engines.multi_engine_adapter import MultiEngineCommandRouter, check_engine_capability
from ..engines.playable_template import PlaytestTuningManager

CREATOR_WORKBENCH_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "map_editor_action",
        "description": "Map editor & asset library: state, search_assets, lock, road, place, scatter_estimate, scatter_apply, undo, save_preset, place_preset.",
        "parameters": {"type": "object", "properties": {"action": {"type": "string"}, "payload": {"type": "object"}}, "required": ["action"]},
    },
    {
        "name": "playable_loop_action",
        "description": "Playable template & live feel tuning: templates, create, deploy, tune, variant, commit, discard, observe.",
        "parameters": {"type": "object", "properties": {"action": {"type": "string"}, "session_id": {"type": "string"}, "payload": {"type": "object"}}, "required": ["action"]},
    },
    {
        "name": "asset_workbench_action",
        "description": "Modeling workbench: list_drafts, create_draft, replace_in_place, rollback.",
        "parameters": {"type": "object", "properties": {"action": {"type": "string"}, "payload": {"type": "object"}}, "required": ["action"]},
    },
    {
        "name": "vfx_workbench_action",
        "description": "Layered VFX editor: list_presets, preview_offline, update_layer, attach_to_socket.",
        "parameters": {"type": "object", "properties": {"action": {"type": "string"}, "vfx_id": {"type": "string"}, "layer_id": {"type": "string"}, "payload": {"type": "object"}}, "required": ["action"]},
    },
    {
        "name": "multi_engine_command",
        "description": "Multi-engine adapter (Roblox & Godot): capabilities, check, godot_fixture, execute_spoken.",
        "parameters": {"type": "object", "properties": {"action": {"type": "string"}, "engine": {"type": "string"}, "utterance": {"type": "string"}, "operation": {"type": "string"}, "session_id": {"type": "string"}}, "required": ["action"]},
    },
    {
        "name": "m4_adaptive_action",
        "description": "M4 creative card, strategy comparison & time-boxed build: upsert_card, evaluate_expansion, compare_strategies, run_build, rollback_run.",
        "parameters": {"type": "object", "properties": {"action": {"type": "string"}, "payload": {"type": "object"}}, "required": ["action"]},
    },
]

CREATOR_WORKBENCH_TOOL_NAMES = frozenset(t["name"] for t in CREATOR_WORKBENCH_TOOL_SCHEMAS)


@lru_cache(maxsize=32)
def workbench_service(manager: type, data_dir: Path):
    """Share state and operation locks between HTTP and Agent calls for this workspace."""
    return manager(data_dir)


async def _exec_map_editor(action: str, payload: dict[str, Any], data_dir: Path, bridge: Any) -> dict[str, Any]:
    me = workbench_service(MapEditorEngine, data_dir)
    if action == "state":
        return {"ok": True, "state": me.snapshot_state()}
    if action == "search_assets":
        return {"ok": True, "assets": me.library.search_assets(str(payload.get("query") or ""), str(payload.get("category") or ""))}
    if action == "road":
        return me.register_road_corridor(str(payload.get("id") or payload.get("name") or "road"), list(payload.get("points") or []), float(payload.get("width") or 12.0))
    if action == "scatter_estimate":
        return me.estimate_scatter(**scatter_arguments(payload))
    if action == "lock":
        return await me.set_locks(bridge, payload.get("studioId"), list(payload.get("objects") or []), locked=bool(payload.get("locked", True)))
    if action == "place":
        return await me.place_asset(bridge, asset_id=str(payload.get("assetId") or "camp_tent"), pos=list(payload.get("pos") or [0, 0, 0]), layer=str(payload.get("layer") or "default"),
                                    rot_y=float(payload.get("rotY", 0)), scale=float(payload.get("scale", 1)),
                                    locked=bool(payload.get("locked")), snap_to_ground=bool(payload.get("snapToGround", True)),
                                    name=str(payload.get("name") or ""))
    if action == "scatter_apply":
        return await me.scatter_region(bridge, **scatter_arguments(payload))
    if action == "undo":
        return await me.undo_last_batch(bridge, payload.get("batchId"), skip_conflicts=bool(payload.get("skipConflicts", False)))
    if action == "save_preset":
        return me.library.save_preset(str(payload.get("name") or "camp_preset"), list(payload.get("items") or []), list(payload.get("tags") or []))
    if action == "place_preset":
        return await me.place_preset(bridge, preset_id=str(payload.get("presetId") or ""), anchor_pos=list(payload.get("anchorPos") or [0, 0, 0]))
    return {"ok": False, "error": f"unknown map_editor_action: {action}"}


async def _exec_playable(action: str, sid: str, payload: dict[str, Any], data_dir: Path, bridge: Any) -> dict[str, Any]:
    pm = workbench_service(PlaytestTuningManager, data_dir)
    if action == "templates":
        return {"ok": True, "templates": pm.list_templates(), "sessions": pm.list_sessions()}
    if action == "create":
        return pm.create_session(template_id=str(payload.get("templateId") or "rainy_night_wayfinding"), idea=str(payload.get("idea") or ""), choices=dict(payload.get("choices") or payload.get("scopingAnswers") or {}))
    if action == "deploy":
        return await pm.deploy_playable(bridge, sid)
    if action == "tune":
        return await pm.tune_live_feel(bridge, sid, dict(payload.get("patch") or payload))
    if action == "variant":
        return await pm.compare_feel_variant(bridge, sid, str(payload.get("variant") or "responsive"))
    if action == "commit":
        return await pm.commit_live_selection(bridge, sid, list(payload.get("keys") or []))
    if action == "discard":
        return await pm.discard_uncommitted(bridge, sid)
    if action == "observe":
        return pm.record_observation(sid, understood_goal_sec=payload.get("understoodGoalSec"), completed=bool(payload.get("completed", False)), retries=int(payload.get("retries") or 0), notes=str(payload.get("notes") or ""))
    return {"ok": False, "error": f"unknown playable_loop_action: {action}"}


async def _exec_asset_vfx(name: str, action: str, args: dict[str, Any], payload: dict[str, Any], data_dir: Path, bridge: Any) -> dict[str, Any]:
    if name == "asset_workbench_action":
        aw = workbench_service(AssetWorkbenchManager, data_dir)
        if action == "list_drafts":
            return {"ok": True, "drafts": aw.list_drafts()}
        if action == "create_draft":
            return {"ok": True, "draft": aw.create_asset_draft(name=str(payload.get("name") or "Asset"), category=str(payload.get("category") or "props"), dimensions=list(payload.get("dimensions") or [1.4, 2.8, 1.4]), color_hex=str(payload.get("colorHex") or "#c8a97e"), vfx_sockets=list(payload.get("vfxSockets") or []))}
        if action == "replace_in_place":
            return await aw.replace_in_place(bridge, target_object_ids=list(payload.get("targetObjectIds") or []), draft_id=str(payload.get("draftId") or ""), scope=str(payload.get("scope") or "instance_only"), register_to_library=bool(payload.get("registerToLibrary", False)), library=workbench_service(MapEditorEngine, data_dir).library)
        if action == "rollback":
            return await aw.rollback_replacement(bridge, replacement_id=payload.get("replacementId"))
        return {"ok": False, "error": f"unknown asset_workbench_action: {action}"}
    vw = workbench_service(VfxWorkbenchManager, data_dir)
    vid = str(args.get("vfx_id") or payload.get("vfxId") or "wind_lantern_flame")
    lid = str(args.get("layer_id") or payload.get("layerId") or "")
    if action == "list_presets":
        return {"ok": True, "presets": vw.list_presets()}
    if action == "preview_offline":
        return vw.preview_offline(vid)
    if action == "update_layer":
        return vw.update_vfx_layer(vid, lid, dict(payload.get("patch") or payload))
    if action == "attach_to_socket":
        return await vw.attach_vfx_to_socket(bridge, vfx_id=vid, target_object_id=str(payload.get("targetObjectId") or ""), socket_name=str(payload.get("socketName") or "lantern_flame"), register_to_library=bool(payload.get("registerToLibrary", False)), asset_name=payload.get("assetName"), library=workbench_service(MapEditorEngine, data_dir).library)
    return {"ok": False, "error": f"unknown vfx_workbench_action: {action}"}


async def execute_creator_workbench_tool(
    name: str, args: dict[str, Any], *, data_dir: Path, studio_bridge: Any = None,
) -> dict[str, Any]:
    action = str(args.get("action") or "").strip().lower()
    payload = dict(args.get("payload") or {})
    try:
        if name == "map_editor_action":
            return await _exec_map_editor(action, payload, data_dir, studio_bridge)
        if name == "playable_loop_action":
            sid = str(args.get("session_id") or payload.get("sessionId") or "")
            return await _exec_playable(action, sid, payload, data_dir, studio_bridge)
        if name in ("asset_workbench_action", "vfx_workbench_action"):
            return await _exec_asset_vfx(name, action, args, payload, data_dir, studio_bridge)
        if name == "multi_engine_command":
            rt = MultiEngineCommandRouter(data_dir, roblox_bridge=studio_bridge)
            eng = str(args.get("engine") or payload.get("engine") or "godot")
            if action == "capabilities":
                return rt.capabilities()
            if action == "check":
                return check_engine_capability(eng, str(args.get("operation") or payload.get("operation") or ""))
            if action == "godot_fixture":
                p = rt.reset_godot_fixture()
                return {"ok": True, "scenePath": str(p), "objects": rt.godot.list_objects()}
            if action == "execute_spoken":
                return await rt.execute_spoken_command(engine_id=eng, utterance=str(args.get("utterance") or payload.get("utterance") or ""), session_id=str(args.get("session_id") or payload.get("sessionId") or "default"))
            return {"ok": False, "error": f"unknown multi_engine_command: {action}"}
        if name == "m4_adaptive_action":
            m4 = workbench_service(AdaptiveBuildManager, data_dir)
            if action == "upsert_card":
                return {"ok": True, "card": m4.cards.upsert_card(project_id=str(payload.get("projectId") or "default"), player_role=str(payload.get("playerRole") or ""), core_loop=str(payload.get("coreLoop") or ""), target_emotion=str(payload.get("targetEmotion") or ""), unique_rule=str(payload.get("uniqueRule") or ""), must_preserve=list(payload.get("mustPreserve") or []))}
            if action == "evaluate_expansion":
                return m4.cards.evaluate_expansion(str(payload.get("projectId") or "default"), str(payload.get("proposal") or ""), list(payload.get("touches") or []))
            if action == "compare_strategies":
                return m4.ledger.compare_strategies(task_type=str(payload.get("taskType") or "camp_playable"), model_id=payload.get("modelId"))
            if action == "run_build":
                return m4.run_timeboxed_build(project_id=str(payload.get("projectId") or "default"), model_id=str(payload.get("modelId") or "gemini-pro"), task_type=str(payload.get("taskType") or "camp_playable"), task_profile=str(payload.get("taskProfile") or "new_project_with_track_record"), modules=list(payload.get("modules") or []), original_snapshot=dict(payload.get("originalSnapshot") or {}), budget=payload.get("budget"), requested_actions=list(payload.get("requestedActions") or []))
            if action == "rollback_run":
                return m4.rollback_to_original(str(payload.get("runId") or ""))
            return {"ok": False, "error": f"unknown m4_adaptive_action: {action}"}
        return {"ok": False, "error": f"unknown creator workbench tool: {name}"}
    except Exception as exc:
        return {"ok": False, "error": "creator_workbench_tool_error", "detail": str(exc)}
