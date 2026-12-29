"""Main Agent toolchain registration & dispatcher for Batches 2-6 (M3/M4 Creator Workbench)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from ..engines.adaptive_builder import AdaptiveBuildManager
from ..engines.asset_vfx_workbench import AssetWorkbenchManager, VfxWorkbenchManager
from ..engines.creation_flow import CreationFlowManager
from ..engines.map_editor import BUILTIN_MAP_ASSETS, MapEditorEngine, scatter_request
from ..engines.multi_engine_adapter import MultiEngineCommandRouter, check_engine_capability
from ..engines.playable_template import PlaytestTuningManager

CREATOR_WORKBENCH_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "map_editor_action",
        "description": "Map editor & asset library: catalog, state, search_assets, lock, road, place, scatter_estimate, scatter_apply, undo, undo_batch_item, undo_batches, undo_atmosphere, redo, sculpt_terrain, undo_terrain, inspect_terrain_region, find_buildable_areas, spatial_probe, validate_spatial, manage_layer, handoff_context. Use generated assets only. For new content create_draft with parts and promote_to_map first.",
        "parameters": {"type": "object", "properties": {"action": {"type": "string"}, "payload": {"type": "object"}}, "required": ["action"]},
    },
    {
        "name": "playable_loop_action",
        "description": "Existing playtest sessions only: sessions, create_isolated_copy, deploy, tune, variant, commit, discard, observe, recover.",
        "parameters": {"type": "object", "properties": {"action": {"type": "string"}, "session_id": {"type": "string"}, "payload": {"type": "object"}}, "required": ["action"]},
    },
    {
        "name": "asset_workbench_action",
        "description": "Modeling workbench: catalog, probe_capabilities, list_drafts, create_draft, replace_in_place, rollback, save_version, list_versions, get_version, restore_version, diff_versions, set_version_lock, set_manual_overlay, get_manual_overlay, clear_manual_overlay, update_material, configure_rig, validate_rig, configure_damage_states, export_roundtrip, import_roundtrip, audit_quality. For create_draft design original geometry in payload.parts, a non-empty array of {name, shape, pos, size, color, rot?}. Use block/ball/cylinder/cone/wedge, XYZ arrays, radians, #RRGGBB.",
        "parameters": {"type": "object", "properties": {"action": {"type": "string"}, "payload": {"type": "object"}}, "required": ["action"]},
    },
    {
        "name": "vfx_workbench_action",
        "description": "Layered VFX editor: catalog, list_effects, create_effect (supply original layers with type and params), preview_offline, update_layer, attach_to_socket, list_mounts, set_mount_enabled, detach_mount, configure_timeline, add_timeline_cue, preview_timeline, bind_event, list_event_bindings, build_event_luau, export_bundle, import_bundle, batch_attach, audit_budget.",
        "parameters": {"type": "object", "properties": {"action": {"type": "string"}, "vfx_id": {"type": "string"}, "layer_id": {"type": "string"}, "payload": {"type": "object"}}, "required": ["action"]},
    },
    {
        "name": "multi_engine_command",
        "description": "Multi-engine structured adapter (Roblox & Godot): capabilities, probe, check, godot_fixture, select, move, undo. Pass explicit structured arguments (objectId, delta, expectedPosition) rather than natural-language text.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["capabilities", "probe", "check", "godot_fixture", "select", "move", "undo"]},
                "engine": {"type": "string"},
                "operation": {"type": "string"},
                "objectId": {"type": "string"},
                "delta": {"type": "array", "items": {"type": "number"}},
                "expectedPosition": {"type": "array", "items": {"type": "number"}},
                "expectedVersion": {"type": "string"},
                "sessionId": {"type": "string"},
                "forceUndo": {"type": "boolean"},
                "reason": {"type": "string"},
                "payload": {"type": "object"},
            },
            "required": ["action"],
        },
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


_BUILTIN_ASSET_IDS = frozenset(a["assetId"] for a in BUILTIN_MAP_ASSETS) | {"camp_pine"}


async def _exec_map_editor(action: str, payload: dict[str, Any], data_dir: Path, bridge: Any) -> dict[str, Any]:
    me = workbench_service(MapEditorEngine, data_dir)
    if action in ("place", "scatter_estimate", "scatter_apply", "search_assets"):
        me.library.refresh()
    if action == "state":
        return {"ok": True, "state": me.snapshot_state()}
    if action == "search_assets":
        assets = me.library.search_assets(str(payload.get("query") or ""), str(payload.get("category") or ""))
        return {"ok": True, "assets": [a for a in assets if a["assetId"] not in _BUILTIN_ASSET_IDS]}
    if action in ("place", "scatter_estimate", "scatter_apply"):
        ids = [payload.get("assetId")] if action == "place" else payload.get("assetIds", [payload.get("assetId")])
        frozen = (action == "scatter_apply" and str(payload.get("planId") or "").strip()
                  and not any(k in payload for k in ("region", "bounds", "assetIds", "assetId")))
        if frozen:
            plan = me._load().get("scatterPlans", {}).get(str(payload["planId"]).strip()) or {}
            ids = (plan.get("params") or {}).get("assetIds")
        if not isinstance(ids, list) or not ids or any(not isinstance(a, str) or not a.strip() for a in ids):
            return {"ok": False, "error": "请检查撒点区域、素材、数量、间距和避让范围。" if action != "place" else "请指定已生成的素材。"}
        if any(a.strip() in _BUILTIN_ASSET_IDS for a in ids):
            return {"ok": False, "error": "请先生成并入库素材，提供明确的资产编号。"}
    if action == "road":
        return me.register_road_corridor(str(payload.get("id") or payload.get("name") or "road"), list(payload.get("points") or []), float(payload.get("width") or 12.0))
    if action == "scatter_estimate":
        live_b = bridge if (bridge is not None and (not callable(getattr(bridge, "has_live_connection", None)) or bridge.has_live_connection())) else None
        return await scatter_request(me, payload, bridge=live_b)
    if action == "lock":
        return await me.set_locks(bridge, payload.get("studioId"), list(payload.get("objects") or []), locked=bool(payload.get("locked", True)))
    if action == "place":
        res = await me.place_asset(bridge, asset_id=payload["assetId"].strip(), pos=list(payload.get("pos") or [0, 0, 0]), layer=str(payload.get("layer") or "default"),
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
    if action == "undo_batch_item":
        force_val = payload.get("force", False)
        if "force" in payload and not isinstance(force_val, bool):
            return {
                "ok": False,
                "undoDomain": "objects",
                "status": "invalid_force_type",
                "error": "force 必须为严格布尔值",
            }
        pid_arg = str(payload.get("projectId") or payload.get("project_id") or "").strip() or None
        return await me.undo_batch_item(
            bridge,
            str(payload.get("objectId") or payload.get("object_id") or ""),
            batch_id=payload.get("batchId") or payload.get("batch_id"),
            force=bool(force_val),
            project_id=pid_arg,
        )
    if action == "undo_atmosphere":
        pid_arg = str(payload.get("projectId") or payload.get("project_id") or "").strip() or None
        return await me.undo_atmosphere_op(
            bridge,
            payload.get("opId") or payload.get("op_id"),
            project_id=pid_arg,
        )
    if action == "catalog":
        return {k: v for k, v in me.get_catalog().items() if k != "atmospherePresets"}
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
    if action == "sessions":
        return {"ok": True, "sessions": pm.list_sessions()}
    if action in ("create_isolated_copy", "isolated_copy"):
        return pm.create_isolated_copy(
            sid,
            project_id=str(payload.get("projectId") or payload.get("project_id") or ""),
            studio_id=str(payload.get("studioId") or payload.get("studio_id") or ""),
            idea=str(payload.get("idea") or ""),
            choices=payload.get("choices") if isinstance(payload.get("choices"), dict) else None,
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
        if any(key in payload for key in ("presetId", "preset_id", "propPresetId", "paletteId", "treeRecipe")):
            return {"ok": False, "error": "请直接提供具体的模型部件或材质数据。"}
        if action == "create_draft":
            from .basic_models import save_model
            from .editor_tasks import apply_part_edits
            parts = payload.get("parts")
            if not isinstance(parts, list) or not parts or not all(isinstance(p, dict) for p in parts):
                return {"ok": False, "error": "缺少模型生成的部件，未创建草稿。"}
            validated = apply_part_edits([], {"edits": [{**p, "index": "new"} for p in parts]})
            draft = save_model(str(payload.get("name") or "模型"), validated,
                               {"sockets": payload.get("vfxSockets"), "category": payload.get("category")}, manager=aw)
            return {"ok": True, "draft": draft, "parts": draft["parts"], "draftId": draft["draftId"]}
        if action == "replace_in_place":
            return await aw.replace_in_place(bridge, target_object_ids=list(payload.get("targetObjectIds") or []), draft_id=str(payload.get("draftId") or ""), scope=str(payload.get("scope") or "instance_only"), register_to_library=bool(payload.get("registerToLibrary", False)), library=workbench_service(MapEditorEngine, data_dir).library)
        if action == "rollback":
            return await aw.rollback_replacement(bridge, replacement_id=payload.get("replacementId"))
        if action == "catalog":
            return aw.get_catalog()
        if action == "probe_capabilities":
            has_studio = False
            if bridge is not None and hasattr(bridge, "list_studios"):
                try:
                    raw = await bridge.list_studios(poll_attempts=1, poll_delay=0.05)
                    has_studio = any(isinstance(s, dict) and s.get("id") and s.get("mode") != "Unavailable" for s in (raw or []))
                except Exception:
                    has_studio = False
            return AssetWorkbenchManager.probe_modeling_capabilities(
                allow_cloud=bool(payload.get("allowCloud", False)),
                has_studio_bridge=has_studio,
            )
        if action == "get_version":
            return aw.get_draft_version(
                str(payload.get("draftId") or payload.get("draft_id") or ""),
                str(payload.get("versionId") or payload.get("version_id") or ""),
            )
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
        return {"ok": False, "error": f"unknown asset_workbench_action: {action}"}
    vw = workbench_service(VfxWorkbenchManager, data_dir)
    vid = str(args.get("vfx_id") or payload.get("vfxId") or "").strip()
    lid = str(args.get("layer_id") or payload.get("layerId") or "")
    if action == "list_effects":
        return {"ok": True, "effects": [p for p in vw.list_presets() if p.get("vfxId") != "wind_lantern_flame"]}
    if action == "create_effect":
        layers = payload.get("layers")
        if not isinstance(layers, list) or not layers or not all(
                isinstance(layer, dict) and layer.get("type") and isinstance(layer.get("params"), dict)
                and layer["params"] for layer in layers):
            return {"ok": False, "error": "请提供模型生成的特效层及其参数。"}
        effect = vw.create_vfx_preset(name=str(payload.get("name") or "Custom VFX"), layers=layers,
                                      description=str(payload.get("description") or ""))
        return {"ok": True, "effect": effect, "vfxId": effect["vfxId"]}
    if action not in ("catalog", "list_mounts", "list_event_bindings", "import_bundle") and not vid:
        return {"ok": False, "error": "未指定特效，请先生成特效或选择已有作品。"}
    if vid == "wind_lantern_flame" and action not in ("set_mount_enabled", "detach_mount"):
        return {"ok": False, "error": "请先用 create_effect 提供原创特效层。"}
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
            socket_name=str(payload.get("socketName") or "Socket_VFX"),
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
            raw_utterance = args.get("utterance") if "utterance" in args else payload.get("utterance")
            if action == "execute_spoken" or (raw_utterance is not None and str(raw_utterance).strip() != ""):
                return {
                    "ok": False,
                    "error": "AI_NATIVE_STRUCTURED_ONLY",
                    "code": "AI_NATIVE_STRUCTURED_ONLY",
                    "structuredRequired": True,
                    "message": "Production multi_engine_command rejects natural-language utterance and execute_spoken. Emit structured action (select, move, undo) with explicit objectId, delta, and expectedPosition.",
                }
            if action in ("capabilities", "probe"):
                return await rt.probe_adapters()
            if action == "check":
                return check_engine_capability(eng, str(args.get("operation") or payload.get("operation") or ""))
            if action == "godot_fixture":
                p = rt.reset_godot_fixture()
                return {"ok": True, "scenePath": str(p), "objects": rt.godot.list_objects()}
            if action in ("select", "move", "undo"):
                return await rt.execute_structured_command(
                    engine_id=eng,
                    action=action,
                    object_id=str(args.get("objectId") or args.get("object_id") or payload.get("objectId") or payload.get("object_id") or ""),
                    delta=args.get("delta") if "delta" in args else payload.get("delta"),
                    expected_position=args.get("expectedPosition") if "expectedPosition" in args else (args.get("expected_position") if "expected_position" in args else (payload.get("expectedPosition") if "expectedPosition" in payload else payload.get("expected_position"))),
                    expected_version=args.get("expectedVersion") or args.get("expected_version") or payload.get("expectedVersion") or payload.get("expected_version"),
                    session_id=str(args.get("sessionId") or args.get("session_id") or payload.get("sessionId") or payload.get("session_id") or "default"),
                    force_undo=bool(args.get("forceUndo", args.get("force_undo", payload.get("forceUndo", payload.get("force_undo", False))))),
                    operation=args.get("operation") or payload.get("operation"),
                    reason=str(args.get("reason") or payload.get("reason") or ""),
                )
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
                if str(payload.get("vfxId") or "").strip() in ("", "wind_lantern_flame"):
                    return {"ok": False, "error": "请先生成并指定原创特效。"}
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
