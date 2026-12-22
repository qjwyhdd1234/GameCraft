"""Main Agent toolchain registration & dispatcher for Batches 2-6 (M3/M4 Creator Workbench)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from ..engines.adaptive_builder import AdaptiveBuildManager
from ..engines.asset_vfx_workbench import AssetWorkbenchManager, VfxWorkbenchManager
from ..engines.creation_flow import CreationFlowManager
from ..engines.map_editor import MapEditorEngine, scatter_request
from ..engines.multi_engine_adapter import MultiEngineCommandRouter, check_engine_capability
from ..engines.playable_template import PlaytestTuningManager

CREATOR_WORKBENCH_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "map_editor_action",
        "description": "Map editor & asset library: catalog, state, search_assets, lock, road, place, scatter_estimate, scatter_apply, undo, undo_batches, redo, save_preset, place_preset, sculpt_terrain, undo_terrain, inspect_terrain_region, find_buildable_areas, spatial_probe, validate_spatial, apply_atmosphere, manage_layer, handoff_context.",
        "parameters": {"type": "object", "properties": {"action": {"type": "string"}, "payload": {"type": "object"}}, "required": ["action"]},
    },
    {
        "name": "playable_loop_action",
        "description": "Playable template & live feel tuning: templates, create, deploy, tune, variant, commit, discard, observe, recover.",
        "parameters": {"type": "object", "properties": {"action": {"type": "string"}, "session_id": {"type": "string"}, "payload": {"type": "object"}}, "required": ["action"]},
    },
    {
        "name": "asset_workbench_action",
        "description": "Modeling workbench: catalog, list_drafts, create_draft, replace_in_place, rollback, save_version, list_versions, restore_version, diff_versions, set_version_lock, set_manual_overlay, get_manual_overlay, clear_manual_overlay, generate_parametric_prop, update_material, apply_material_preset, configure_rig, validate_rig, configure_damage_states, export_roundtrip, import_roundtrip, audit_quality, tree_presets, configure_tree, voice_tune_tree.",
        "parameters": {"type": "object", "properties": {"action": {"type": "string"}, "payload": {"type": "object"}}, "required": ["action"]},
    },
    {
        "name": "vfx_workbench_action",
        "description": "Layered VFX editor: catalog, list_presets, create_preset, preview_offline, update_layer, attach_to_socket, list_mounts, set_mount_enabled, detach_mount, configure_timeline, add_timeline_cue, preview_timeline, bind_event, list_event_bindings, build_event_luau, export_bundle, import_bundle, clone_preset, batch_attach, audit_budget.",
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
    {
        "name": "creation_flow_action",
        "description": "Flexible non-linear creation flow & bidirectional cross-workbench handoff: catalog, state, world_state_snapshot, inspect_instance_spatial, verify_instance_constraints, instance_edit_history, start_flow, promote_to_map, extract_from_map, writeback_to_map, undo_instance_edit, rebind_studio_session, attach_vfx_sync, bind_concept.",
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
        live_b = bridge if (bridge is not None and (not callable(getattr(bridge, "has_live_connection", None)) or bridge.has_live_connection())) else None
        return await scatter_request(me, payload, bridge=live_b)
    if action == "lock":
        return await me.set_locks(bridge, payload.get("studioId"), list(payload.get("objects") or []), locked=bool(payload.get("locked", True)))
    if action == "place":
        res = await me.place_asset(bridge, asset_id=str(payload.get("assetId") or "camp_tent"), pos=list(payload.get("pos") or [0, 0, 0]), layer=str(payload.get("layer") or "default"),
                                   rot_y=float(payload.get("rotY", 0)), scale=float(payload.get("scale", 1)),
                                   locked=bool(payload.get("locked")), snap_to_ground=bool(payload.get("snapToGround", True)),
                                   name=str(payload.get("name") or ""))
        if isinstance(res, dict) and res.get("ok"):
            from ..engines.creation_flow import CreationFlowManager, link_map_placement_result
            cf = workbench_service(CreationFlowManager, data_dir)
            link_map_placement_result(cf, me, res, project_id=str(payload.get("projectId") or ""))
        return res
    if action == "scatter_apply":
        res = await scatter_request(me, payload, apply=True, bridge=bridge)
        if isinstance(res, dict) and res.get("ok"):
            from ..engines.creation_flow import CreationFlowManager, link_placed_map_objects
            cf = workbench_service(CreationFlowManager, data_dir)
            link_placed_map_objects(cf, me, res, project_id=str(payload.get("projectId") or ""))
        return res
    if action == "undo":
        return await me.undo_last_batch(bridge, payload.get("batchId"), skip_conflicts=bool(payload.get("skipConflicts", False)))
    if action == "save_preset":
        return me.library.save_preset(str(payload.get("name") or "camp_preset"), list(payload.get("items") or []), list(payload.get("tags") or []))
    if action == "place_preset":
        res = await me.place_preset(bridge, preset_id=str(payload.get("presetId") or ""), anchor_pos=list(payload.get("anchorPos") or [0, 0, 0]))
        if isinstance(res, dict) and res.get("ok"):
            from ..engines.creation_flow import CreationFlowManager, link_map_placement_result
            cf = workbench_service(CreationFlowManager, data_dir)
            link_map_placement_result(cf, me, res, project_id=str(payload.get("projectId") or ""))
        return res
    if action == "catalog":
        return me.get_catalog()
    if action == "sculpt_terrain":
        return await me.sculpt_terrain(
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
    if action == "undo_terrain":
        return await me.undo_terrain_op(bridge, payload.get("opId"), project_id=str(payload.get("projectId") or ""))
    if action == "inspect_terrain_region":
        return me.inspect_terrain_region(
            region=payload.get("region"),
            project_id=str(payload.get("projectId") or ""),
        )
    if action == "find_buildable_areas":
        live_b = bridge if (bridge is not None and (not callable(getattr(bridge, "has_live_connection", None)) or bridge.has_live_connection())) else None
        return await me.find_buildable_areas_live(
            live_b,
            center=payload.get("center") or payload.get("near"),
            search_radius=float(payload.get("searchRadius", 60.0)),
            min_size=payload.get("minSize"),
            avoid=payload.get("avoid"),
            limit=int(payload.get("limit", 5)),
            step=float(payload.get("step", 8.0)),
            max_slope=float(payload.get("maxSlope", 15.0)),
        )
    if action == "spatial_probe":
        live_b = bridge if (bridge is not None and (not callable(getattr(bridge, "has_live_connection", None)) or bridge.has_live_connection())) else None
        return await me.probe_spatial_points(
            live_b,
            points=payload.get("points"),
            los_from=payload.get("losFrom"),
            los_to=payload.get("losTo"),
            clearance_height=float(payload.get("clearanceHeight", 8.0)),
            exclude_object_ids=payload.get("excludeObjectIds"),
        )
    if action == "validate_spatial":
        return me.validate_spatial_layout(
            min_clearance=float(payload.get("minClearance", 4.0)),
            max_ground_gap=float(payload.get("maxGroundGap", 1.5)),
        )
    if action == "apply_atmosphere":
        return await me.apply_atmosphere_preset(
            bridge,
            str(payload.get("presetId") or "rainy_night_camp"),
            overrides=payload.get("overrides"),
        )
    if action == "manage_layer":
        return me.manage_layer(
            str(payload.get("layerName") or "default"),
            visible=payload.get("visible"),
            locked=payload.get("locked"),
        )
    if action == "undo_batches":
        return await me.undo_batches(
            bridge,
            batch_ids=payload.get("batchIds"),
            count=int(payload.get("count", 1)),
            skip_conflicts=bool(payload.get("skipConflicts", False)),
            force=bool(payload.get("force", False)),
        )
    if action == "redo":
        return await me.redo_last_batch(bridge)
    if action == "handoff_context":
        return me.handoff_object_context(str(payload.get("objectId") or ""))
    return {"ok": False, "error": f"unknown map_editor_action: {action}"}


async def _exec_playable(action: str, sid: str, payload: dict[str, Any], data_dir: Path, bridge: Any) -> dict[str, Any]:
    pm = workbench_service(PlaytestTuningManager, data_dir)
    if action == "templates":
        return {"ok": True, "templates": pm.list_templates(), "sessions": pm.list_sessions()}
    if action == "create":
        return pm.create_session(
            template_id=str(payload.get("templateId") or "rainy_night_wayfinding"),
            idea=str(payload.get("idea") or ""),
            choices=dict(payload.get("choices") or payload.get("scopingAnswers") or {}),
            studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
            project_id=str(payload.get("projectId") or ""),
        )
    if action == "deploy":
        return await pm.deploy_playable(
            bridge,
            sid,
            project_id=str(payload.get("projectId") or ""),
            expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
        )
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
    if action == "recover":
        return await pm.recover_session(
            sid,
            bridge=bridge,
            project_id=str(payload.get("projectId") or ""),
            expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
        )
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
        if action == "catalog":
            return aw.get_catalog()
        if action == "save_version":
            return aw.save_version(
                str(payload.get("draftId") or ""),
                label=str(payload.get("label") or ""),
                note=str(payload.get("note") or ""),
                author=str(payload.get("author") or "user"),
                parts=payload.get("parts"),
                scale_xyz=payload.get("scaleXYZ"),
                tint_hex=str(payload.get("tintHex") or ""),
                vfx_sockets=payload.get("vfxSockets"),
                expected_version_id=str(payload.get("expectedVersionId") or ""),
            )
        if action == "set_manual_overlay":
            return aw.set_manual_overlay(
                str(payload.get("draftId") or ""),
                payload.get("overlay") if isinstance(payload.get("overlay"), dict) else payload,
                merge=bool(payload.get("merge", False)),
            )
        if action == "get_manual_overlay":
            return aw.get_manual_overlay(str(payload.get("draftId") or ""))
        if action == "clear_manual_overlay":
            return aw.clear_manual_overlay(str(payload.get("draftId") or ""))
        if action == "generate_parametric_prop":
            return aw.generate_parametric_prop_draft(
                preset_id=str(payload.get("presetId") or "cabin"),
                params=payload.get("params") if isinstance(payload.get("params"), dict) else None,
                draft_id=str(payload.get("draftId") or ""),
                name=str(payload.get("name") or ""),
                palette_id=str(payload.get("paletteId") or ""),
            )
        if action == "list_versions":
            return aw.list_versions(str(payload.get("draftId") or ""))
        if action == "restore_version":
            return aw.restore_version(str(payload.get("draftId") or ""), str(payload.get("versionId") or ""), force=bool(payload.get("force", False)))
        if action == "diff_versions":
            return aw.diff_versions(str(payload.get("draftId") or ""), str(payload.get("fromVersionId") or ""), str(payload.get("toVersionId") or ""))
        if action == "set_version_lock":
            return aw.set_version_lock(str(payload.get("draftId") or ""), bool(payload.get("locked", True)), reason=str(payload.get("reason") or ""))
        if action == "update_material":
            return aw.update_material_profile(
                str(payload.get("draftId") or ""),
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
        if action == "apply_material_preset":
            return aw.apply_material_preset(
                str(payload.get("draftId") or ""),
                str(payload.get("presetId") or "brushed_steel"),
                material_id=str(payload.get("materialId") or "primary"),
                target_part=str(payload.get("targetPart") or ""),
                object_id=str(payload.get("objectId") or ""),
            )
        if action == "configure_rig":
            return aw.configure_rig_and_sockets(
                str(payload.get("draftId") or ""),
                rig_type=str(payload.get("rigType") or ""),
                bones=payload.get("bones"),
                sockets=payload.get("sockets"),
            )
        if action == "validate_rig":
            return aw.validate_rig_integrity(str(payload.get("draftId") or ""))
        if action == "configure_damage_states":
            return aw.configure_damage_states(str(payload.get("draftId") or ""), list(payload.get("states") or []))
        if action == "export_roundtrip":
            return aw.export_roundtrip_package(str(payload.get("draftId") or ""), fmt=str(payload.get("format") or "json_bundle"), include_versions=bool(payload.get("includeVersions", True)))
        if action == "import_roundtrip":
            return aw.import_roundtrip_package(dict(payload.get("package") or {}), overwrite_draft_id=str(payload.get("overwriteDraftId") or ""))
        if action == "audit_quality":
            return aw.audit_asset_quality(str(payload.get("draftId") or ""))
        if action == "tree_presets":
            return aw.list_tree_presets()
        if action in ("configure_tree", "voice_tune_tree"):
            return aw.configure_parametric_tree(
                draft_id=str(payload.get("draftId") or ""),
                name=str(payload.get("name") or ""),
                species=str(payload.get("species") or ""),
                recipe_patch=payload.get("recipe") if isinstance(payload.get("recipe"), dict) else None,
                voice_utterance=str(payload.get("voiceUtterance") or payload.get("utterance") or ""),
                lod_level=payload.get("lodLevel"),
            )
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
        cf = workbench_service(CreationFlowManager, data_dir)
        cf._reload_if_changed()
        return await vw.attach_vfx_to_socket(
            bridge,
            vfx_id=vid,
            target_object_id=str(payload.get("targetObjectId") or ""),
            socket_name=str(payload.get("socketName") or "lantern_flame"),
            register_to_library=bool(payload.get("registerToLibrary", False)),
            asset_name=payload.get("assetName"),
            library=workbench_service(MapEditorEngine, data_dir).library,
            layers=payload.get("layers"),
            expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
            expected_project_id=str(payload.get("projectId") or payload.get("expectedProjectId") or ""),
            instance_refs=payload.get("instanceRefs") if isinstance(payload.get("instanceRefs"), dict) else cf._state.get("instanceRefs"),
            attach_part_name=str(payload.get("attachPartName") or ""),
            local_offset=payload.get("localOffset") if isinstance(payload.get("localOffset"), list) else None,
        )
    if action == "list_mounts":
        vw.reload_state()
        return {
            "ok": True,
            "mounts": vw.list_mounts(
                target_object_id=str(payload.get("targetObjectId") or ""),
                vfx_id=str(payload.get("vfxId") or args.get("vfx_id") or ""),
                active_only=bool(payload.get("activeOnly", True)),
            ),
        }
    if action == "set_mount_enabled":
        cf = workbench_service(CreationFlowManager, data_dir)
        cf._reload_if_changed()
        return await vw.set_vfx_enabled(
            bridge,
            vfx_id=vid,
            target_object_id=str(payload.get("targetObjectId") or ""),
            socket_name=str(payload.get("socketName") or "Socket_VFX"),
            enabled=bool(payload.get("enabled", True)),
            expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
            expected_project_id=str(payload.get("projectId") or payload.get("expectedProjectId") or ""),
            instance_refs=cf._state.get("instanceRefs"),
        )
    if action == "detach_mount":
        cf = workbench_service(CreationFlowManager, data_dir)
        cf._reload_if_changed()
        return await vw.detach_vfx_from_socket(
            bridge,
            vfx_id=vid,
            target_object_id=str(payload.get("targetObjectId") or ""),
            socket_name=str(payload.get("socketName") or "Socket_VFX"),
            expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
            expected_project_id=str(payload.get("projectId") or payload.get("expectedProjectId") or ""),
            instance_refs=cf._state.get("instanceRefs"),
        )
    if action == "catalog":
        return vw.get_catalog()
    if action == "create_preset":
        return {"ok": True, "preset": vw.create_vfx_preset(name=str(payload.get("name") or "Custom VFX"), layers=list(payload.get("layers") or []), description=str(payload.get("description") or ""), vfx_id=payload.get("vfxId"))}
    if action == "configure_timeline":
        return vw.configure_timeline(vid, duration_sec=float(payload.get("durationSec", 2.0)), loop=bool(payload.get("loop", True)), fps=int(payload.get("fps", 30)), phases=payload.get("phases"))
    if action == "add_timeline_cue":
        return vw.add_timeline_cue(vid, time_sec=float(payload.get("timeSec", 0.0)), action_type=str(payload.get("actionType") or "emit"), layer_id=str(payload.get("layerId") or ""), params=payload.get("params"), phase=str(payload.get("phase") or ""), label=str(payload.get("label") or ""))
    if action == "preview_timeline":
        return vw.preview_timeline_frames(vid, sample_count=int(payload.get("sampleCount", 8)))
    if action == "bind_event":
        return vw.bind_event_trigger(
            vid,
            event_type=str(payload.get("eventType") or "OnHit"),
            source_tag=str(payload.get("sourceTag") or ""),
            socket_name=str(payload.get("socketName") or "Socket_VFX"),
            cooldown_sec=float(payload.get("cooldownSec", 0.0)),
            pool_size=int(payload.get("poolSize", 8)),
            auto_cleanup_sec=float(payload.get("autoCleanupSec", 3.0)),
            conditions=payload.get("conditions"),
        )
    if action == "list_event_bindings":
        return vw.list_event_bindings(str(payload.get("vfxId") or ""))
    if action == "build_event_luau":
        return vw.build_event_binding_luau(vid, binding_id=str(payload.get("bindingId") or ""))
    if action == "export_bundle":
        return vw.export_vfx_bundle(vid, include_bindings=bool(payload.get("includeBindings", True)))
    if action == "import_bundle":
        return vw.import_vfx_bundle(dict(payload.get("bundle") or {}), new_vfx_id=str(payload.get("newVfxId") or ""), new_name=str(payload.get("newName") or ""))
    if action == "clone_preset":
        return vw.clone_vfx_preset(vid, new_name=str(payload.get("newName") or ""), target_scene=str(payload.get("targetScene") or ""))
    if action == "batch_attach":
        cf = workbench_service(CreationFlowManager, data_dir)
        cf._reload_if_changed()
        return await vw.batch_attach_vfx(
            vid,
            list(payload.get("targets") or []),
            studio=bridge,
            library=workbench_service(MapEditorEngine, data_dir).library,
            expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
            expected_project_id=str(payload.get("projectId") or payload.get("expectedProjectId") or ""),
            instance_refs=payload.get("instanceRefs") if isinstance(payload.get("instanceRefs"), dict) else cf._state.get("instanceRefs"),
        )
    if action == "audit_budget":
        return vw.audit_vfx_budget(vid, target_platform=str(payload.get("targetPlatform") or "mobile"))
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
        if name == "creation_flow_action":
            cf = workbench_service(CreationFlowManager, data_dir)
            me = workbench_service(MapEditorEngine, data_dir)
            aw = workbench_service(AssetWorkbenchManager, data_dir)
            vw = workbench_service(VfxWorkbenchManager, data_dir)
            if action == "catalog":
                return cf.get_catalog()
            if action == "state":
                return cf.get_state(str(payload.get("flowId") or ""))
            if action == "world_state_snapshot":
                return await cf.build_world_state_snapshot(
                    map_editor=me,
                    asset_wb=aw,
                    vfx_wb=vw,
                    bridge=studio_bridge,
                    project_id=str(payload.get("projectId") or ""),
                    target_object_ids=payload.get("targetObjectIds"),
                    include_geometry=bool(payload.get("includeGeometry", False)),
                )
            if action == "inspect_instance_spatial":
                return await cf.inspect_instance_spatial(
                    bridge=studio_bridge,
                    target_object_ids=payload.get("targetObjectIds"),
                    project_id=str(payload.get("projectId") or ""),
                )
            if action == "verify_instance_constraints":
                return await cf.verify_instance_constraints(
                    bridge=studio_bridge,
                    target_object_id=str(payload.get("targetObjectId") or ""),
                    constraints=payload.get("constraints") if isinstance(payload.get("constraints"), dict) else {},
                    baseline_objects=payload.get("baselineObjects") if isinstance(payload.get("baselineObjects"), dict) else None,
                    other_object_ids=payload.get("otherObjectIds") if isinstance(payload.get("otherObjectIds"), list) else None,
                    project_id=str(payload.get("projectId") or ""),
                )
            if action == "instance_edit_history":
                return cf.get_instance_edit_history(
                    object_id=str(payload.get("objectId") or ""),
                    asset_wb=aw,
                    limit=int(payload.get("limit", 20)),
                )
            if action == "start_flow":
                return cf.start_flow(
                    entry_mode=str(payload.get("entryMode") or "direct_3d_map"),
                    prompt=str(payload.get("prompt") or ""),
                    domain=str(payload.get("domain") or ""),
                    recipe=payload.get("recipe"),
                    seed=payload.get("seed"),
                    reference_images=payload.get("referenceImages"),
                )
            if action == "promote_to_map":
                return await cf.promote_asset_to_map(
                    draft_id=str(payload.get("draftId") or ""),
                    map_editor=me,
                    asset_wb=aw,
                    bridge=studio_bridge,
                    mode=str(payload.get("mode") or "place"),
                    position=payload.get("position"),
                    region=payload.get("region"),
                    max_items=int(payload.get("maxItems", 12)),
                    min_spacing=float(payload.get("minSpacing", 6.0)),
                    seed=int(payload.get("seed", 42)),
                    layer=str(payload.get("layer") or "default"),
                    recipe=payload.get("recipe"),
                    draft_version_id=str(payload.get("draftVersionId") or ""),
                )
            if action == "extract_from_map":
                return cf.extract_map_object_to_workbench(
                    object_id=str(payload.get("objectId") or ""),
                    map_editor=me,
                    asset_wb=aw,
                )
            if action == "writeback_to_map":
                return await cf.writeback_draft_to_map(
                    draft_id=str(payload.get("draftId") or ""),
                    map_editor=me,
                    asset_wb=aw,
                    bridge=studio_bridge,
                    scope=str(payload.get("scope") or "single"),
                    target_object_ids=payload.get("targetObjectIds"),
                    draft_version_id=str(payload.get("draftVersionId") or ""),
                    expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
                    expected_project_id=str(payload.get("projectId") or payload.get("expectedProjectId") or ""),
                    part_patches=payload.get("partPatches"),
                    idempotency_key=str(payload.get("idempotencyKey") or ""),
                )
            if action == "undo_instance_edit":
                raw_confirm = payload.get("confirmRebind", False)
                if not isinstance(raw_confirm, bool):
                    return {
                        "ok": False,
                        "error": "invalid_confirm_rebind_type",
                        "message": "confirmRebind 必须是 JSON 布尔值 true（拒绝字符串或数字）。",
                    }
                return await cf.undo_instance_edit(
                    object_id=str(payload.get("objectId") or ""),
                    asset_wb=aw,
                    replacement_id=str(payload.get("replacementId") or ""),
                    bridge=studio_bridge,
                    expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
                    expected_project_id=str(payload.get("projectId") or payload.get("expectedProjectId") or ""),
                    confirm_rebind=raw_confirm,
                    expected_place_file=str(payload.get("expectedPlaceFile") or ""),
                    vfx_wb=vw,
                )
            if action == "rebind_studio_session":
                raw_confirm = payload.get("confirmRebind", False)
                if not isinstance(raw_confirm, bool):
                    return {
                        "ok": False,
                        "error": "invalid_confirm_rebind_type",
                        "message": "confirmRebind 必须是 JSON 布尔值 true（拒绝字符串或数字）。",
                    }
                raw_target_ids = payload.get("targetObjectIds")
                target_ids = [str(x) for x in raw_target_ids] if isinstance(raw_target_ids, list) else None
                return await cf.rebind_studio_session(
                    bridge=studio_bridge,
                    asset_wb=aw,
                    vfx_wb=vw,
                    confirm_rebind=raw_confirm,
                    expected_place_file=str(payload.get("expectedPlaceFile") or ""),
                    project_id=str(payload.get("projectId") or payload.get("expectedProjectId") or ""),
                    old_studio_id=str(payload.get("oldStudioId") or ""),
                    target_object_ids=target_ids,
                )
            if action == "attach_vfx_sync":
                return await cf.attach_vfx_and_sync(
                    vfx_id=str(payload.get("vfxId") or ""),
                    draft_id=str(payload.get("draftId") or ""),
                    socket_name=str(payload.get("socketName") or "Socket_VFX"),
                    propagate_to_map=bool(payload.get("propagateToMap", True)),
                    vfx_wb=vw,
                    asset_wb=aw,
                    map_editor=me,
                    bridge=studio_bridge,
                    expected_studio_id=str(payload.get("expectedStudioId") or payload.get("studioId") or ""),
                    expected_project_id=str(payload.get("projectId") or payload.get("expectedProjectId") or ""),
                    target_object_ids=payload.get("targetObjectIds"),
                    scope=str(payload.get("scope") or "draft_all"),
                    sync_draft_socket=payload.get("syncDraftSocket"),
                )
            if action == "bind_concept":
                return cf.bind_concept_to_flow(
                    flow_id=str(payload.get("flowId") or ""),
                    concept_urls=payload.get("conceptUrls"),
                    target_draft_id=str(payload.get("targetDraftId") or ""),
                    target_map_zone=str(payload.get("targetMapZone") or ""),
                )
            return {"ok": False, "error": f"unknown creation_flow_action: {action}"}
        return {"ok": False, "error": f"unknown creator workbench tool: {name}"}
    except Exception as exc:
        return {"ok": False, "error": "creator_workbench_tool_error", "detail": str(exc)}
