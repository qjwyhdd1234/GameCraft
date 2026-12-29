"""Unified local tool registry exposed natively to Gemini/OpenAI agent loops."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any
import uuid

from ..config import SNAPSHOTS_DIR
from ..engines.ai_native import (
    apply_declarative_scene_patch,
    build_ai_evidence_packet,
    export_scene_spatial_graph,
)
from ..engines.blender_runner import run_blender_script
from ..engines.concept_art import (
    analyze_reference_elevation_and_depth,
    discover_reference_images,
    generate_multiview_concept_art,
)
from ..engines.forma_runner import run_sculta_eval
from ..engines.part_sculpt import (
    init_part_sculpt_plan,
    load_part_manifest,
    record_or_lock_part,
    render_part_comparison_sheet,
    sanitize_asset_slug,
    split_part_in_plan,
)
from ..engines.live_tuning import (
    QUICK_FRAMES_DIR,
    save_evolution_record,
    save_progress_frame_from_path,
)
from ..engines.open_cloud import (
    insert_roblox_asset,
    invoke_open_cloud,
    search_roblox_assets,
    upload_and_insert_asset,
)
from ..engines.platforms import get_platform_adapter
from ..engines.spatial_3d import inspect_glb_hierarchy
from ..engines.spatial_studio import (
    AUDIT_SCENE_LUAU,
    capture_studio_motion_preview,
    capture_studio_multi_angle_snapshots,
    capture_studio_spatial_snapshot,
    isolate_render_studio_model,
    verify_studio_gameplay,
)
from ..engines.studio_bridge import StudioBridge, build_luau_sync_script
from .feature_builder import load_builds, update_build_step, upsert_feature_plan
from .knowledge import append_user_memory


def _safe_project_path(root: Path, rel: str) -> Path:
    base = root.resolve()
    target = (base / rel).resolve() if not Path(rel).is_absolute() else Path(rel).resolve()
    if target != base and base not in target.parents:
        raise PermissionError(f"Path {rel!r} escapes project root {base}")
    return target


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


def _safe_image_path(root: Path, raw_path: str) -> Path:
    """Allow reading local images inside either project_root or SNAPSHOTS_DIR."""
    p = (root.resolve() / raw_path).resolve() if not Path(raw_path).is_absolute() else Path(raw_path).resolve()
    allowed_roots = [root.resolve(), SNAPSHOTS_DIR.resolve()]
    if not any(p == base or base in p.parents for base in allowed_roots):
        raise PermissionError(f"Image path {raw_path!r} is outside project and snapshot directories")
    if p.suffix.lower() not in _IMAGE_EXTS:
        raise ValueError(f"Unsupported image extension: {p.suffix}")
    if not p.is_file():
        raise FileNotFoundError(f"Image file not found: {p}")
    return p


_LUAU_ERROR_RE = re.compile(
    r"(^\[Luau Error\]|ExecuteLuauTool:\d+:|attempt to (?:index|call|perform|concatenate|compare)|"
    r"is not a valid member of|Unable to assign property|invalid argument #\d+|"
    r"Stack Begin|Script timeout:|Syntax error|Requested module experienced an error|"
    r"Expected .+? got |Cannot modify |cannot be assigned to)",
    re.IGNORECASE | re.MULTILINE,
)


_STUDIO_DISCONNECT_RE = re.compile(
    r"(Target is not reachable|DMN_ID_EDIT|未检测到已连接的 Roblox Studio|"
    r"studio\s+[^\n]*not\s+found|connection\s+refused|broken\s+pipe|eof\s+while\s+reading)",
    re.IGNORECASE,
)


def _is_studio_disconnect_error(err: Any) -> bool:
    txt = str(err or "").strip()
    return bool(txt and _STUDIO_DISCONNECT_RE.search(txt))


_ZERO_MUTATION_KEYS = (
    "changed",
    "updated",
    "modified",
    "count",
    "changedCount",
    "updatedCount",
    "modifiedCount",
    "affected",
    "affectedCount",
    "reverted",
    "revertedCount",
    "created",
    "removed",
)
_NO_OP_TEXT_RE = re.compile(
    r"(?:^|\b)(?:"
    r"0\s+(?:part|parts|instance|instances|object|objects|window|windows|changed|updated|modified|reverted)|"
    r"(?:changed|updated|modified|reverted|affected)\s*[:=]\s*0|"
    r"not\s+found|missing\s+target|no\s+matching|"
    r"returned\s+nil|was\s+nil|is\s+nil"
    r")\b",
    flags=re.IGNORECASE,
)
_CONSOLE_FAILURE_RE = re.compile(
    r"(?:未找到|找不到|不存在|失败|无法|not\s+found|missing|returned\s+nil|\bnil\b|failed|error|cannot|unable)",
    flags=re.IGNORECASE,
)


def _strip_luau_comments(src: str) -> str:
    no_block = re.sub(r"--\[(=*)\[.*?\]\1\]", "", src or "", flags=re.DOTALL)
    return re.sub(r"--[^\n]*", "", no_block)


def _has_non_recursive_find_first_child(clean_src: str) -> bool:
    """Detect FindFirstChild(name) calls missing the recursive `, true` second argument."""
    for m in re.finditer(r":\s*FindFirstChild\s*\(([^()]*)\)", clean_src):
        arg_str = m.group(1).strip()
        if not arg_str:
            continue
        if "," not in arg_str:
            return True
    return False


def _detect_console_warning_failure(console_warnings: list[str]) -> bool:
    return any(_CONSOLE_FAILURE_RE.search(str(w or "")) for w in console_warnings)


def _analyze_luau_mutation_risks(script_src: str) -> list[str]:
    """Static zero-LLM warnings for classic Luau mutation pitfalls seen in live-Studio runs."""
    clean = _strip_luau_comments(script_src)
    warnings: list[str] = []

    # 1. Attachment.WorldPosition assigned BEFORE .Parent =
    m_wp = re.search(r"\b([A-Za-z_]\w*)\s*\.\s*WorldPosition\s*=", clean)
    if m_wp:
        var_name = m_wp.group(1)
        m_par = re.search(rf"\b{re.escape(var_name)}\s*\.\s*Parent\s*=", clean)
        if m_par and m_wp.start() < m_par.start():
            warnings.append(
                f"world_position_before_parent: `{var_name}.WorldPosition` is assigned before `{var_name}.Parent`; "
                "set `.Parent` first so Roblox computes WorldPosition in the target frame instead of doubling offset."
            )

    # 2. PointLight/SpotLight/SurfaceLight has no .Position property
    if re.search(r"(?:PointLight|SpotLight|SurfaceLight)\b", clean, flags=re.IGNORECASE) and re.search(
        r"\b\w*light\w*\s*\.\s*Position\s*=", clean, flags=re.IGNORECASE
    ):
        warnings.append(
            "light_has_no_position: Light instances (PointLight/SpotLight/SurfaceLight) do not have a `.Position` property; "
            "parent the Light to a BasePart or Attachment."
        )

    # 3. Non-existent ChangeHistoryService:GetRecordingIds()
    if re.search(r"GetRecordingIds\s*\(", clean):
        warnings.append(
            "nonexistent_api_get_recording_ids: `ChangeHistoryService:GetRecordingIds()` does not exist in Roblox Luau."
        )

    # 4. pcall wrapping mutating code without capturing/reporting the error
    if re.search(r"\bpcall\s*\(", clean) and _is_mutating_luau(clean):
        if re.search(r"(?:^|[\n;])\s*pcall\s*\(", clean):
            warnings.append(
                "silent_pcall_mutation: `pcall(...)` wraps a mutation without capturing or reporting its error; "
                "capture `local ok, err = pcall(...)` and return/print `err` on failure."
            )

    # 5. FindFirstChild(name) without recursive `, true` in mutating scripts
    if _is_mutating_luau(clean) and _has_non_recursive_find_first_child(clean):
        warnings.append(
            "find_first_child_non_recursive: `FindFirstChild(name)` only checks direct children; "
            "pass `FindFirstChild(name, true)` when targeting descendants inside folders/models, and return verified before/after property values."
        )

    return warnings


def _detect_silent_noop_mutation(res: Any) -> tuple[bool | None, str]:
    """Check execute_luau return value for explicit zero-mutation or missing-target signals.

    Returns (mutation_verified_or_none, warning_code).
    """
    if res is None:
        return None, ""
    if isinstance(res, dict):
        has_pos = any(
            isinstance(res.get(k), (int, float)) and not isinstance(res.get(k), bool) and res[k] > 0
            for k in _ZERO_MUTATION_KEYS
        ) or any(
            isinstance(res.get(k), list) and len(res.get(k)) > 0
            for k in ("changed", "updated", "modified", "created", "reverted", "removed")
        )
        if has_pos:
            return True, ""
        if any(k in res and res.get(k) in (0, 0.0, False, []) for k in _ZERO_MUTATION_KEYS):
            return False, "no_confirmed_mutations"
        for v in res.values():
            if isinstance(v, str) and _NO_OP_TEXT_RE.search(v):
                return False, "no_confirmed_mutations"
        return None, ""
    if isinstance(res, str):
        s = res.strip()
        if s and _NO_OP_TEXT_RE.search(s):
            return False, "no_confirmed_mutations"
    return None, ""


def _classify_workbench_mutation(name: str, action: str, args: dict[str, Any], res: Any) -> dict[str, Any]:
    """Classify a creator workbench tool execution into canonical mutation receipt states.

    Canonical states:
    - read_only
    - offline_draft
    - confirmed_studio_mutation
    - no_op
    - failed
    - unknown
    - partial
    """
    act = str(action or "").strip().lower()
    payload = args.get("payload") if isinstance(args.get("payload"), dict) else {}
    res_d = res if isinstance(res, dict) else {}
    ok = bool(res_d.get("ok"))
    err_str = str(res_d.get("error") or "").strip().lower()

    _READ_ONLY_ACTIONS: dict[str, frozenset[str]] = {
        "map_editor_action": frozenset({"state", "catalog", "search_assets", "scatter_estimate", "inspect_terrain_region", "find_buildable_areas", "spatial_probe", "validate_spatial", "handoff_context"}),
        "playable_loop_action": frozenset({"sessions", "observe"}),
        "asset_workbench_action": frozenset({"list_drafts", "catalog", "get_manual_overlay", "list_versions", "diff_versions", "validate_rig", "audit_quality", "export_roundtrip"}),
        "vfx_workbench_action": frozenset({"list_effects", "preview_offline", "list_mounts", "catalog", "preview_timeline", "list_event_bindings", "build_event_luau", "export_bundle", "audit_budget"}),
        "multi_engine_command": frozenset({"capabilities", "probe", "check", "select"}),
        "m4_adaptive_action": frozenset({"compare_strategies"}),
        "creation_flow_action": frozenset({"catalog", "state", "world_state_snapshot", "inspect_instance_spatial", "verify_instance_constraints", "instance_edit_history"}),
    }
    _OFFLINE_DRAFT_ACTIONS: dict[str, frozenset[str]] = {
        "map_editor_action": frozenset({"road", "manage_layer"}),
        "playable_loop_action": frozenset({"discard"}),
        "asset_workbench_action": frozenset({"create_draft", "save_version", "set_manual_overlay", "clear_manual_overlay", "restore_version", "set_version_lock", "update_material", "configure_rig", "configure_damage_states", "import_roundtrip"}),
        "vfx_workbench_action": frozenset({"update_layer", "create_effect", "configure_timeline", "add_timeline_cue", "bind_event", "import_bundle"}),
        "multi_engine_command": frozenset({"godot_fixture"}),
        "m4_adaptive_action": frozenset({"upsert_card", "evaluate_expansion", "run_build", "rollback_run"}),
        "creation_flow_action": frozenset({"start_flow", "extract_from_map", "bind_concept", "rebind_studio_session"}),
    }

    if act in _READ_ONLY_ACTIONS.get(name, frozenset()):
        return {"outcome": "read_only", "studioAttempted": False, "studioConfirmed": False, "reason": ""}

    if act in _OFFLINE_DRAFT_ACTIONS.get(name, frozenset()):
        return {"outcome": "offline_draft" if ok else "failed", "studioAttempted": False, "studioConfirmed": False, "reason": err_str}

    if name == "multi_engine_command" and act == "execute_spoken":
        return {"outcome": "failed", "studioAttempted": False, "studioConfirmed": False, "reason": err_str or "ai_native_structured_only"}

    if name == "multi_engine_command" and act in ("move", "undo"):
        eng = str(args.get("engine") or payload.get("engine") or res_d.get("engine") or "").strip().lower()
        if eng and eng != "roblox":
            return {"outcome": "offline_draft" if ok else "failed", "studioAttempted": False, "studioConfirmed": False, "reason": err_str}

    if not ok:
        if "unknown" in err_str or res_d.get("executionUnknown") is True or str(res_d.get("status") or "").lower() == "unknown":
            return {"outcome": "unknown", "studioAttempted": True, "studioConfirmed": False, "reason": err_str or "execution_unknown"}
        if any(k in err_str for k in ("no_op", "noop", "nothing_to_undo", "no_changes")):
            return {"outcome": "no_op", "studioAttempted": False, "studioConfirmed": False, "reason": err_str}
        return {"outcome": "failed", "studioAttempted": True, "studioConfirmed": False, "reason": err_str or str(res_d.get("message") or "workbench_action_failed")[:120]}

    status_low = str(res_d.get("status") or "").strip().lower()
    if status_low == "unknown" or res_d.get("executionUnknown") is True:
        return {"outcome": "unknown", "studioAttempted": True, "studioConfirmed": False, "reason": "execution_unknown"}
    if res_d.get("partial") is True or status_low == "partial" or (res_d.get("failed") and res_d.get("applied")):
        return {"outcome": "partial", "studioAttempted": True, "studioConfirmed": False, "reason": "partial_studio_mutation"}
    if res_d.get("readbackVerified") is False:
        return {"outcome": "unknown", "studioAttempted": True, "studioConfirmed": False, "reason": "readback_unverified"}
    if res_d.get("mutationVerified") is False:
        return {"outcome": "failed", "studioAttempted": True, "studioConfirmed": False, "reason": str(res_d.get("warning") or "mutation_unverified")}

    if res_d.get("offlineOnly") is True or res_d.get("syncedToStudio") is False:
        return {"outcome": "offline_draft", "studioAttempted": False, "studioConfirmed": False, "reason": ""}
    if name == "creation_flow_action" and act == "writeback_to_map" and not (
        res_d.get("readbackVerified") is True
        or res_d.get("applied")
        or res_d.get("replacement")
        or res_d.get("synced") is True
        or res_d.get("studioApplied") is True
    ):
        return {"outcome": "offline_draft", "studioAttempted": False, "studioConfirmed": False, "reason": ""}
    if name == "creation_flow_action" and act == "promote_to_map" and res_d.get("placement") is None and not res_d.get("applied"):
        return {"outcome": "offline_draft", "studioAttempted": False, "studioConfirmed": False, "reason": ""}

    if (
        res_d.get("noOp") is True
        or res_d.get("changedCount") == 0
        or (isinstance(res_d.get("restored"), list) and len(res_d.get("restored")) == 0 and res_d.get("readbackVerified") is not True and not res_d.get("rolledBack"))
    ):
        return {"outcome": "no_op", "studioAttempted": False, "studioConfirmed": False, "reason": "no_changes"}

    _STUDIO_MUTATING_ACTIONS: dict[str, frozenset[str]] = {
        "map_editor_action": frozenset({"lock", "place", "scatter_apply", "undo", "undo_batches", "redo", "sculpt_terrain", "undo_terrain"}),
        "playable_loop_action": frozenset({"deploy", "tune", "variant", "commit", "recover"}),
        "asset_workbench_action": frozenset({"replace_in_place", "rollback"}),
        "vfx_workbench_action": frozenset({"attach_to_socket", "set_mount_enabled", "detach_mount", "batch_attach"}),
        "multi_engine_command": frozenset({"move", "undo"}),
        "creation_flow_action": frozenset({"promote_to_map", "writeback_to_map", "undo_instance_edit", "attach_vfx_sync"}),
    }
    if act in _STUDIO_MUTATING_ACTIONS.get(name, frozenset()):
        return {"outcome": "confirmed_studio_mutation", "studioAttempted": True, "studioConfirmed": True, "reason": ""}

    return {"outcome": "read_only", "studioAttempted": False, "studioConfirmed": False, "reason": ""}


def _detect_luau_error(res: Any) -> str | None:
    """Detect Roblox Studio Luau runtime/syntax errors hidden inside execute_luau string outputs."""
    if isinstance(res, dict):
        if res.get("ok") is False or res.get("isError") is True:
            return str(res.get("error") or res.get("result") or res)[:800]
        inner = res.get("error")
        if isinstance(inner, str) and inner.strip():
            return inner.strip()[:800]
        return None
    if isinstance(res, str):
        txt = res.strip()
        if txt and _LUAU_ERROR_RE.search(txt):
            return txt[:800]
    return None


_LUAU_MUTATE_CALL_RE = re.compile(
    r"(WriteVoxels|FillBlock|FillBall|FillCylinder|FillRegion|FillWedge|"
    r"PasteRegion|ReplaceMaterial|SetMaterialColor|UpdateSourceAsync|Instance\.new\s*\(|:Clone\s*\(|:Destroy\s*\(|"
    r":ClearAllChildren\s*\(|:Clear\s*\(|:ScaleTo\s*\(|:PivotTo\s*\(|:SetPrimaryPartCFrame\s*\(|:MoveTo\s*\(|"
    r":SetAttribute\s*\(|:AddTag\s*\(|:RemoveTag\s*\(|:ApplyDescription\s*\()",
)
_LUAU_MUTATE_PROP_RE = re.compile(
    r"\.(Parent|Source|CFrame|Brightness|ExposureCompensation|Ambient|OutdoorAmbient|ClockTime|"
    r"ColorShift_Top|ColorShift_Bottom|EnvironmentDiffuseScale|EnvironmentSpecularScale|"
    r"GlobalShadows|GeographicLatitude|WaterColor|WaterTransparency|WaterReflectance|"
    r"WaterWaveSize|WaterWaveSpeed|Density|Offset|Haze|Glare|Saturation|Contrast|"
    r"TintColor|Material|Color|Color3|Transparency|Reflectance|Size|Position|Orientation|"
    r"Anchored|CanCollide|CanQuery|CanTouch|Enabled|Range|Rate|Texture|ColorMap|RoughnessMap|"
    r"NormalMap|MetalnessMap|MeshId|TextureID|Text|Visible|BackgroundColor3)\s*=(?!=)",
)
_LUAU_READONLY_ASSIGN_RE = re.compile(
    r"(CurrentCamera|RaycastParams|OverlapParams|\bcam\b|\brp\b|\bparams\b)",
    re.IGNORECASE,
)


def _is_mutating_luau(script: str) -> bool:
    """Heuristically distinguish Studio-mutating Luau from pure read/query/camera inspection scripts."""
    src = str(script or "")
    if not src.strip():
        return False
    # Strip line comments
    cleaned_lines = []
    for ln in src.splitlines():
        code_ln = re.sub(r"--.*$", "", ln).strip()
        if code_ln:
            cleaned_lines.append(code_ln)
    cleaned = "\n".join(cleaned_lines)
    if _LUAU_MUTATE_CALL_RE.search(cleaned):
        return True
    # Collect local aliases bound to CurrentCamera so camera-positioning scripts aren't flagged as scene mutations
    cam_aliases = set(re.findall(r"local\s+([A-Za-z_]\w*)\s*=\s*[^\n;]*CurrentCamera\b", cleaned))
    # Check property assignments on lines/statements that aren't purely camera/raycast setup
    for stmt in re.split(r"[;\n]+", cleaned):
        s = stmt.strip()
        if not s or s.startswith("local ") or s.startswith("return "):
            continue
        if _LUAU_READONLY_ASSIGN_RE.search(s) and not re.search(r"(Lighting|Terrain|Workspace\.|game\.)", s):
            continue
        if cam_aliases and any(re.match(rf"^{re.escape(al)}\.(CFrame|Focus|FieldOfView|CameraType|CameraSubject)\s*=", s) for al in cam_aliases):
            continue
        if _LUAU_MUTATE_PROP_RE.search(s):
            return True
    return False


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "list_files",
        "description": "List files and folders inside the active game project directory.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative directory path (default '.')"},
            },
        },
    },
    {
        "name": "read_file",
        "description": "Read a text file inside the project (with optional line range).",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "read_image",
        "description": "Visually inspect a local PNG/JPG/WEBP image inside the project or snapshot folder (e.g. a Studio capture, concept art, or Blender render). The image is attached directly to your next vision turn — never use blender_run or desktop_ui_control just to look at a PNG.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative project path or absolute snapshot image path"},
                "label": {"type": "string", "description": "Optional short caption for the image"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Create or overwrite a UTF-8 file inside the project.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "edit_file",
        "description": "Replace an exact target snippet inside a project file.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "target": {"type": "string"},
                "replacement": {"type": "string"},
            },
            "required": ["path", "target", "replacement"],
        },
    },
    {
        "name": "studio_execute_luau",
        "description": "Execute Luau code directly inside the live connected Roblox Studio place (Edit mode). Always wrap edits in ChangeHistoryService recordings.",
        "parameters": {
            "type": "object",
            "properties": {
                "script": {"type": "string", "description": "Luau code to run in Roblox Studio."},
            },
            "required": ["script"],
        },
    },
    {
        "name": "studio_capture_snapshot",
        "description": "Capture a live Roblox Studio viewport screenshot with exact Camera.CFrame, FOV, and 2D object bounding boxes. Set multi_angle=true to capture 4 synchronized angles (hero_front, top_overview, side_flank with elevation ruler, back_reverse) in ONE call and produce a 2x2 overview + reference comparison board.",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "preset": {
                    "type": "string",
                    "enum": ["reference_match", "hero_34", "hero_front", "eye_level", "overview_45", "top_overview", "side_flank", "back_reverse", "closeup", "current"],
                    "description": "Camera framing preset (auto anti-occlusion).",
                },
                "target_path": {"type": "string", "description": "Optional Workspace path (e.g. Workspace.MainIsland.Windmill) to frame."},
                "multi_angle": {"type": "boolean", "description": "Capture 4 synchronized angles (front/top/side-elevation/back) in one call and restore Custom camera (default false)."},
                "angles": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional subset of angles when multi_angle=true: hero_front, top_overview, side_flank, back_reverse.",
                },
            },
        },
    },
    {
        "name": "studio_audit_scene",
        "description": "Run a read-only quality audit on the live Roblox Studio scene: checks floating models (>0.75 stud gap), unstyled grey whitebox blocks, Lighting/Atmosphere settings, and Terrain colors.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "studio_isolate_render_model",
        "description": "Non-destructively clone a selected Model/BasePart in Roblox Studio onto a clean dark turntable stage, render 4 unobstructed views (Front 3/4, Side, Back 3/4, Top 45°) + a 4-view inspection sheet with sub-part contours, and display it in the user's canvas while leaving the real scene untouched.",
        "parameters": {
            "type": "object",
            "properties": {
                "target_path": {"type": "string", "description": "Exact Studio path e.g. Workspace.SRDecoKit_v1.Windmill"},
                "query": {"type": "string", "description": "Fallback fuzzy model name when exact path is unknown"},
            },
        },
    },
    {
        "name": "studio_capture_motion_preview",
        "description": "REQUIRED for model actions, animations, rigs, kinetic mechanisms, or VFX: sample multiple frames of motion in Roblox Studio (Edit KeyframeSequence/step_luau/360° orbit OR live Playtest) and generate BOTH a looping animated WebP preview and a labeled 2x4 multi-frame contact sheet PNG.",
        "parameters": {
            "type": "object",
            "properties": {
                "target_path": {"type": "string", "description": "Optional Studio path of the animated model/rig/prop"},
                "query": {"type": "string", "description": "Fallback fuzzy model name"},
                "step_luau": {"type": "string", "description": "Optional Luau per-frame pose/action script using local variables frameIdx, frameCount, phase (0..1), and target"},
                "frame_count": {"type": "integer", "description": "Frames to sample (4..10, default 8)"},
                "interval_sec": {"type": "number", "description": "Delay between Playtest captures in seconds (default 0.18)"},
                "in_playtest": {"type": "boolean", "description": "True to boot/capture live Playtest motion instead of Edit turntable"},
                "dual_angle": {"type": "boolean", "description": "True to capture both Hero 3/4 and Side Profile frames (checks gait lean, stance & attack reach)"},
                "title": {"type": "string"},
            },
        },
    },
    {
        "name": "studio_verify_gameplay",
        "description": "REQUIRED for verifying gameplay systems, mechanics, scripts, and HUD/UI: start live Roblox Studio Playtest, wait for Client+Server scripts, capture boot HUD screen, optionally navigate/press keys/run Client or Server Luau test probes, capture multi-frame action sequence + animated WebP, check console Output for 0 runtime errors, and return to Edit mode.",
        "parameters": {
            "type": "object",
            "properties": {
                "test_goal": {"type": "string", "description": "Short summary of gameplay mechanic being tested"},
                "navigate_to": {"type": "string", "description": "Optional Workspace path for character_navigation"},
                "key_actions": {
                    "type": "array",
                    "description": "Optional user_keyboard_input actions list (e.g. [{action:'keyPress', key_code:'E'}])",
                    "items": {"type": "object"},
                },
                "client_test_luau": {"type": "string", "description": "Optional Client DataModel Luau assertion/trigger code"},
                "server_test_luau": {"type": "string", "description": "Optional Server DataModel Luau setup/assertion code"},
                "capture_motion": {"type": "boolean", "description": "Capture multi-frame animated WebP + contact sheet during action (default true)"},
                "stop_after": {"type": "boolean", "description": "Stop Playtest and return to Edit mode after checks (default true)"},
            },
        },
    },
    {
        "name": "studio_sync_script",
        "description": "Sync a local .luau file into Roblox Studio DataModel (Script / LocalScript / ModuleScript).",
        "parameters": {
            "type": "object",
            "properties": {
                "local_path": {"type": "string"},
                "target_container": {"type": "string", "description": "e.g. StarterPlayer.StarterPlayerScripts.MyClient"},
                "instance_type": {"type": "string", "enum": ["Script", "LocalScript", "ModuleScript"]},
            },
            "required": ["local_path", "target_container", "instance_type"],
        },
    },
    {
        "name": "studio_save_place",
        "description": "Save the currently open Roblox Studio place file.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "sculta_eval",
        "description": "Run Sculta 3D engine (upgraded successor to Forma; architectural kits, hard-surface props, CAD solids) and export .glb + 4-view PNG.",
        "parameters": {
            "type": "object",
            "properties": {
                "code": {"type": "string"},
                "out_mesh": {"type": "string", "description": "Relative .glb output path"},
                "render_png": {"type": "string", "description": "Relative .png preview output path"},
            },
            "required": ["code"],
        },
    },
    {
        "name": "blender_run",
        "description": "Run headless Blender 5.2 Python script (--factory-startup --python-exit-code 1, serialized single-process) for organic vegetation, sculpting, Cloth Sim, PBR baking, and GLB/FBX export.",
        "parameters": {
            "type": "object",
            "properties": {
                "script_path": {"type": "string"},
                "code": {"type": "string"},
                "blend_file": {"type": "string", "description": "Optional project-relative .blend file to open before running script"},
                "factory_startup": {"type": "boolean", "description": "Use --factory-startup isolation (default true)"},
            },
        },
    },
    {
        "name": "model_part_sculpt",
        "description": "Part-by-Part Locked Master Sculpting manager for complex characters, armor, and hero assets. Use op='init_plan' to decompose an asset into Part 1 (Master Anchor, e.g. Head/Helmet) -> Part 2A/2B -> Part 3 -> Final Assembly; op='get_status' to inspect locked master parts & millimeter seam anchors; op='record_part' to save an iteration version/seams; op='lock_part' to freeze an approved part as an immutable master anchor; op='split_part' to subdivide any complex part further when quality drops; op='compare_sheet' to stitch a side-by-side 'Left: Reference Art (optional part zoom) | Right: Sculpted Part' PNG and attach it to vision.",
        "parameters": {
            "type": "object",
            "properties": {
                "op": {
                    "type": "string",
                    "enum": ["init_plan", "get_status", "record_part", "lock_part", "split_part", "compare_sheet"],
                },
                "asset_name": {"type": "string", "description": "Asset identifier e.g. iron_knight_v9"},
                "asset_kind": {"type": "string", "enum": ["character", "landmark", "prop"], "description": "Asset preset for init_plan"},
                "part_id": {"type": "string", "description": "Part id e.g. part_1_head, part_2a_pauldrons_gorget"},
                "reference_image": {"type": "string", "description": "Project-relative or snapshot reference art image path"},
                "target_height": {"type": "number", "description": "Optional real-world height target in meters/studs"},
                "palette_notes": {"type": "string", "description": "Material/weathering palette rules locked across all parts"},
                "custom_parts": {"type": "array", "items": {"type": "object"}, "description": "Optional custom part list for init_plan"},
                "sub_parts": {"type": "array", "items": {"type": "object"}, "description": "2+ finer sub-parts for op='split_part'"},
                "blend_path": {"type": "string"},
                "glb_path": {"type": "string"},
                "render_path": {"type": "string", "description": "Part 4-view / close-up render PNG path"},
                "out_path": {"type": "string", "description": "Optional output path for op='compare_sheet'"},
                "ref_crop_box": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Optional normalized [u1, v1, u2, v2] crop box on reference image to zoom in on this exact part",
                },
                "seam_anchors": {"type": "object", "description": "Exact seam coordinates/radii dict e.g. {'neck_ring': {'center':[0,0,1.72],'radius':0.095}}"},
                "dimensions": {"type": "array", "items": {"type": "number"}, "description": "[dx, dy, dz] part bounds"},
                "tris": {"type": "integer"},
                "qa_passed": {"type": "boolean"},
                "notes": {"type": "string"},
            },
            "required": ["op"],
        },
    },
    {
        "name": "inspect_glb",
        "description": "Inspect mesh hierarchy, sub-part names, materials, and local bounds of a .glb file.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "save_experience_memory",
        "description": "Save a reusable, general game-dev/modeling/map rule, pitfall, or user aesthetic preference into permanent cross-project memory so all future sessions inherit it.",
        "parameters": {
            "type": "object",
            "properties": {
                "note": {"type": "string", "description": "Concise, actionable rule or lesson learned in Simplified Chinese"},
                "category": {"type": "string", "description": "e.g. 通用建模 / 地图设计 / 材质光影 / 交互手感"},
            },
            "required": ["note"],
        },
    },
    {
        "name": "spawn_worker",
        "description": "Orchestrate a parallel specialist worker agent in the background with domain isolation (modeling=assets/ only, scripting=src/ only, map=serialized Studio lock, qa=read-only audit/playtest).",
        "parameters": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "enum": ["modeling", "scripting", "map", "qa"]},
                "prompt": {"type": "string", "description": "Clear standalone assignment for the worker"},
                "title": {"type": "string", "description": "Short Chinese task title"},
            },
            "required": ["role", "prompt"],
        },
    },
    {
        "name": "list_workers",
        "description": "List all parallel background workers, their live status (working / needs_you / done / error), and summaries.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "desktop_ui_control",
        "description": "Inspect or safely operate native Windows desktop applications via UIAutomation (e.g. Roblox Studio dialogs, Blender panels, Unity/Godot/Unreal windows when MCP lacks an endpoint). Always run op='list_apps' or op='get_tree' before op='click' or op='type'.",
        "parameters": {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["list_apps", "get_tree", "click", "type", "screenshot"]},
                "app": {"type": "string", "description": "Process name substring or PID (required except list_apps)"},
                "index": {"type": "integer", "description": "1-based element index from latest get_tree"},
                "text": {"type": "string", "description": "Text to type when op='type'"},
                "max_nodes": {"type": "integer", "description": "Max controls to walk when op='get_tree' (default 80)"},
            },
            "required": ["op"],
        },
    },
    {
        "name": "build_plan_upsert",
        "description": "Create or append model-authored structured feature build steps into the project's live Builds progress tracker (`docs/design/.genex-builds.json`). The host does not infer steps from keywords. Preserves completed history unless mode='replace_pending'.",
        "parameters": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "Feature goal context. If steps is omitted, save a neutral pending model-plan marker without decomposing by keywords."},
                "summary": {"type": "string", "description": "Short Chinese overall progress summary"},
                "mode": {"type": "string", "enum": ["append", "replace_pending"]},
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "title": {"type": "string"},
                            "status": {"type": "string", "enum": ["pending", "in_progress", "done", "failed", "skipped"]},
                            "note": {"type": "string"},
                            "verifyKind": {"type": "string", "enum": ["none", "visual", "motion", "gameplay"]},
                        },
                        "required": ["title"],
                    },
                },
            },
        },
    },
    {
        "name": "build_step_update",
        "description": "Update one feature build step status (`pending` / `in_progress` / `done` / `failed` / `skipped`), note, proof image path, and overall summary in `docs/design/.genex-builds.json`.",
        "parameters": {
            "type": "object",
            "properties": {
                "step_id": {"type": "string"},
                "status": {"type": "string", "enum": ["pending", "in_progress", "done", "failed", "skipped"]},
                "title": {"type": "string"},
                "note": {"type": "string"},
                "proof_path": {"type": "string"},
                "summary": {"type": "string"},
            },
            "required": ["step_id", "status"],
        },
    },
    {
        "name": "build_plan_list",
        "description": "Read the current project's feature build steps and completion progress (`docs/design/.genex-builds.json`).",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "studio_scene_graph",
        "description": "AI-NATIVE FIRST CHOICE before placing or editing scene layouts: export compact JSON Spatial Graph of live Roblox Studio (exact AABBs, NxN elevation+slope grid, multi-hit penetrating verticalLayers for bridges/overhangs/multi-story floors, Lighting params, openZones) AND optionally render a top-down Elevation Contour + X/Z Cross-Section Profile PNG for visual height judgment.",
        "parameters": {
            "type": "object",
            "properties": {
                "focus_center": {"type": "array", "items": {"type": "number"}, "description": "Optional [x,y,z] center (defaults to camera focus)"},
                "focus_radius": {"type": "number", "description": "Search radius in studs (default 280)"},
                "max_objects": {"type": "integer", "description": "Max major occupied AABBs (default 80)"},
                "grid_n": {"type": "integer", "description": "Terrain sample grid resolution NxN (3..20, default 10)"},
                "render_contour": {"type": "boolean", "description": "Render top-down elevation contour heatmap + X/Z height cross-sections PNG and attach to vision (default true)"},
            },
        },
    },
    {
        "name": "studio_apply_scene_patch",
        "description": "AI-NATIVE ATOMIC BATCH MUTATOR: apply declarative Lighting/Atmosphere tuning + batch spatial ops (`ground_align`, `move_transform`, `restyle`, `place_clone`, `scatter_poisson`, `scatter_clusters`) inside ONE atomic ChangeHistoryService transaction with 5-point bottom-corner raycast grounding, multi-layer targetY vertical surface support, optional slope foundation plinth (`autoFoundation`), road corridor keep-out (`roadCorridors`), and 3-tier ecological cluster placement.",
        "parameters": {
            "type": "object",
            "properties": {
                "label": {"type": "string", "description": "Undo recording label"},
                "lighting": {"type": "object", "description": "Optional Lighting/Atmosphere/ColorCorrection declarative patch"},
                "roadCorridors": {
                    "type": "array",
                    "items": {"type": "array", "items": {"type": "number"}},
                    "description": "Optional road keep-out corridors [[x1,z1,x2,z2,width], ...] automatically avoided by placement/scatter",
                },
                "ops": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "List of ops: {op:'ground_align'|'move_transform'|'restyle'|'place_clone'|'scatter_poisson'|'scatter_clusters', targetY?, autoFoundation?, facePoint?, ...}",
                },
            },
        },
    },
    {
        "name": "studio_evidence_packet",
        "description": "AI-NATIVE FAST VERIFIER: gather a single structured Evidence Packet containing deterministic geometry assertions (floatingCount, overlapCount, greyWhiteboxCount), perceptual Lab Delta-E / luminance / saturation metrics vs the locked reference art, changed files, and console errors in one round-trip.",
        "parameters": {
            "type": "object",
            "properties": {
                "run_studio_assertions": {"type": "boolean", "description": "Run live Studio floating/overlap/whitebox assertions (default true)"},
            },
        },
    },
    {
        "name": "qa_check_scripts",
        "description": "Run fast offline static script gate for the active game platform (Roblox: builtin Luau checker + selene / luau-lsp / stylua if installed). Catches syntax errors, unclosed blocks, dangerous loadstring/getfenv, and lint bugs before Playtest.",
        "parameters": {
            "type": "object",
            "properties": {
                "all_files": {"type": "boolean", "description": "Check all project scripts instead of only recently modified ones (default false)"},
                "changed_files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of project-relative script paths to check",
                },
            },
        },
    },
    {
        "name": "qa_check_model",
        "description": "Run 3D asset preflight check (.glb / .gltf / .fbx / .obj / .stl / .blend) against active platform budgets (Roblox default: <= 20k tris or <= 4k with accessory=true, watertight manifold, <= 1 material per mesh, <= 4 bone weights, textures <= 1024px, doubleSided/metallic traps). Set deep_audit=true on a target path to run headless Blender BMesh/BVHTree round-trip audit (catches inside-out shells, inward winding, z-fighting, floating fragments, unapplied/negative scale).",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Optional project-relative model path (.glb/.gltf/.fbx/.obj/.stl/.blend); omit to batch-scan all GLB/glTF"},
                "max_triangles": {"type": "integer", "description": "Optional custom triangle budget override"},
                "max_texture_side": {"type": "integer", "description": "Optional max texture side px override"},
                "deep_audit": {"type": "boolean", "description": "Run headless Blender BMesh/BVHTree round-trip audit on single model (default false; auto-enabled for .fbx/.obj/.stl/.blend)"},
                "accessory": {"type": "boolean", "description": "Enforce Roblox 4,000-triangle accessory budget"},
                "ground_z": {"type": "number", "description": "Optional ground plane Z height for floor-resting assembly gap/floating check"},
            },
        },
    },
    {
        "name": "qa_check_security",
        "description": "Run anti-cheat Remote security audit (static OnServerEvent/OnServerInvoke validation + live Studio Playtest hostile-payload fuzzer when Studio is connected). Detects unvalidated client args, negative/NaN/Inf exploits, and server crashes.",
        "parameters": {
            "type": "object",
            "properties": {
                "max_remotes": {"type": "integer", "description": "Max live remotes to fuzz (default 24)"},
                "stop_after": {"type": "boolean", "description": "Stop Playtest automatically after fuzzing (default true)"},
            },
        },
    },
    {
        "name": "qa_check_ui",
        "description": "Run multi-screen responsive UI audit across Desktop (1280x720), iPhone Landscape (844x390), iPhone Portrait (390x844), and iPad (1024x768). Detects out-of-bounds clipping, overlapping buttons, tiny touch targets (<38px), topbar/notch collisions, and ResetOnSpawn pitfalls; generates a 4-device wireframe proof image when Studio is online.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "generate_concept_art",
        "description": "Use the active model's native image generation capability to create consistent single-view or multi-angle concept art (or expand 1 existing reference image into matching Front/Side/Back/Top/Overview angles via image-to-image), auto-saving to docs/design/concepts/ and pushing directly onto the user's infinite canvas.",
        "parameters": {
            "type": "object",
            "properties": {
                "subject": {"type": "string", "description": "Short clear asset/map subject name (e.g. '哥特石桥' / '暗黑守夜骑士' / '海岸火山副本')"},
                "style_prompt": {"type": "string", "description": "Visual art direction, materials, lighting, elevation & silhouette details"},
                "domain": {
                    "type": "string",
                    "enum": ["character_outfit", "scene_prop_foliage", "map_level", "ui_hud"],
                    "description": "Workflow domain controlling the multi-angle template",
                },
                "sub_track": {"type": "string", "description": "Optional sub-track: humanoid_outfit, creature_monster, hard_surface, foliage_organic"},
                "mode": {
                    "type": "string",
                    "enum": ["single", "multiview", "expand_angles"],
                    "description": "single=hero angle only; multiview=full synchronized multi-angle set + 2x2 sheet; expand_angles=keep existing reference_image as anchor and generate the remaining consistent angles",
                },
                "reference_image": {"type": "string", "description": "Optional existing reference image path to anchor style/silhouette when expanding angles"},
                "angles": {"type": "array", "items": {"type": "string"}, "description": "Optional explicit angle keys to generate"},
            },
            "required": ["subject"],
        },
    },
    {
        "name": "find_reference_art",
        "description": "Automatically scan the infinite canvas and project files (docs/design, references, concept, assets) to locate matching single or multi-angle reference concept art for a target asset/map without requiring the user to drag it into chat; optionally produces a 2D elevation/depth cue map.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Target asset or map description/keywords"},
                "domain": {"type": "string", "description": "Active workflow domain (character_outfit / scene_prop_foliage / map_level / ui_hud)"},
                "analyze_depth": {"type": "boolean", "description": "Generate 2D depth/elevation visual cue heatmap for the matched reference image (default false)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "roblox_open_cloud_upload_asset",
        "description": "Upload a local 3D model (.glb/.fbx/.rbxm), image (.png/.jpg/.webp), or audio (.mp3/.ogg) to Roblox Open Cloud via Studio MCP (zero API key needed; Studio manages permissions), poll until Roblox returns the official rbxassetid://, and optionally auto-insert it into the open Roblox Studio scene. Always confirm with the user before uploading if creating a permanent cloud asset.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Project-relative path to local asset file (.glb/.fbx/.png/.jpg/.webp/.mp3/.ogg/.rbxm)"},
                "display_name": {"type": "string", "description": "Display name on Roblox & inserted instance name (defaults to file stem)"},
                "description": {"type": "string", "description": "Optional asset description"},
                "asset_type": {"type": "string", "enum": ["Model", "Decal", "Audio"], "description": "Optional Open Cloud assetType override"},
                "insert_into_scene": {"type": "boolean", "description": "Auto-insert the uploaded asset into live Studio after upload completes (default true)"},
                "parent_path": {"type": "string", "description": "Optional DataModel parent path for insertion (e.g. 'game.Workspace.Props')"},
                "position": {"type": "array", "items": {"type": "number"}, "description": "Optional [x, y, z] world position to place the inserted model"},
                "poll_timeout_sec": {"type": "number", "description": "Max seconds to wait for Roblox asset processing (default 45)"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "roblox_open_cloud_invoke",
        "description": "Invoke any of Roblox's 350+ Open Cloud REST endpoints through Studio MCP `open_cloud_invoke` (no manual API key required; uses Studio-managed per-game MCP permissions). Supports assets, badges, game passes, analytics, events, experiments, DataStores, Luau Execution, and Game Server APIs. Destructive/publish/monetization calls require confirm_high_risk=true after user approval.",
        "parameters": {
            "type": "object",
            "properties": {
                "endpoint": {"type": "string", "description": "Open Cloud path under https://apis.roblox.com starting with / (e.g. '/cloud/v2/universes/{id}')"},
                "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"], "description": "HTTP method (default GET)"},
                "body": {"description": "Optional JSON object or JSON-encoded string body for POST/PUT/PATCH"},
                "body_encoding": {"type": "string", "enum": ["json", "multipart"], "description": "Body encoding ('json' or 'multipart')"},
                "files": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "path": {"type": "string"},
                            "contentType": {"type": "string"},
                        },
                        "required": ["name", "path"],
                    },
                    "description": "Optional local files inside project to upload via multipart/form-data",
                },
                "scopes": {"type": "array", "items": {"type": "string"}, "description": "Required Open Cloud scopes (e.g. ['universe:read'], ['asset:write', 'asset:read'])"},
                "confirm_high_risk": {"type": "boolean", "description": "Set true ONLY after explicit user confirmation for publish/delete/monetization operations"},
            },
            "required": ["endpoint", "method"],
        },
    },
    {
        "name": "roblox_search_asset",
        "description": "Search Roblox inventory (user, group, universe) or Creator Store for existing models, meshes, images, audio, or packages before uploading duplicates.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search keywords (can be empty when filtering by asset_type)"},
                "asset_type": {"type": "string", "enum": ["Model", "Audio", "Mesh", "MeshPart", "Image", "Decal", "Video", "Package"]},
                "scope": {"type": "string", "enum": ["auto", "creator_store", "user", "group", "universe"], "description": "Search scope (default 'auto')"},
                "max_results": {"type": "integer", "description": "Max results 1-20 (default 8)"},
            },
        },
    },
    {
        "name": "roblox_insert_asset",
        "description": "Insert an existing Roblox asset by numeric assetId (or rbxassetid://) directly into the open Roblox Studio scene.",
        "parameters": {
            "type": "object",
            "properties": {
                "asset_id": {"type": "string", "description": "Numeric Roblox asset ID or rbxassetid:// URI"},
                "asset_name": {"type": "string", "description": "Instance name in Studio"},
                "asset_type": {"type": "string", "enum": ["Model", "Package", "Mesh", "MeshPart", "Image", "Decal", "Audio", "Video", "Animation"]},
                "parent_path": {"type": "string", "description": "Optional DataModel parent path (defaults to Workspace)"},
                "position": {"type": "array", "items": {"type": "number"}, "description": "Optional [x, y, z] world position"},
            },
            "required": ["asset_id"],
        },
    },
    {
        "name": "ask_user",
        "description": "Present a structured interactive decision card (2 to 4 clickable choices) to the user and pause the current turn cleanly until the user clicks an option. Use ONLY when a real creative direction, architecture, or destructive trade-off requires user sign-off; do NOT use for trivial decisions.",
        "parameters": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "Short clear Chinese question for the user to decide"},
                "recap": {"type": "string", "description": "Optional 1-sentence summary of what was already decided or discovered"},
                "step_label": {"type": "string", "description": "Optional progress badge like '方案确认 1/2'"},
                "allow_custom": {"type": "boolean", "description": "Allow user to type a custom answer (default true)"},
                "options": {
                    "type": "array",
                    "description": "2 to 4 concrete clickable choices",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "label": {"type": "string", "description": "Short button label (<= 18 chars)"},
                            "description": {"type": "string", "description": "Concise explanation of this choice"},
                            "recommended": {"type": "boolean"},
                        },
                        "required": ["label"],
                    },
                },
            },
            "required": ["question", "options"],
        },
    },
]

READ_ONLY_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "list_files",
        "read_file",
        "read_image",
        "inspect_glb",
        "build_plan_list",
        "list_workers",
        "qa_check_scripts",
        "qa_check_model",
        "studio_audit_scene",
        "studio_scene_graph",
        "studio_capture_snapshot",
        "studio_evidence_packet",
        "qa_check_ui",
        "find_reference_art",
        "roblox_search_asset",
        "ask_user",
        "read_skill_section",
        "discover_capabilities",
    }
)

STUDIO_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "studio_execute_luau",
        "studio_capture_snapshot",
        "studio_audit_scene",
        "studio_isolate_render_model",
        "studio_capture_motion_preview",
        "studio_verify_gameplay",
        "studio_sync_script",
        "studio_save_place",
        "studio_scene_graph",
        "studio_apply_scene_patch",
        "studio_evidence_packet",
        "roblox_open_cloud_upload_asset",
        "roblox_open_cloud_invoke",
        "roblox_search_asset",
        "roblox_insert_asset",
        "qa_check_security",
        "qa_check_ui",
    }
)

_READ_SKILL_SECTION_SCHEMA: dict[str, Any] = {
    "name": "read_skill_section",
    "description": (
        "按需读取本地专项经验 Skill 的指定章节、参数表或完整代码模板，或只读浏览/搜索全部 51 个正式 Skill 目录"
        "（mode='catalog' 列出目录，mode='search' 按自然语言或关键词搜索，默认 mode='read' 读取章节）。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "enum": ["read", "catalog", "search"],
                "description": "操作模式：'read'（默认，读取指定 Skill 章节）、'catalog'（只读列出 Skill 目录）、'search'（只读搜索匹配 Skill ID）。",
            },
            "skill_id": {
                "type": "string",
                "description": "Skill ID 或文件名（如 spatial_3d_audio_attenuation_occlusion_reverb 或 vehicles_mechs）。mode='read' 时必填。",
            },
            "query": {
                "type": "string",
                "description": "mode='search'（或带过滤的 mode='catalog'）时的搜索词或用户自然语言描述。",
            },
            "cluster": {
                "type": "string",
                "description": "可选领域过滤：modeling / level_design / lighting_atmosphere / gameplay / animation_vfx / ui_hud / audio。",
            },
            "limit": {
                "type": "integer",
                "description": "目录或搜索返回的最大条目数（默认 search=8 / catalog=51）。",
            },
            "section": {
                "type": "string",
                "description": "要读取的章节：'1'..'5'、'code'（仅代码模板）、'full'（全文不含出处）或章节标题关键词。默认 'code'。",
            },
        },
        "required": [],
    },
}

TOOL_SCHEMAS.append(_READ_SKILL_SECTION_SCHEMA)

_DISCOVER_CAPABILITIES_SCHEMA: dict[str, Any] = {
    "name": "discover_capabilities",
    "description": (
        "动态查询本轮实际可用的真实能力清单（严格与当前轮下发工具集合一致）："
        "返回 availableInCurrentTurn、allCapabilities、unavailableInCurrentTurn（含不可用原因与启用方式）、"
        "51 个正式 Skill 分类、引擎适配状态与安全护栏。"
        "如需在当前轮临时解锁未下发但获允许的工具，可传 request_tools 或 request_domain（由宿主独立校验权限）。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "可选关键词或自然语言需求，过滤匹配的工具、Skill 与引擎能力。",
            },
            "domain": {
                "type": "string",
                "description": "可选领域过滤（如 modeling / map / vfx / audio / code / qa / studio / skills）。",
            },
            "request_tools": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选：申请在当前轮临时解锁的工具名列表（宿主会校验只读/Studio/引擎权限）。",
            },
            "request_domain": {
                "type": "string",
                "description": "可选：申请在当前轮临时解锁的领域名（如 level_design / map_level / modeling）。",
            },
        },
        "required": [],
    },
}

TOOL_SCHEMAS.append(_DISCOVER_CAPABILITIES_SCHEMA)


def _classify_tool_domain(tool_name: str, desc: str) -> str:
    n = str(tool_name or "").lower()
    if n in ("read_skill_section", "discover_capabilities"):
        return "skills"
    if "vfx" in n:
        return "vfx"
    if "map_editor" in n:
        return "map"
    if "asset_workbench" in n or "model" in n or "blender" in n or "sculta" in n or "glb" in n:
        return "modeling"
    if "creation_flow" in n:
        return "flow"
    if "playable" in n or "verify_gameplay" in n:
        return "playtest"
    if "qa_" in n or "evidence" in n or "audit" in n:
        return "qa"
    if n.startswith("studio_") or n.startswith("roblox_"):
        return "studio"
    if "file" in n or "command" in n or "diff" in n:
        return "code"
    if "multi_engine" in n:
        return "multi_engine"
    if "m4_" in n:
        return "m4"
    return "general"


_DESTRUCTIVE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "studio_execute_luau",
        "studio_apply_scene_patch",
        "roblox_open_cloud_upload_asset",
        "roblox_open_cloud_invoke",
        "roblox_insert_asset",
    }
)

_DISABLED_LOCAL_SUBAGENT_TOOLS: frozenset[str] = frozenset(
    {
        "spawn_worker",
        "delegate_subagent",
    }
)

_REQUEST_DOMAIN_TOOLS: dict[str, tuple[str, ...]] = {
    "level_design": ("map_editor_action", "studio_scene_graph", "studio_audit_scene"),
    "map_level": ("map_editor_action", "studio_scene_graph", "studio_audit_scene", "vfx_workbench_action"),
    "map": ("map_editor_action", "studio_scene_graph", "studio_audit_scene"),
    "modeling": ("asset_workbench_action", "inspect_glb", "sculta_eval", "blender_run", "model_part_sculpt"),
    "scene_prop_foliage": ("asset_workbench_action", "map_editor_action", "inspect_glb"),
    "vfx": ("vfx_workbench_action",),
    "animation_vfx": ("vfx_workbench_action", "studio_capture_motion_preview"),
    "lighting_atmosphere": ("map_editor_action", "vfx_workbench_action", "studio_scene_graph"),
    "playtest": ("playable_loop_action", "studio_verify_gameplay"),
}


def _describe_tool_entry(t: dict[str, Any], *, compact: bool = False) -> dict[str, Any]:
    tname = str(t.get("name") or "")
    tdesc = str(t.get("description") or "")
    tdom = _classify_tool_domain(tname, tdesc)
    is_ro = tname in READ_ONLY_TOOL_NAMES
    if is_ro:
        side_effect = "read_only"
    elif tname in _DESTRUCTIVE_TOOL_NAMES:
        side_effect = "destructive"
    else:
        side_effect = "mutating"
    params_obj = t.get("parameters") if isinstance(t.get("parameters"), dict) else {}
    props = params_obj.get("properties") if isinstance(params_obj.get("properties"), dict) else {}
    req = list(params_obj.get("required") or [])
    studio_req = tname in STUDIO_TOOL_NAMES
    verification = (
        "none_read_only"
        if is_ro
        else ("studio_readback" if studio_req or tname in ("map_editor_action", "vfx_workbench_action", "creation_flow_action", "playable_loop_action") else "local_readback")
    )
    recovery = (
        "not_needed"
        if is_ro
        else ("checkpoint_or_3way_undo" if tname in ("map_editor_action", "creation_flow_action", "asset_workbench_action", "vfx_workbench_action", "playable_loop_action", "write_file", "edit_file") else "manual_or_checkpoint")
    )
    if compact:
        return {
            "name": tname,
            "domain": tdom,
            "readOnly": is_ro,
            "sideEffect": side_effect,
            "studioRequired": studio_req,
        }
    return {
        "name": tname,
        "domain": tdom,
        "readOnly": is_ro,
        "sideEffect": side_effect,
        "studioRequired": studio_req,
        "scope": "studio" if studio_req else ("workbench" if tname.endswith("_action") else "local"),
        "requiredParams": req[:6],
        "paramNames": list(props.keys())[:10],
        "verification": verification,
        "recovery": recovery,
        "description": tdesc[:80],
    }


def _explain_unavailable_tool(
    tname: str,
    *,
    read_only: bool,
    allow_studio: bool,
    workflow_domain: str,
    micro_fast: bool,
    strength_profile: dict[str, Any] | None,
    task_stage: str,
    studio_connected: bool,
    engine: str,
    legacy_domain_filter: bool = False,
) -> tuple[str, str]:
    if tname in _DISABLED_LOCAL_SUBAGENT_TOOLS:
        return "disabled_by_policy", "本地自定义子代理委派工具默认保持关闭。"
    if read_only and tname not in READ_ONLY_TOOL_NAMES:
        return "read_only_mode", "当前为只读模式（Ask/Plan/QA）；切换至可执行 Agent 模式后可用。"
    if not allow_studio and tname in STUDIO_TOOL_NAMES:
        return "requires_studio_connection", "当前会话禁止访问 Studio 或为离线隔离角色；启用 Studio 连接后可用。"
    if engine == "godot" and tname in ("roblox_open_cloud_upload_asset", "roblox_open_cloud_invoke", "roblox_search_asset", "roblox_insert_asset", "vfx_workbench_action"):
        return "unsupported_on_engine", "当前引擎适配器（godot）不支持该操作；切换至 Roblox 项目后可用。"
    if micro_fast and tname in _MICRO_FAST_EXCLUDED_TOOLS:
        return "micro_fast_pruned", "极速通道（micro_fast）裁剪了重型工具；可通过 discover_capabilities(request_tools=[...]) 申请或切换标准/持续模式。"
    if strength_profile and isinstance(strength_profile, dict) and strength_profile.get("allowBatchMutations") is False and tname in _BATCH_MUTATION_TOOLS:
        return "strength_tier_gated", "当前模型强度档位限制批量写入；需升级强度档位或拆分为单步写入。"
    stage_l = (task_stage or "").strip().lower()
    if stage_l in ("verify", "audit", "qa", "inspect") and tname in _VERIFY_STAGE_EXCLUDED_TOOLS:
        return "requires_scope_expansion", "当前处于验收/质检阶段，已收窄写入工具；可在执行阶段或通过 request_tools 申请解锁。"
    dom = (workflow_domain or "").strip().lower()
    if legacy_domain_filter and dom and dom not in ("auto", "design_orchestration"):
        if tname in _DOMAIN_EXCLUDED_TOOLS.get(dom, frozenset()):
            return "requires_scope_expansion", f"当前领域（{dom}）未默认下发该工具；可调用 discover_capabilities(request_tools=['{tname}']) 申请本轮临时解锁。"
        if dom in ("ui_hud", "audio_camera_feel", "gameplay_system", "debug_qa_opt") and tname in _AUDIO_UI_EXCLUDED_WORKBENCH_TOOLS:
            return "requires_scope_expansion", f"当前领域（{dom}）默认精简了跨领域工作台工具；可调用 discover_capabilities(request_tools=['{tname}']) 申请本轮解锁。"
        if dom == "lighting_atmosphere" and tname in {"model_part_sculpt", "blender_run", "sculta_eval", "inspect_glb", "asset_workbench_action"}:
            return "requires_scope_expansion", f"当前领域（{dom}）未默认下发建模工具；可调用 discover_capabilities(request_tools=['{tname}']) 申请解锁。"
    if tname in STUDIO_TOOL_NAMES and not studio_connected:
        return "requires_studio_connection", "请先打开 Roblox Studio 测试 Place 并确认 Companion 插件已连接。"
    return "requires_scope_expansion", f"可通过 discover_capabilities(request_tools=['{tname}']) 申请在当前轮解锁。"


def build_capability_manifest(
    *,
    engine: str = "roblox",
    studio_connected: bool = False,
    studio_count: int = 0,
    query: str = "",
    domain: str = "",
    read_only: bool = False,
    allow_studio: bool = True,
    workflow_domain: str = "",
    micro_fast: bool = False,
    strength_profile: dict[str, Any] | None = None,
    task_stage: str = "",
    expanded_tools: set[str] | frozenset[str] | list[str] | tuple[str, ...] | None = None,
    legacy_domain_filter: bool = False,
) -> dict[str, Any]:
    """Dynamically assemble the real, single-source GameCraft capability manifest.

    `availableInCurrentTurn` is computed strictly from `get_tool_schemas(...)` with
    the exact same turn filter arguments used by all 4 orchestrator protocol loops.
    Discovery NEVER grants execution authority.
    """
    from .knowledge import list_skills_catalog, search_skills
    from ..engines.multi_engine_adapter import ENGINE_CAPABILITIES

    eng = str(engine or "roblox").strip().lower() or "roblox"
    q = str(query or "").strip()
    q_low = q.lower()
    dom_filter = str(domain or "").strip().lower()
    exp_set = set(expanded_tools or ())

    active_schemas = get_tool_schemas(
        read_only=read_only,
        allow_studio=allow_studio,
        workflow_domain=workflow_domain,
        micro_fast=micro_fast,
        strength_profile=strength_profile,
        task_stage=task_stage,
        expanded_tools=exp_set,
        legacy_domain_filter=legacy_domain_filter,
    )
    active_names = {str(t.get("name") or "") for t in active_schemas}

    available_in_turn: list[dict[str, Any]] = []
    by_domain: dict[str, list[dict[str, Any]]] = {}
    matched_tools: list[dict[str, Any]] = []
    for t in active_schemas:
        full_entry = _describe_tool_entry(t)
        compact_entry = _describe_tool_entry(t, compact=True)
        if dom_filter and dom_filter != full_entry["domain"]:
            continue
        available_in_turn.append(compact_entry)
        by_domain.setdefault(compact_entry["domain"], []).append(compact_entry)
        if q:
            hay = f"{full_entry['name']} {full_entry['domain']} {full_entry['description']}".lower()
            if q_low in hay or any(tok in hay for tok in q_low.split() if len(tok) >= 2):
                matched_tools.append(full_entry)

    all_capabilities: list[dict[str, Any]] = []
    unavailable_in_turn: list[dict[str, Any]] = []
    for t in TOOL_SCHEMAS:
        entry = _describe_tool_entry(t, compact=True)
        if dom_filter and dom_filter != entry["domain"]:
            continue
        all_capabilities.append(entry)
        if entry["name"] not in active_names:
            reason, how = _explain_unavailable_tool(
                entry["name"],
                read_only=read_only,
                allow_studio=allow_studio,
                workflow_domain=workflow_domain,
                micro_fast=micro_fast,
                strength_profile=strength_profile,
                task_stage=task_stage,
                studio_connected=studio_connected,
                engine=eng,
                legacy_domain_filter=legacy_domain_filter,
            )
            unavailable_in_turn.append(
                {
                    **entry,
                    "reason": reason,
                    "howToEnable": how,
                }
            )

    cat = list_skills_catalog(limit=51)
    skills_clusters: dict[str, int] = {}
    for s in cat.get("skills") or []:
        c = str(s.get("cluster") or "other")
        skills_clusters[c] = skills_clusters.get(c, 0) + 1
    matched_skills = search_skills(q, limit=8).get("skills", []) if q else []

    eng_caps_raw = ENGINE_CAPABILITIES.get(eng) or {}
    eng_caps: dict[str, Any] = {}
    matched_engine_caps: list[dict[str, Any]] = []
    for op_name, meta in eng_caps_raw.items():
        st = str(meta.get("status") or "unsupported")
        if st == "supported" and eng == "roblox" and not studio_connected:
            eff_status = "requires_studio_connection"
        else:
            eff_status = st
        rec = {
            "operation": op_name,
            "status": eff_status,
            "note": str(meta.get("note") or ""),
            **({"alternative": str(meta["alternative"])} if meta.get("alternative") else {}),
        }
        eng_caps[op_name] = rec
        if q and (q_low in f"{op_name} {rec['note']}".lower()):
            matched_engine_caps.append(rec)

    eng_caps["spatial_probe"] = {
        "operation": "spatial_probe",
        "status": "supported" if (eng == "roblox" and studio_connected) else ("requires_studio_connection" if eng == "roblox" else "unsupported"),
        "note": "Live Roblox workspace:Raycast ground height/normal/slope & LOS occlusion probe (slopeVerified=true when connected).",
    }
    eng_caps["playtest_recovery"] = {
        "operation": "playtest_recovery",
        "status": "supported" if eng == "roblox" else "unsupported",
        "note": "Pre-playtest baseline snapshot + try/finally Studio Edit-mode restore & temporary fixture cleanup.",
    }
    for extra_cap in (eng_caps["spatial_probe"], eng_caps["playtest_recovery"]):
        if q and (q_low in f"{extra_cap['operation']} {extra_cap['note']}".lower()):
            matched_engine_caps.append(extra_cap)

    limitations = [
        "自定义本地子代理委派工具默认保持关闭（由用户在主会话直接调度）。",
        "Roblox Studio 实机写入/读回与试玩验证需要打开 Place 且 Companion 插件已连接。",
        "Godot 适配器仅支持局部 .tscn 变换/读回；VFX 挂点、Open Cloud 与 Luau 试玩为不支持状态。",
        "VFX 离线工作台预览为近似视觉预览，最终粒子效果以 Studio 实机读回为准。",
    ]
    if not studio_connected:
        limitations.insert(0, "当前未检测到已连接的 Roblox Studio 实机 Place（本地草稿、Skill、地图离线准备仍可用）。")

    guardrails = [
        "发现目录不授予执行权限：只读模式或未连接 Studio 时，执行器独立拒绝任何越权调用。",
        "高风险操作（清空/批量删除/实机写回）与硬约束冲突必须通过服务端单次确认计划（pendingOperationId）。",
        "一键撤回仅在回执 status='committed' 且 mutated=true 且绑定本轮 checkpointId/undoToken 时可用。",
        "所有 Studio 写回与 VFX 挂载在写入前验证 target projectId 与 studioId，工程切换或副本同名立即停写。",
        "地形与实例编辑采用三方对比保护人工修改，并记录不可变 assetVersionId。",
    ]

    return {
        "ok": True,
        "routingMode": "model_decides",
        "modelDecides": True,
        "keywordRouting": False,
        "engine": eng,
        "connected": bool(studio_connected),
        "studioCount": int(studio_count),
        "turnContext": {
            "workflowDomain": str(workflow_domain or ""),
            "microFast": bool(micro_fast),
            "readOnly": bool(read_only),
            "allowStudio": bool(allow_studio),
            "taskStage": str(task_stage or ""),
            "expandedTools": sorted(exp_set),
            "legacyDomainFilter": bool(legacy_domain_filter),
        },
        "toolCount": len(active_schemas),
        "globalToolCount": len(TOOL_SCHEMAS),
        "availableInCurrentTurn": available_in_turn,
        "allCapabilities": all_capabilities,
        "unavailableInCurrentTurn": unavailable_in_turn,
        "availableSkills": int(cat.get("total") or 0),
        "skillClusters": skills_clusters,
        "capabilities": by_domain,
        "engineCapabilities": eng_caps,
        "limitations": limitations,
        "guardrails": guardrails,
        **({"query": q, "matched": {"tools": matched_tools, "skills": matched_skills, "engineCapabilities": matched_engine_caps}} if q else {}),
    }

from .creator_workbench_tools import (
    CREATOR_WORKBENCH_TOOL_NAMES,
    CREATOR_WORKBENCH_TOOL_SCHEMAS,
    execute_creator_workbench_tool,
)

TOOL_SCHEMAS.extend(CREATOR_WORKBENCH_TOOL_SCHEMAS)

READ_ONLY_TOOL_SCHEMAS: list[dict[str, Any]] = [
    t for t in TOOL_SCHEMAS if t["name"] in READ_ONLY_TOOL_NAMES
]


_MICRO_FAST_EXCLUDED_TOOLS: frozenset[str] = frozenset(
    {
        "model_part_sculpt",
        "blender_run",
        "sculta_eval",
        "generate_concept_art",
        "find_reference_art",
        "roblox_open_cloud_upload_asset",
        "roblox_open_cloud_invoke",
        "roblox_search_asset",
        "roblox_insert_asset",
        "desktop_ui_control",
        "spawn_worker",
        "list_workers",
        "build_plan_upsert",
        "build_step_update",
        "save_experience_memory",
    }
)

_DOMAIN_EXCLUDED_TOOLS: dict[str, frozenset[str]] = {
    "gameplay_system": frozenset(
        {
            "model_part_sculpt",
            "blender_run",
            "sculta_eval",
            "inspect_glb",
            "generate_concept_art",
            "find_reference_art",
            "desktop_ui_control",
        }
    ),
    "ui_hud": frozenset(
        {
            "model_part_sculpt",
            "blender_run",
            "sculta_eval",
            "inspect_glb",
            "generate_concept_art",
            "find_reference_art",
            "desktop_ui_control",
        }
    ),
    "debug_qa_opt": frozenset(
        {
            "model_part_sculpt",
            "blender_run",
            "sculta_eval",
            "inspect_glb",
            "generate_concept_art",
            "find_reference_art",
            "desktop_ui_control",
        }
    ),
    "animation_vfx": frozenset(
        {
            "model_part_sculpt",
            "generate_concept_art",
            "find_reference_art",
            "desktop_ui_control",
            "roblox_open_cloud_upload_asset",
            "roblox_open_cloud_invoke",
        }
    ),
    "map_level": frozenset({"model_part_sculpt", "desktop_ui_control"}),
    "character_outfit": frozenset({"desktop_ui_control", "qa_check_ui", "qa_check_security"}),
    "scene_prop_foliage": frozenset({"desktop_ui_control", "qa_check_ui", "qa_check_security"}),
}


_BATCH_MUTATION_TOOLS: frozenset[str] = frozenset(
    {
        "studio_apply_scene_patch",
    }
)

_VERIFY_STAGE_EXCLUDED_TOOLS: frozenset[str] = frozenset(
    {
        "model_part_sculpt",
        "blender_run",
        "generate_concept_art",
        "find_reference_art",
        "roblox_open_cloud_upload_asset",
        "roblox_open_cloud_invoke",
        "roblox_insert_asset",
        "desktop_ui_control",
    }
)

_AUDIO_UI_EXCLUDED_WORKBENCH_TOOLS: frozenset[str] = frozenset(
    {
        "model_part_sculpt",
        "blender_run",
        "sculta_eval",
        "inspect_glb",
        "generate_concept_art",
        "find_reference_art",
        "desktop_ui_control",
        "roblox_open_cloud_upload_asset",
        "roblox_open_cloud_invoke",
        "map_editor_action",
        "asset_workbench_action",
        "vfx_workbench_action",
    }
)


def estimate_tool_schemas_tokens(schemas: list[dict[str, Any]]) -> int:
    """Estimate approximate prompt tokens consumed by a list of tool schemas."""
    if not schemas:
        return 0
    from .knowledge import estimate_tokens
    return estimate_tokens(json.dumps(schemas, ensure_ascii=False))


def get_tool_schemas(
    *,
    read_only: bool = False,
    allow_studio: bool = True,
    workflow_domain: str = "",
    micro_fast: bool = False,
    strength_profile: dict[str, Any] | None = None,
    task_stage: str = "",
    expanded_tools: set[str] | frozenset[str] | list[str] | tuple[str, ...] | None = None,
    legacy_domain_filter: bool = False,
) -> list[dict[str, Any]]:
    """Return host-approved tool schemas.

    Domain labels do not restrict the live Agent by default. The model receives
    the complete capability set and chooses the relevant tools. The historical
    domain pruning remains available only when ``legacy_domain_filter=True``
    for old reports and migration fixtures.
    """
    if workflow_domain == "editor_plan" and read_only and not allow_studio:
        return []
    base = READ_ONLY_TOOL_SCHEMAS if read_only else TOOL_SCHEMAS
    excluded: set[str] = set()
    if not allow_studio:
        excluded.update(STUDIO_TOOL_NAMES)
    if micro_fast:
        excluded.update(_MICRO_FAST_EXCLUDED_TOOLS)
    else:
        dom = (workflow_domain or "").strip().lower()
        if legacy_domain_filter and dom and dom not in ("auto", "design_orchestration"):
            if dom in _DOMAIN_EXCLUDED_TOOLS:
                excluded.update(_DOMAIN_EXCLUDED_TOOLS[dom])
            if dom in ("ui_hud", "audio_camera_feel", "gameplay_system", "debug_qa_opt"):
                excluded.update(_AUDIO_UI_EXCLUDED_WORKBENCH_TOOLS)
            elif dom == "lighting_atmosphere":
                excluded.update({"model_part_sculpt", "blender_run", "sculta_eval", "inspect_glb", "asset_workbench_action"})
    if strength_profile and isinstance(strength_profile, dict):
        if strength_profile.get("allowBatchMutations") is False:
            excluded.update(_BATCH_MUTATION_TOOLS)
    stage_l = (task_stage or "").strip().lower()
    if stage_l in ("verify", "audit", "qa", "inspect"):
        excluded.update(_VERIFY_STAGE_EXCLUDED_TOOLS)

    # Apply host-approved turn-scoped expansions ONLY for domain/micro_fast/stage exclusions.
    # NEVER bypass read_only, allow_studio=False, strength tier gates, or disabled subagent policy!
    if expanded_tools:
        for req_name in expanded_tools:
            rn = str(req_name or "").strip()
            if not rn or rn in _DISABLED_LOCAL_SUBAGENT_TOOLS:
                continue
            if read_only and rn not in READ_ONLY_TOOL_NAMES:
                continue
            if not allow_studio and rn in STUDIO_TOOL_NAMES:
                continue
            if strength_profile and isinstance(strength_profile, dict) and strength_profile.get("allowBatchMutations") is False and rn in _BATCH_MUTATION_TOOLS:
                continue
            excluded.discard(rn)

    excluded.discard("read_skill_section")
    excluded.discard("discover_capabilities")
    if not excluded:
        return list(base)
    return [t for t in base if t["name"] not in excluded]


class LocalToolExecutor:
    """Executes native local tools safely inside the selected project root."""

    def __init__(
        self,
        project_id: str,
        project_root: Path,
        studio_bridge: StudioBridge,
        *,
        project_kind: str = "roblox",
        reference_camera: dict[str, Any] | None = None,
        reference_image: Path | None = None,
        reference_multiview: list[dict[str, Any]] | None = None,
        db: Any = None,
        engine_cfg: dict[str, Any] | None = None,
        active_provider: str = "",
        active_model: str = "",
        worker_manager: Any = None,
        desktop_uia: Any = None,
        read_only: bool = False,
        allow_studio: bool = True,
        on_visual_progress: Any = None,
        evolution_run_id: str = "",
        evolution_title: str = "",
        user_text: str = "",
    ):
        self.project_id = project_id
        self.project_root = project_root.resolve()
        self.project_kind = project_kind or "roblox"
        self.studio_bridge = studio_bridge
        self.user_text = str(user_text or "")
        self.reference_camera = reference_camera
        self.reference_image = reference_image
        self.reference_multiview = list(reference_multiview or [])
        self.db = db
        self.engine_cfg = engine_cfg or {}
        self.active_provider = active_provider
        self.active_model = active_model
        self.worker_manager = worker_manager
        self.desktop_uia = desktop_uia
        self.read_only = bool(read_only)
        self.allow_studio = bool(allow_studio)
        self.on_visual_progress = on_visual_progress
        self.evolution_run_id = evolution_run_id or f"evo_{uuid.uuid4().hex[:8]}"
        self.evolution_title = (evolution_title or "").strip()[:60]
        self.evolution_kind: str = "map"
        self.evolution_steps: list[dict[str, Any]] = []
        self._evolution_before_captured = False
        self._last_live_progress_ts = 0.0
        self.studio_touched = False
        self.studio_mutated = False
        self.studio_mutation_attempted = False
        self.studio_mutation_confirmed = False
        self.studio_last_mutation_failed = False
        self.studio_failed_mutations: list[str] = []
        self.studio_disconnected = False
        self.studio_disconnect_error = ""
        self.code_touched_files: list[str] = []
        self.remote_scripts_touched: list[str] = []
        self.touched_model_paths: list[str] = []
        self.model_touched = False
        self.model_draft: dict[str, Any] | None = None
        self.deep_model_audited = False
        self.security_verified = False
        self.motion_verified = False
        self.gameplay_verified = False
        self.gameplay_passed: bool | None = None
        self.gameplay_errors: list[str] = []
        self.visual_verified = False
        self.spatial_readback_verified = False
        self.studio_over_mutation_defects: list[str] = []
        self._turn_spatial_baseline: dict[str, Any] | None = None
        self.capture_unavailable = False
        self._capture_fail_count = 0
        self.loop_exhausted = False
        self.pending_decision: dict[str, Any] | None = None
        self.pending_vision_images: list[tuple[Path, str]] = []
        self.concept_art_payloads: list[dict[str, Any]] = []
        self.latest_visual_kind: str = ""
        self.latest_snapshot_payload: dict[str, Any] | None = None
        self.latest_isolation_result: dict[str, Any] | None = None
        self.latest_motion_result: dict[str, Any] | None = None
        self.latest_gameplay_result: dict[str, Any] | None = None
        self.latest_render_path: Path | None = None
        self.archived_luau_scripts: list[str] = []
        # R2.1: Active turn context & host-approved scope expansions for discover_capabilities parity
        self.turn_workflow_domain: str = ""
        self.turn_micro_fast: bool = False
        self.turn_strength_profile: dict[str, Any] | None = None
        self.turn_task_stage: str = ""
        self.expanded_tools: set[str] = set()

    def set_turn_tool_context(
        self,
        *,
        workflow_domain: str = "",
        micro_fast: bool = False,
        strength_profile: dict[str, Any] | None = None,
        task_stage: str = "",
    ) -> None:
        self.turn_workflow_domain = str(workflow_domain or "")
        self.turn_micro_fast = bool(micro_fast)
        self.turn_strength_profile = dict(strength_profile) if isinstance(strength_profile, dict) else None
        self.turn_task_stage = str(task_stage or "")

    def request_scope_expansion(
        self,
        *,
        request_tools: list[str] | None = None,
        request_domain: str = "",
        studio_connected: bool = False,
    ) -> dict[str, Any]:
        """Host-enforced controlled expansion for the current turn (never grants unauthorized access)."""
        known_names = {str(t.get("name") or "") for t in TOOL_SCHEMAS}
        candidates: list[str] = []
        for x in request_tools or []:
            s = str(x or "").strip()
            if s and s not in candidates:
                candidates.append(s)
        rdom = str(request_domain or "").strip().lower()
        if rdom and rdom in _REQUEST_DOMAIN_TOOLS:
            for s in _REQUEST_DOMAIN_TOOLS[rdom]:
                if s not in candidates:
                    candidates.append(s)
        approved: list[str] = []
        denied: list[dict[str, str]] = []
        for tname in candidates:
            if tname not in known_names:
                denied.append({"tool": tname, "reason": "denied_unknown_tool"})
                continue
            if tname in _DISABLED_LOCAL_SUBAGENT_TOOLS:
                denied.append({"tool": tname, "reason": "denied_disabled_by_policy"})
                continue
            if self.read_only and tname not in READ_ONLY_TOOL_NAMES:
                denied.append({"tool": tname, "reason": "denied_read_only_mode"})
                continue
            if not self.allow_studio and tname in STUDIO_TOOL_NAMES:
                denied.append({"tool": tname, "reason": "denied_studio_forbidden"})
                continue
            if tname in STUDIO_TOOL_NAMES and not studio_connected:
                denied.append({"tool": tname, "reason": "denied_studio_disconnected"})
                continue
            if (
                self.turn_strength_profile
                and self.turn_strength_profile.get("allowBatchMutations") is False
                and tname in _BATCH_MUTATION_TOOLS
            ):
                denied.append({"tool": tname, "reason": "denied_strength_tier_gated"})
                continue
            self.expanded_tools.add(tname)
            approved.append(tname)
        return {
            "requestedTools": candidates,
            "requestedDomain": rdom,
            "approved": approved,
            "denied": denied,
            "expandedTools": sorted(self.expanded_tools),
        }

    def _track_script_file(self, rel_path: str, content: str = "") -> None:
        if rel_path not in self.code_touched_files:
            self.code_touched_files.append(rel_path)
        low = rel_path.lower()
        if low.endswith((".luau", ".lua")) and (
            "remote" in low
            or "server" in low
            or any(tok in content for tok in ("OnServerEvent", "OnServerInvoke", "RemoteEvent", "RemoteFunction"))
        ):
            if rel_path not in self.remote_scripts_touched:
                self.remote_scripts_touched.append(rel_path)

    def _track_model_path(self, raw_path: str | None) -> None:
        if not raw_path:
            return
        try:
            p = _safe_project_path(self.project_root, str(raw_path))
            if p.suffix.lower() in (".glb", ".gltf", ".fbx", ".obj", ".stl", ".blend"):
                rel = p.relative_to(self.project_root).as_posix()
                if rel not in self.touched_model_paths:
                    self.touched_model_paths.append(rel)
                self.deep_model_audited = False
        except Exception:
            pass

    def _record_studio_disconnect(self, err: Any) -> bool:
        if _is_studio_disconnect_error(err):
            self.studio_disconnected = True
            self.studio_disconnect_error = str(err or "")[:220]
            return True
        return False

    async def _capture_spatial_objects_map(self) -> dict[str, Any] | None:
        """Read live managed-object spatial snapshot for pre/post diffing."""
        try:
            from ..engines.map_editor import build_inspect_instance_spatial_luau
            raw = await self.studio_bridge.execute_luau(build_inspect_instance_spatial_luau([]), timeout=15)
            if isinstance(raw, dict):
                if raw.get("errorCode") or raw.get("isError") is True:
                    return None
                objs = raw.get("objects")
                if isinstance(objs, dict):
                    return objs
                if isinstance(objs, list):
                    return {
                        str(o.get("objectId") or o.get("id") or o.get("name") or i): o
                        for i, o in enumerate(objs)
                        if isinstance(o, dict)
                    }
        except Exception:
            return None
        return None

    def _handle_capture_failure(self, exc: Exception) -> dict[str, Any]:
        self._capture_fail_count += 1
        self.capture_unavailable = True
        return {
            "ok": False,
            "captureUnavailable": True,
            "error": str(exc)[:240],
            "guidance": (
                "Viewport screenshot capture is unavailable in this environment; "
                "do NOT retry studio_capture_snapshot or search for PNG files — "
                "verify live changes via creation_flow_action('inspect_instance_spatial') "
                "or creation_flow_action('verify_instance_constraints')."
            ),
        }

    def _archive_mutating_luau(self, script_src: str) -> str:
        """Keep a lightweight local hot-backup of substantial mutating Luau scripts outside user's src/."""
        if len(script_src) < 180:
            return ""
        try:
            safe_pid = re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fff]+", "_", (self.project_id or "").strip()).strip("._") or "project"
            out_dir = SNAPSHOTS_DIR.parent / "stage_scripts" / safe_pid
            out_dir.mkdir(parents=True, exist_ok=True)
            fname = f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.luau"
            out_path = out_dir / fname
            out_path.write_text(script_src, encoding="utf-8")
            self.archived_luau_scripts.append(str(out_path))
            existing = sorted(out_dir.glob("*.luau"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in existing[40:]:
                try:
                    old.unlink()
                except OSError:
                    pass
            return str(out_path)
        except OSError:
            return ""

    def _queue_vision_image(self, path_val: str | Path | None, label: str = "") -> None:
        if not path_val:
            return
        try:
            p = Path(path_val)
            if p.is_file():
                # Avoid duplicate consecutive images
                if not any(existing[0] == p for existing in self.pending_vision_images):
                    self.pending_vision_images.append((p, label or p.name))
                if len(self.pending_vision_images) > 3:
                    self.pending_vision_images = self.pending_vision_images[-3:]
        except OSError:
            pass

    def pop_pending_vision_images(self) -> list[tuple[Path, str]]:
        imgs = list(self.pending_vision_images)
        self.pending_vision_images.clear()
        return imgs

    def seed_before_frame(self, image_url: str, label: str = "初始状态", kind: str = "map") -> None:
        if not image_url or self._evolution_before_captured:
            return
        self._evolution_before_captured = True
        self.evolution_kind = kind or self.evolution_kind
        self.evolution_steps.append(
            {
                "index": 0,
                "phase": "before",
                "kind": self.evolution_kind,
                "label": label,
                "imageUrl": image_url,
                "modelPath": "",
                "ts": time.time(),
            }
        )

    async def emit_visual_progress(
        self,
        *,
        phase: str = "step",
        kind: str = "map",
        label: str = "",
        image_path: str | Path | None = None,
        image_url: str = "",
        model_path: str = "",
    ) -> dict[str, Any] | None:
        resolved_url = image_url
        if not resolved_url and image_path:
            try:
                p = Path(image_path)
                if p.is_file():
                    resolved_url = await asyncio.to_thread(
                        save_progress_frame_from_path,
                        self.project_id,
                        self.evolution_run_id,
                        p,
                        f"{phase}_{len(self.evolution_steps)}",
                    )
            except Exception:
                resolved_url = ""
        if not resolved_url and not model_path:
            return None
        if kind:
            self.evolution_kind = kind
        step_entry = {
            "index": len(self.evolution_steps),
            "phase": phase,
            "kind": self.evolution_kind,
            "label": label or ("初始状态" if phase == "before" else ("最终效果" if phase == "final" else f"演进步骤 #{len(self.evolution_steps)}")),
            "imageUrl": resolved_url,
            "modelPath": model_path or (self.touched_model_paths[-1] if self.touched_model_paths else ""),
            "ts": time.time(),
        }
        # Avoid back-to-back duplicate URLs unless a model hot-reloaded
        if (
            self.evolution_steps
            and resolved_url
            and self.evolution_steps[-1].get("imageUrl") == resolved_url
            and not model_path
            and phase != "final"
        ):
            return self.evolution_steps[-1]
        self.evolution_steps.append(step_entry)
        if phase == "before":
            self._evolution_before_captured = True
        if self.on_visual_progress:
            try:
                img_steps = [s for s in self.evolution_steps if s.get("imageUrl")]
                before_u = img_steps[0]["imageUrl"] if img_steps else ""
                after_u = img_steps[-1]["imageUrl"] if img_steps else ""
                await self.on_visual_progress(
                    {
                        "type": "visual_progress",
                        "runId": self.evolution_run_id,
                        "projectId": self.project_id,
                        "title": self.evolution_title or "实时制作演进",
                        "phase": phase,
                        "kind": self.evolution_kind,
                        "step": step_entry,
                        "steps": list(self.evolution_steps[-24:]),
                        "beforeUrl": before_u,
                        "afterUrl": after_u,
                        "modelPath": step_entry["modelPath"],
                    }
                )
            except Exception:
                pass
        return step_entry

    async def _ensure_before_studio_frame(self, label: str = "修改前初始实机") -> None:
        if self._evolution_before_captured or not self.allow_studio or self.studio_disconnected:
            return
        self._evolution_before_captured = True
        tmp_png: Path | None = None
        try:
            QUICK_FRAMES_DIR.mkdir(parents=True, exist_ok=True)
            tmp_png = QUICK_FRAMES_DIR / f"evo_b_{uuid.uuid4().hex[:8]}.png"
            await asyncio.wait_for(self.studio_bridge.capture_image(tmp_png), timeout=8.0)
            if tmp_png.is_file():
                await self.emit_visual_progress(phase="before", kind="map", label=label, image_path=tmp_png)
        except Exception:
            pass
        finally:
            if tmp_png and tmp_png.is_file():
                try:
                    tmp_png.unlink()
                except OSError:
                    pass

    async def _maybe_capture_live_studio_step(self, label: str = "实时改动进度") -> None:
        if not self.allow_studio or self.studio_disconnected:
            return
        now = time.time()
        if now - self._last_live_progress_ts < 3.2:
            return
        self._last_live_progress_ts = now
        tmp_png: Path | None = None
        try:
            QUICK_FRAMES_DIR.mkdir(parents=True, exist_ok=True)
            tmp_png = QUICK_FRAMES_DIR / f"evo_s_{uuid.uuid4().hex[:8]}.png"
            await asyncio.wait_for(self.studio_bridge.capture_image(tmp_png), timeout=8.0)
            if tmp_png.is_file():
                await self.emit_visual_progress(phase="step", kind=self.evolution_kind, label=label, image_path=tmp_png)
        except Exception:
            pass
        finally:
            if tmp_png and tmp_png.is_file():
                try:
                    tmp_png.unlink()
                except OSError:
                    pass

    async def finalize_evolution(
        self,
        *,
        final_image_url: str = "",
        final_image_path: str | Path | None = None,
        final_model_path: str = "",
        label: str = "最终结果",
    ) -> dict[str, Any] | None:
        mpath = final_model_path or (self.touched_model_paths[-1] if self.touched_model_paths else "")
        if final_image_url or final_image_path or mpath:
            await self.emit_visual_progress(
                phase="final",
                kind="model" if (self.model_touched and not self.studio_mutated) else self.evolution_kind,
                label=label,
                image_path=final_image_path,
                image_url=final_image_url,
                model_path=mpath,
            )
        img_steps = [s for s in self.evolution_steps if s.get("imageUrl")]
        if len(img_steps) < 2 and not mpath:
            return None
        record = {
            "runId": self.evolution_run_id,
            "projectId": self.project_id,
            "title": self.evolution_title or "实时制作演进",
            "kind": self.evolution_kind,
            "modelPath": mpath,
            "beforeUrl": img_steps[0]["imageUrl"] if img_steps else "",
            "afterUrl": img_steps[-1]["imageUrl"] if img_steps else "",
            "beforeLabel": img_steps[0].get("label") or "初始状态" if img_steps else "初始状态",
            "afterLabel": img_steps[-1].get("label") or "最终结果" if img_steps else "最终结果",
            "steps": list(self.evolution_steps[-24:]),
            "createdAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        try:
            await asyncio.to_thread(save_evolution_record, self.project_id, record)
        except Exception:
            pass
        return record

    @staticmethod
    def _validate_tool_args(name: str, args: Any) -> dict[str, Any] | None:
        if not isinstance(args, dict):
            return {
                "ok": False,
                "error": f"invalid_argument_type: `{name}` expected dict arguments, got {type(args).__name__}",
            }

        def _req_non_empty_str(key: str) -> dict[str, Any] | None:
            if key not in args:
                return {
                    "ok": False,
                    "error": f"invalid_argument_type: `{name}.{key}` must be a non-empty string, got missing",
                }
            val = args[key]
            if not isinstance(val, str) or not val.strip():
                return {
                    "ok": False,
                    "error": f"invalid_argument_type: `{name}.{key}` must be a non-empty string, got {type(val).__name__}",
                }
            return None

        def _req_str(key: str) -> dict[str, Any] | None:
            if key not in args:
                return {
                    "ok": False,
                    "error": f"invalid_argument_type: `{name}.{key}` must be a string, got missing",
                }
            val = args[key]
            if not isinstance(val, str):
                return {
                    "ok": False,
                    "error": f"invalid_argument_type: `{name}.{key}` must be a string, got {type(val).__name__}",
                }
            return None

        def _opt_str(key: str) -> dict[str, Any] | None:
            if key in args and args[key] is not None and not isinstance(args[key], str):
                return {
                    "ok": False,
                    "error": f"invalid_argument_type: `{name}.{key}` must be a string, got {type(args[key]).__name__}",
                }
            return None

        if name == "list_files":
            return _opt_str("path")
        if name == "read_file":
            return _req_non_empty_str("path")
        if name == "read_image":
            return _req_non_empty_str("path") or _opt_str("label")
        if name == "write_file":
            return _req_non_empty_str("path") or _req_str("content")
        if name == "edit_file":
            return _req_non_empty_str("path") or _req_str("target") or _req_str("replacement")
        if name == "studio_sync_script":
            return (
                _req_non_empty_str("local_path")
                or _req_non_empty_str("target_container")
                or _req_non_empty_str("instance_type")
            )
        if name in ("sculta_eval", "forma_eval"):
            return _opt_str("out_mesh") or _opt_str("render_png")
        if name == "blender_run":
            return _opt_str("script_path") or _opt_str("blend_file")
        return None

    async def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if self.read_only and name not in READ_ONLY_TOOL_NAMES:
            return {
                "ok": False,
                "error": f"当前处于只读模式（Ask/Plan/QA），禁止调用写入或副作用工具 `{name}`；请仅使用只读查询/质检工具。",
            }
        if not self.allow_studio and name in STUDIO_TOOL_NAMES:
            return {
                "ok": False,
                "error": f"当前后台隔离/只读角色禁止操作 Roblox Studio（已拦截 `{name}`），请仅在本地工作区完成任务。",
            }
        arg_err = self._validate_tool_args(name, args)
        if arg_err is not None:
            return arg_err
        try:
            res = await self._execute_inner(name, args)
        except Exception as exc:
            if name in STUDIO_TOOL_NAMES and self._record_studio_disconnect(exc):
                return {"ok": False, "error": str(exc), "studioDisconnected": True}
            raise
        if name in STUDIO_TOOL_NAMES and isinstance(res, dict):
            if res.get("ok") is False and self._record_studio_disconnect(res.get("error") or res.get("result")):
                res["studioDisconnected"] = True
            elif res.get("ok") is True:
                self.studio_disconnected = False
                self.studio_disconnect_error = ""
        return res

    async def _execute_inner(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "list_files":
            p = _safe_project_path(self.project_root, args.get("path") or ".")
            if not p.is_dir():
                return {"ok": False, "error": f"Not a directory: {p}"}
            items = []
            for child in sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower()))[:120]:
                if child.name in (".git", "node_modules", "__pycache__"):
                    continue
                try:
                    is_d = child.is_dir()
                    sz = child.stat().st_size if (not is_d and child.is_file()) else 0
                except OSError:
                    continue
                items.append({"name": child.name, "isDir": is_d, "size": sz})
            return {"ok": True, "path": str(p), "items": items}

        if name == "read_file":
            p = _safe_project_path(self.project_root, args["path"])
            raw_bytes = p.read_bytes()
            truncated_bytes = len(raw_bytes) > 512_000
            lines = raw_bytes[:512_000].decode("utf-8", errors="replace").splitlines()
            start = max(1, int(args.get("start_line") or 1))
            end = min(len(lines), int(args.get("end_line") or min(len(lines), start + 240)))
            snippet = "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, end + 1))
            if len(snippet) > 16_000:
                snippet = snippet[:16_000] + "\n... (content truncated at 16KB; narrow start_line/end_line)"
            return {"ok": True, "path": str(p), "totalLines": len(lines), "truncated": truncated_bytes, "content": snippet}

        if name == "read_image":
            p = _safe_image_path(self.project_root, args["path"])
            lbl = (args.get("label") or p.name).strip()
            self._queue_vision_image(p, lbl)
            dims = None
            try:
                from PIL import Image
                with Image.open(p) as im:
                    dims = [im.width, im.height]
            except Exception:
                pass
            return {
                "ok": True,
                "path": str(p),
                "label": lbl,
                "bytes": p.stat().st_size,
                "size": dims,
                "visionAttached": True,
            }

        if name == "write_file":
            p = _safe_project_path(self.project_root, args["path"])
            p.parent.mkdir(parents=True, exist_ok=True)
            content_s = args["content"]
            p.write_text(content_s, encoding="utf-8")
            rel_s = p.relative_to(self.project_root).as_posix()
            self._track_script_file(rel_s, content_s)
            return {"ok": True, "path": str(p), "bytes": p.stat().st_size}

        if name == "edit_file":
            p = _safe_project_path(self.project_root, args["path"])
            text = p.read_text(encoding="utf-8-sig")
            target = args["target"]
            if target not in text:
                return {"ok": False, "error": "Target text not found in file."}
            updated = text.replace(target, args["replacement"], 1)
            tmp_p = p.with_name(f".{p.name}.{uuid.uuid4().hex[:6]}.tmp")
            tmp_p.write_text(updated, encoding="utf-8")
            tmp_p.replace(p)
            rel_s = p.relative_to(self.project_root).as_posix()
            self._track_script_file(rel_s, updated)
            return {"ok": True, "path": str(p)}

        if name == "studio_execute_luau":
            script_src = str(args["script"])
            mutated = _is_mutating_luau(script_src)
            static_warnings = _analyze_luau_mutation_risks(script_src) if mutated else []
            pre_objs: dict[str, Any] | None = None
            supports_diff = bool(mutated and getattr(self.studio_bridge, "supports_spatial_diff", False) is True)
            if mutated:
                await self._ensure_before_studio_frame("修改前初始实机")
            if supports_diff:
                pre_objs = await self._capture_spatial_objects_map()
                if pre_objs is not None and self._turn_spatial_baseline is None:
                    self._turn_spatial_baseline = pre_objs
            console_warnings: list[str] = []
            exec_fn = self.studio_bridge.execute_luau
            supports_cw = False
            try:
                sig_exec = inspect.signature(exec_fn)
                params_exec = sig_exec.parameters
                supports_cw = (
                    "capture_warnings" in params_exec
                    or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params_exec.values())
                )
            except (TypeError, ValueError):
                supports_cw = False
            if supports_cw:
                res = await exec_fn(script_src, capture_warnings=True)
            else:
                res = await exec_fn(script_src)
            consume_fn = getattr(self.studio_bridge, "consume_last_console_warnings", None)
            if callable(consume_fn):
                cw = consume_fn()
                if isinstance(cw, list):
                    console_warnings = [str(x) for x in cw if str(x).strip()]
            luau_err = _detect_luau_error(res)
            if luau_err:
                if mutated:
                    self.studio_touched = True
                    self.studio_mutation_attempted = True
                    self.studio_last_mutation_failed = True
                    self.studio_failed_mutations.append(str(luau_err)[:160])
                err_out: dict[str, Any] = {"ok": False, "error": luau_err, "result": res}
                if mutated:
                    err_out["mutationAttempted"] = True
                    err_out["mutationConfirmed"] = False
                    err_out["mutationVerified"] = False
                if isinstance(res, dict) and res.get("errorCode"):
                    err_out["errorCode"] = res["errorCode"]
                if console_warnings:
                    err_out["consoleWarnings"] = console_warnings
                if static_warnings:
                    err_out["warnings"] = static_warnings
                return err_out
            archived_path = ""
            mutation_verified: bool | None = None
            mutation_confirmed = False
            noop_warning = ""
            console_fail = _detect_console_warning_failure(console_warnings) if console_warnings else False
            if mutated:
                self.studio_touched = True
                self.studio_mutation_attempted = True
                # Any mutation attempt invalidates earlier pre-edit snapshots so post-edit capture is mandatory
                self.visual_verified = False
                archived_path = self._archive_mutating_luau(script_src)
                await self._maybe_capture_live_studio_step(f"场景修改 #{len(self.evolution_steps)}")
                mutation_verified, noop_warning = _detect_silent_noop_mutation(res)
                has_wp_bug = any("world_position_before_parent" in w for w in static_warnings)
                post_objs: dict[str, Any] | None = None
                step_diff: dict[str, Any] | None = None
                turn_diff: dict[str, Any] | None = None
                violations: list[dict[str, Any]] = []
                if supports_diff and pre_objs is not None:
                    post_objs = await self._capture_spatial_objects_map()
                    if post_objs is not None:
                        try:
                            from ..engines.creation_flow import (
                                CreationFlowManager,
                                check_preservation_violations,
                                diff_spatial_snapshots,
                            )
                            step_diff = diff_spatial_snapshots(pre_objs, post_objs)
                            base_objs = self._turn_spatial_baseline if self._turn_spatial_baseline is not None else pre_objs
                            turn_diff = diff_spatial_snapshots(base_objs, post_objs)
                            self.spatial_readback_verified = True
                            if step_diff.get("hasAnyChange"):
                                try:
                                    from ..config import APP_DATA_DIR as _RAW_HIST_DATA_DIR
                                    CreationFlowManager(_RAW_HIST_DATA_DIR).record_raw_spatial_diff(step_diff)
                                except Exception:
                                    pass
                            violations = check_preservation_violations(turn_diff, self.user_text)
                            self.studio_over_mutation_defects = [
                                str(v.get("message") or v.get("constraint") or "preservation_violation")
                                for v in violations
                            ]
                        except Exception:
                            step_diff = None
                            turn_diff = None
                if console_fail:
                    mutation_verified = False
                    noop_warning = "console_warning_failure"
                elif has_wp_bug:
                    mutation_verified = False
                    noop_warning = "spatial_offset_bug_world_position_before_parent"
                elif step_diff is not None and pre_objs and not step_diff.get("hasAnyChange"):
                    mutation_verified = False
                    noop_warning = "zero_live_studio_diff"
                if mutation_verified is False:
                    mutation_confirmed = False
                    self.studio_last_mutation_failed = True
                    self.studio_failed_mutations.append(noop_warning or "no_confirmed_mutations")
                else:
                    mutation_confirmed = True
                    self.studio_mutated = True
                    self.studio_mutation_confirmed = True
                    self.studio_last_mutation_failed = False
            out: dict[str, Any] = {"ok": True, "mutated": (mutation_confirmed if mutated else False), "result": res}
            if archived_path:
                out["archivedScript"] = archived_path
            if console_warnings:
                out["consoleWarnings"] = console_warnings
            warnings = list(static_warnings)
            if mutated:
                out["mutationAttempted"] = True
                out["mutationConfirmed"] = mutation_confirmed
                if step_diff is not None:
                    out["actualStudioDiff"] = step_diff.get("summary") or ""
                    out["changedPartCount"] = int(step_diff.get("changedPartCount") or 0)
                    out["spatialReadbackVerified"] = True
                if violations:
                    out["preservationViolations"] = violations
                    for v in violations[:5]:
                        warnings.append(
                            f"preservation_violation: {v.get('message') or ''} — restore `{v.get('part')}` to `{v.get('before')}` immediately."
                        )
                if mutation_verified is False:
                    out["mutationVerified"] = False
                    out["warning"] = noop_warning or "no_confirmed_mutations"
                    if console_fail:
                        warnings.append(
                            "console_warning_failure: captured Studio console warn() indicates a target was not found or failed; "
                            "do NOT claim the change succeeded or guess revert colors — fix the lookup and read back live Studio values."
                        )
                    elif has_wp_bug:
                        warnings.append(
                            "spatial_offset_bug_world_position_before_parent: Attachment.WorldPosition was set before .Parent; "
                            "re-parent first and set local .Position or use vfx_workbench_action('attach_to_socket') so the light sits at the doorway."
                        )
                    elif noop_warning == "zero_live_studio_diff":
                        warnings.append(
                            "zero_live_studio_diff: live Studio spatial diff confirmed 0 parts/lights/transforms changed; "
                            "verify exact object lookup or call creation_flow_action('instance_edit_history') / 'undo_instance_edit' — do NOT claim success."
                        )
                    else:
                        warnings.append(
                            "no_confirmed_mutations: script returned zero/nil/not-found mutation evidence; "
                            "do NOT claim the change succeeded without reading back live Studio values."
                        )
                elif mutation_verified is True:
                    out["mutationVerified"] = True
                # Guard raw Luau color reverts that lack exact recorded before/original history
                is_revert_luau = bool(
                    re.search(r"(?:revert|restore|还原|恢复|改回|原来|原本)", script_src, flags=re.IGNORECASE)
                    and re.search(r"\.\s*Color\s*=\s*Color3\.", script_src)
                )
                has_before_evidence = isinstance(res, dict) and any(
                    k in res and res.get(k) for k in ("before", "original", "originalColor", "previous", "previousColor")
                )
                if is_revert_luau and not has_before_evidence:
                    out["exactRevertHistoryMissing"] = True
                    warnings.append(
                        "exact_revert_history_missing: raw Luau revert has no recorded before/original value; "
                        "query creation_flow_action('instance_edit_history') or use creation_flow_action('undo_instance_edit'), "
                        "and do NOT claim exact restoration from an approximated RGB value."
                    )
            elif console_fail:
                out["consoleWarningFailure"] = True
                warnings.append(
                    "console_warning_failure: captured Studio console warn() reported a missing target or error."
                )
            if warnings:
                out["warnings"] = warnings
            return out

        if name == "studio_capture_snapshot":
            if bool(args.get("multi_angle", False)):
                try:
                    ma = await capture_studio_multi_angle_snapshots(
                        self.studio_bridge,
                        self.project_id,
                        title=str(args.get("title") or "多角度实机总览"),
                        target_path=str(args.get("target_path") or ""),
                        reference_camera=self.reference_camera,
                        reference_image=self.reference_image,
                        angles=args.get("angles") if isinstance(args.get("angles"), list) else None,
                        scope=str(args.get("scope") or "sector"),
                    )
                except Exception as exc:
                    return self._handle_capture_failure(exc)
                self.latest_snapshot_payload = ma["sheet_payload"]
                self.latest_visual_kind = "snapshot"
                self.visual_verified = True
                self._queue_vision_image(ma["sheet_payload"]["image_path"], ma["sheet_payload"]["title"])
                if ma.get("compare_path"):
                    self._queue_vision_image(ma["compare_path"], "效果图 vs 实机对照板")
                await self.emit_visual_progress(
                    phase="step",
                    kind="map",
                    label=str(args.get("title") or "四视角实机进展"),
                    image_path=ma.get("hero_path") or ma["sheet_payload"]["image_path"],
                )
                return {
                    "ok": True,
                    "multiAngle": True,
                    "snapshot_id": ma["sheet_payload"]["snapshot_id"],
                    "image_path": ma["sheet_payload"]["image_path"],
                    "compare_path": ma.get("compare_path") or "",
                    "angleCount": len(ma.get("view_payloads") or []),
                    "angles": [v["angleKey"] for v in (ma.get("view_payloads") or [])],
                    "sectorInfo": ma.get("sector_info") or {},
                    "visionAttached": True,
                }
            preset = str(args.get("preset") or ("reference_match" if self.reference_camera else "current"))
            restore_cam = self.reference_camera if (preset == "reference_match" and self.reference_camera) else None
            try:
                snap = await capture_studio_spatial_snapshot(
                    self.studio_bridge,
                    self.project_id,
                    title=str(args.get("title") or "Roblox Studio 实机快照"),
                    restore_camera=restore_cam,
                    camera_preset="current" if (restore_cam or preset == "reference_match") else preset,
                    target_path=str(args.get("target_path") or ""),
                )
            except Exception as exc:
                return self._handle_capture_failure(exc)
            self.latest_snapshot_payload = snap
            self.latest_visual_kind = "snapshot"
            self.visual_verified = True
            self._queue_vision_image(snap["image_path"], snap.get("title") or "实机快照")
            await self.emit_visual_progress(
                phase="step",
                kind="map",
                label=str(snap.get("title") or "实机快照"),
                image_path=snap["image_path"],
            )
            return {
                "ok": True,
                "snapshot_id": snap["snapshot_id"],
                "image_path": snap["image_path"],
                "usedPreset": preset,
                "object_count": len(snap["meta"].get("objects") or []),
                "visionAttached": True,
            }

        if name == "studio_audit_scene":
            res = await self.studio_bridge.execute_luau(AUDIT_SCENE_LUAU, timeout=25)
            return {"ok": True, "audit": res}

        if name == "studio_isolate_render_model":
            iso = await isolate_render_studio_model(
                self.studio_bridge,
                self.project_id,
                self.project_root,
                target_path=str(args.get("target_path") or ""),
                query=str(args.get("query") or ""),
            )
            self.latest_isolation_result = iso
            self.latest_snapshot_payload = iso["sheet_payload"]
            self.latest_visual_kind = "isolation"
            self.visual_verified = True
            self._queue_vision_image(iso["sheet_payload"]["image_path"], f"四视图隔离棚拍 · {iso['isolation']['targetName']}")
            return {
                "ok": True,
                "snapshot_id": iso["sheet_payload"]["snapshot_id"],
                "image_path": iso["sheet_payload"]["image_path"],
                "targetFullName": iso["isolation"]["targetFullName"],
                "sizeStuds": iso["isolation"]["sizeStuds"],
                "partCount": iso["isolation"]["partCount"],
                "viewCount": len(iso["view_payloads"]),
            }

        if name == "studio_capture_motion_preview":
            mot = await capture_studio_motion_preview(
                self.studio_bridge,
                self.project_id,
                self.project_root,
                target_path=str(args.get("target_path") or ""),
                query=str(args.get("query") or ""),
                step_luau=str(args.get("step_luau") or ""),
                frame_count=int(args.get("frame_count") or 8),
                interval_sec=float(args.get("interval_sec") or 0.18),
                in_playtest=bool(args.get("in_playtest", False)),
                dual_angle=bool(args.get("dual_angle", False)),
                title=str(args.get("title") or ""),
            )
            self.latest_motion_result = mot
            self.latest_snapshot_payload = mot["anim_payload"]
            self.latest_visual_kind = "motion"
            self.motion_verified = True
            self.visual_verified = True
            self._queue_vision_image(mot["sheet_payload"]["image_path"], "动作关键帧分解图")
            await self.emit_visual_progress(
                phase="step",
                kind="effect",
                label=str(args.get("title") or "动效与动作演进"),
                image_path=mot["anim_payload"]["image_path"],
            )
            return {
                "ok": True,
                "anim_snapshot_id": mot["anim_payload"]["snapshot_id"],
                "anim_image_path": mot["anim_payload"]["image_path"],
                "sheet_snapshot_id": mot["sheet_payload"]["snapshot_id"],
                "sheet_image_path": mot["sheet_payload"]["image_path"],
                "motion": mot["motion"],
            }

        if name == "studio_verify_gameplay":
            pre_mode = "unknown"
            pre_is_playing = False
            cleaned_artifacts: list[str] = []
            restored_mode = "unknown"
            recovery_status = "already_clean"
            recovery_error = ""
            gp: dict[str, Any] | None = None
            try:
                if self.studio_bridge is not None and hasattr(self.studio_bridge, "get_studio_state"):
                    try:
                        pre_st = await self.studio_bridge.get_studio_state()
                        if isinstance(pre_st, dict):
                            pre_mode = str(pre_st.get("mode") or pre_st.get("state") or "edit").lower()
                            pre_is_playing = any(k in pre_mode for k in ("play", "run", "client", "server"))
                    except Exception:
                        pre_mode = "unknown"
                gp = await verify_studio_gameplay(
                    self.studio_bridge,
                    self.project_id,
                    self.project_root,
                    test_goal=str(args.get("test_goal") or "实机运行玩法与交互自检"),
                    navigate_to=str(args.get("navigate_to") or ""),
                    key_actions=args.get("key_actions") if isinstance(args.get("key_actions"), list) else None,
                    client_test_luau=str(args.get("client_test_luau") or ""),
                    server_test_luau=str(args.get("server_test_luau") or ""),
                    capture_motion=bool(args.get("capture_motion", True)),
                    stop_after=bool(args.get("stop_after", True)),
                )
            except BaseException as exc:
                recovery_error = str(exc)
                if isinstance(exc, asyncio.CancelledError):
                    raise
            finally:
                want_stop = bool(args.get("stop_after", True))
                if want_stop and not pre_is_playing and self.studio_bridge is not None:
                    # Guarantee Studio returns cleanly to Edit mode and removes any temporary probe markers
                    try:
                        if hasattr(self.studio_bridge, "get_studio_state"):
                            post_st = await self.studio_bridge.get_studio_state()
                            post_mode = str((post_st or {}).get("mode") or (post_st or {}).get("state") or "").lower() if isinstance(post_st, dict) else ""
                            if any(k in post_mode for k in ("play", "run", "client", "server")):
                                await asyncio.wait_for(
                                    asyncio.shield(self.studio_bridge.start_stop_play(False)),
                                    timeout=8.0,
                                )
                                recovery_status = "recovered"
                                post_st2 = await self.studio_bridge.get_studio_state()
                                restored_mode = str((post_st2 or {}).get("mode") or (post_st2 or {}).get("state") or "edit").lower() if isinstance(post_st2, dict) else "edit"
                            else:
                                restored_mode = post_mode or "edit"
                                if recovery_error:
                                    recovery_status = "recovered"
                    except Exception as rec_exc:
                        recovery_status = "partial_recovery"
                        recovery_error = recovery_error or str(rec_exc)
                    # Clean up any temporary __GC_PLAYTEST_PROBE__ marker in Edit mode
                    if hasattr(self.studio_bridge, "execute_luau"):
                        try:
                            cl_lua = (
                                "local removed = {}\n"
                                "for _, ch in ipairs(workspace:GetChildren()) do\n"
                                "  if string.sub(ch.Name, 1, 18) == '__GC_PLAYTEST_TMP_' then\n"
                                "    table.insert(removed, ch.Name)\n"
                                "    pcall(function() ch:Destroy() end)\n"
                                "  end\n"
                                "end\n"
                                "return table.concat(removed, ',')"
                            )
                            cl_res = await asyncio.wait_for(
                                asyncio.shield(self.studio_bridge.execute_luau(cl_lua)),
                                timeout=6.0,
                            )
                            raw_txt = str(cl_res if not isinstance(cl_res, dict) else (cl_res.get("output") or cl_res.get("result") or "")).strip()
                            if raw_txt:
                                cleaned_artifacts = [x.strip() for x in raw_txt.split(",") if x.strip()]
                                if recovery_status == "already_clean":
                                    recovery_status = "recovered"
                        except Exception:
                            pass

            recovery = {
                "status": recovery_status,
                "preMode": pre_mode,
                "restoredMode": restored_mode,
                "cleanedArtifacts": cleaned_artifacts,
                "verified": recovery_status in ("already_clean", "recovered"),
                **({"error": recovery_error} if recovery_error else {}),
            }
            if gp is None:
                return {
                    "ok": False,
                    "passed": False,
                    "error": recovery_error or "playtest_verify_failed",
                    "recovery": recovery,
                }
            self.latest_gameplay_result = gp
            self.latest_snapshot_payload = gp["anim_payload"]
            self.latest_visual_kind = "gameplay"
            self.gameplay_verified = True
            self.gameplay_passed = bool(gp["passed"])
            self.gameplay_errors = list(gp.get("errors") or [])
            self.visual_verified = True
            self._queue_vision_image(gp["sheet_payload"]["image_path"], "Playtest 实机分帧图")
            await self.emit_visual_progress(
                phase="step",
                kind="effect",
                label="Playtest 实机效果演进",
                image_path=gp["anim_payload"]["image_path"],
            )
            return {
                "ok": True,
                "passed": gp["passed"],
                "errors": gp["errors"],
                "warnings": gp["warnings"],
                "consoleTail": gp["consoleTail"],
                "probeResults": gp["probeResults"],
                "anim_image_path": gp["anim_payload"]["image_path"],
                "sheet_image_path": gp["sheet_payload"]["image_path"],
                "recovery": recovery,
            }

        if name == "studio_sync_script":
            p = _safe_project_path(self.project_root, str(args["local_path"]))
            rel_s = p.relative_to(self.project_root).as_posix()
            src = p.read_text(encoding="utf-8-sig")
            self._track_script_file(rel_s, src)
            luau = build_luau_sync_script(
                [
                    {
                        "local_path": str(args["local_path"]),
                        "target_container": str(args["target_container"]),
                        "instance_type": str(args["instance_type"]),
                        "source": src,
                    }
                ]
            )
            res = await self.studio_bridge.execute_luau(luau)
            luau_err = _detect_luau_error(res)
            if luau_err:
                return {"ok": False, "error": luau_err, "result": res}
            self.studio_touched = True
            self.studio_mutated = True
            self.visual_verified = False
            out_sync: dict[str, Any] = {"ok": True, "result": res}
            if str(args.get("instance_type") or "") == "ModuleScript":
                out_sync["editModeCacheHint"] = (
                    "提示：Roblox Studio Edit 模式会缓存已 require() 的 ModuleScript。"
                    "若要在 Edit 模式立即执行脚本验证刚同步的模块，请先用 `local tmp = mod:Clone(); local m = require(tmp); tmp:Destroy()` 绕过旧缓存。"
                )
            return out_sync

        if name == "studio_save_place":
            if hasattr(self.studio_bridge, "save_place"):
                sres = await self.studio_bridge.save_place(notes=str(args.get("notes") or ""), timeout=90.0)
                return sres
            sid, _ = await self.studio_bridge.resolve_studio_id()
            res = await self.studio_bridge.call_raw("save_place", {"studio_id": sid}, timeout=90.0)
            return {"ok": True, "saved": True, "raw": str(res)[:300]}

        if name in ("sculta_eval", "forma_eval"):
            out_mesh_arg = str(args.get("out_mesh") or "").strip() or None
            render_png_arg = str(args.get("render_png") or "").strip() or None
            if out_mesh_arg:
                _safe_project_path(self.project_root, out_mesh_arg)
            if render_png_arg:
                _safe_project_path(self.project_root, render_png_arg)
            res = await asyncio.to_thread(
                run_sculta_eval,
                self.project_root,
                code=args.get("code"),
                out_mesh=out_mesh_arg,
                render_png=render_png_arg,
            )
            if res.get("ok"):
                self.model_touched = True
                self._track_model_path(out_mesh_arg)
            if res.get("render_png"):
                self.latest_render_path = Path(res["render_png"])
                self.latest_visual_kind = "render"
                self.visual_verified = True
                self._queue_vision_image(res["render_png"], "Sculta 3D 渲染预览")
            if res.get("ok"):
                await self.emit_visual_progress(
                    phase="before" if not self.evolution_steps else "step",
                    kind="model",
                    label=f"3D 建模演进 #{len(self.evolution_steps) + 1}",
                    image_path=res.get("render_png"),
                    model_path=self.touched_model_paths[-1] if self.touched_model_paths else "",
                )
            return res

        if name == "blender_run":
            script_path_arg = str(args.get("script_path") or "").strip() or None
            blend_file_arg = str(args.get("blend_file") or "").strip() or None
            if script_path_arg:
                _safe_project_path(self.project_root, script_path_arg)
            if blend_file_arg:
                _safe_project_path(self.project_root, blend_file_arg)
            before_ts = time.time() - 1.0
            res = await asyncio.to_thread(
                run_blender_script,
                self.project_root,
                script_path=script_path_arg,
                code=args.get("code"),
                blend_file=blend_file_arg,
                factory_startup=bool(args.get("factory_startup", True)),
            )
            if res.get("ok"):
                self.model_touched = True
                newest_model = ""
                newest_model_mt = -1.0
                newest_render: Path | None = None
                newest_render_mt = -1.0
                # Detect newly exported/updated 3D assets (deduplicated roots, pick highest mtime!)
                try:
                    for sub_dir in ("assets", "docs/proof"):
                        d_p = self.project_root / sub_dir
                        if not d_p.is_dir():
                            continue
                        for f in d_p.rglob("*"):
                            if not f.is_file():
                                continue
                            try:
                                mt = f.stat().st_mtime
                            except OSError:
                                continue
                            if mt < before_ts:
                                continue
                            suf = f.suffix.lower()
                            if suf in (".glb", ".fbx", ".obj"):
                                self._track_model_path(str(f))
                                if suf == ".glb" and mt >= newest_model_mt:
                                    newest_model_mt = mt
                                    newest_model = f.relative_to(self.project_root).as_posix()
                            elif suf in (".png", ".webp"):
                                low_f = f.as_posix().lower()
                                if ("render" in low_f or "preview" in low_f or "sheet" in low_f) and mt >= newest_render_mt:
                                    newest_render_mt = mt
                                    newest_render = f
                    if newest_render is not None:
                        self.latest_render_path = newest_render
                        self.latest_visual_kind = "render"
                        self.visual_verified = True
                except OSError:
                    pass
                await self.emit_visual_progress(
                    phase="before" if not self.evolution_steps else "step",
                    kind="model",
                    label=f"Blender 建模演进 #{len(self.evolution_steps) + 1}",
                    image_path=newest_render,
                    model_path=newest_model or (self.touched_model_paths[-1] if self.touched_model_paths else ""),
                )
            return res

        if name == "model_part_sculpt":
            op = str(args.get("op") or "").strip().lower()
            asset_name = str(args.get("asset_name") or "").strip()
            if op == "get_status":
                return load_part_manifest(self.project_root, asset_name)
            if not asset_name:
                return {"ok": False, "error": f"model_part_sculpt op={op!r} requires `asset_name`."}
            if op == "init_plan":
                ref_raw = str(args.get("reference_image") or "")
                if not ref_raw and self.reference_image and self.reference_image.is_file():
                    ref_raw = str(self.reference_image)
                th = args.get("target_height")
                return init_part_sculpt_plan(
                    self.project_root,
                    asset_name,
                    asset_kind=str(args.get("asset_kind") or "character"),
                    reference_image=ref_raw,
                    target_height=float(th) if th is not None else None,
                    palette_notes=str(args.get("palette_notes") or ""),
                    custom_parts=args.get("custom_parts") if isinstance(args.get("custom_parts"), list) else None,
                )
            part_id = str(args.get("part_id") or "").strip()
            if not part_id:
                return {"ok": False, "error": f"model_part_sculpt op={op!r} requires `part_id`."}
            if op in ("record_part", "lock_part"):
                res_p = record_or_lock_part(
                    self.project_root,
                    asset_name,
                    part_id,
                    blend_path=str(args.get("blend_path") or ""),
                    glb_path=str(args.get("glb_path") or ""),
                    render_path=str(args.get("render_path") or ""),
                    seam_anchors=args.get("seam_anchors") if isinstance(args.get("seam_anchors"), dict) else None,
                    dimensions=args.get("dimensions") if isinstance(args.get("dimensions"), list) else None,
                    tris=int(args["tris"]) if args.get("tris") is not None else None,
                    qa_passed=bool(args["qa_passed"]) if args.get("qa_passed") is not None else None,
                    notes=str(args.get("notes") or ""),
                    lock=(op == "lock_part"),
                )
                if res_p.get("ok"):
                    self.model_touched = True
                    if args.get("glb_path"):
                        self._track_model_path(str(args.get("glb_path")))
                return res_p
            if op == "split_part":
                return split_part_in_plan(
                    self.project_root,
                    asset_name,
                    part_id,
                    args.get("sub_parts") if isinstance(args.get("sub_parts"), list) else [],
                )
            if op == "compare_sheet":
                ref_raw = str(args.get("reference_image") or "").strip()
                manifest_res = load_part_manifest(self.project_root, asset_name)
                part_title = part_id
                ver_label = "v1"
                if manifest_res.get("ok"):
                    mf = manifest_res["manifest"]
                    if not ref_raw:
                        ref_raw = str(mf.get("referenceImage") or "")
                    found_p = next((p for p in (mf.get("parts") or []) if isinstance(p, dict) and p.get("id") == part_id), None)
                    if found_p:
                        part_title = str(found_p.get("title") or part_id)
                        ver_label = f"v{max(1, int(found_p.get('version') or 1))}"
                if not ref_raw and self.reference_image and self.reference_image.is_file():
                    ref_raw = str(self.reference_image)
                if not ref_raw:
                    return {"ok": False, "error": "compare_sheet requires `reference_image` (or a locked project reference image)."}
                ref_p = _safe_image_path(self.project_root, ref_raw)
                part_render_raw = str(args.get("render_path") or "").strip()
                if not part_render_raw:
                    return {"ok": False, "error": "compare_sheet requires `render_path` (the sculpted part's rendered PNG)."}
                part_render_p = _safe_image_path(self.project_root, part_render_raw)
                out_raw = str(args.get("out_path") or "").strip()
                if out_raw:
                    out_p = _safe_project_path(self.project_root, out_raw)
                else:
                    slug = sanitize_asset_slug(asset_name)
                    out_p = _safe_project_path(
                        self.project_root,
                        f"assets/src/{slug}/renders/{part_id}_{ver_label}_compare.png",
                    )
                crop_box = args.get("ref_crop_box") if isinstance(args.get("ref_crop_box"), list) else None
                saved_p = await asyncio.to_thread(
                    render_part_comparison_sheet,
                    ref_p,
                    part_render_p,
                    out_p,
                    part_title=part_title,
                    version=ver_label,
                    ref_crop_box=crop_box,
                )
                rel_saved = saved_p.relative_to(self.project_root).as_posix()
                if manifest_res.get("ok"):
                    record_or_lock_part(
                        self.project_root,
                        asset_name,
                        part_id,
                        render_path=part_render_p.relative_to(self.project_root).as_posix() if self.project_root in part_render_p.parents else str(part_render_p),
                        comparison_path=rel_saved,
                        lock=False,
                    )
                self.model_touched = True
                self.latest_render_path = saved_p
                self.latest_visual_kind = "render"
                self.visual_verified = True
                self._queue_vision_image(saved_p, f"分件并排对比 · {part_title} ({ver_label})")
                return {
                    "ok": True,
                    "comparisonPath": rel_saved,
                    "absolutePath": str(saved_p),
                    "partTitle": part_title,
                    "version": ver_label,
                    "visionAttached": True,
                }
            return {"ok": False, "error": f"Unknown model_part_sculpt op: {op}"}

        if name == "inspect_glb":
            p = _safe_project_path(self.project_root, str(args["path"]))
            return {"ok": True, **inspect_glb_hierarchy(p)}

        if name == "save_experience_memory":
            return append_user_memory(
                str(args.get("note") or ""),
                category=str(args.get("category") or "通用经验"),
            )

        if name == "spawn_worker":
            if self.worker_manager is None:
                return {"ok": False, "error": "WorkerManager is not initialized."}
            wk = self.worker_manager.spawn(
                project_id=self.project_id,
                role=str(args.get("role") or "modeling"),
                prompt=str(args.get("prompt") or ""),
                title=str(args.get("title") or ""),
            )
            return {"ok": True, "worker": wk}

        if name == "list_workers":
            if self.worker_manager is None:
                return {"ok": True, "workers": []}
            return {"ok": True, "workers": self.worker_manager.list_workers(self.project_id)}

        if name == "desktop_ui_control":
            if self.desktop_uia is None:
                return {"ok": False, "error": "Desktop UIAutomation controller is unavailable."}
            op = str(args.get("op") or "")
            app_name = str(args.get("app") or "")
            if op == "list_apps":
                return await self.desktop_uia.list_apps()
            if op == "get_tree":
                return await self.desktop_uia.get_tree(app_name, max_nodes=int(args.get("max_nodes") or 80))
            if op == "click":
                return await self.desktop_uia.click(app_name, int(args.get("index") or 0))
            if op == "type":
                return await self.desktop_uia.type_text(app_name, int(args.get("index") or 0), str(args.get("text") or ""))
            if op == "screenshot":
                return await self.desktop_uia.screenshot(app_name, project_id=self.project_id)
            return {"ok": False, "error": f"Unknown desktop_ui_control op: {op}"}

        if name == "build_plan_list":
            data = load_builds(self.project_root)
            return {"ok": True, "builds": data}

        if name == "build_plan_upsert":
            return upsert_feature_plan(
                self.project_root,
                goal=str(args.get("goal") or ""),
                summary=str(args.get("summary") or ""),
                steps=args.get("steps") if isinstance(args.get("steps"), list) else None,
                mode=str(args.get("mode") or "append"),
                legacy_keyword_decomposition=False,
            )

        if name == "build_step_update":
            return update_build_step(
                self.project_root,
                step_id=str(args.get("step_id") or ""),
                status=str(args.get("status") or "in_progress"),
                title=args.get("title"),
                note=args.get("note"),
                proof_path=args.get("proof_path"),
                summary=args.get("summary"),
            )

        if name == "studio_scene_graph":
            contour_out: Path | None = None
            if bool(args.get("render_contour", True)):
                contour_dir = SNAPSHOTS_DIR / self.project_id
                contour_dir.mkdir(parents=True, exist_ok=True)
                contour_out = contour_dir / f"snapelev_{uuid.uuid4().hex[:8]}.png"
            res_sg = await export_scene_spatial_graph(
                self.studio_bridge,
                focus_center=args.get("focus_center") if isinstance(args.get("focus_center"), list) else None,
                focus_radius=float(args.get("focus_radius") or 280.0),
                max_objects=int(args.get("max_objects") or 80),
                grid_n=int(args.get("grid_n") or 10),
                out_contour_path=contour_out,
            )
            if res_sg.get("elevationContourPath"):
                self._queue_vision_image(res_sg["elevationContourPath"], "地形高程等高线与纵横剖面图")
                res_sg["visionAttached"] = True
            return res_sg

        if name == "studio_apply_scene_patch":
            res = await apply_declarative_scene_patch(self.studio_bridge, args)
            did_apply = bool(res.get("ok")) and (
                int(res.get("appliedOps") or 0) > 0
                or int(res.get("placedCount") or 0) > 0
                or int(res.get("groundedCount") or 0) > 0
                or bool(res.get("lightingApplied"))
                or bool(res.get("terrainApplied"))
            )
            if did_apply:
                self.studio_touched = True
                self.studio_mutated = True
                self.visual_verified = False
            return res

        if name == "studio_evidence_packet":
            actual_img: Path | None = None
            if self.latest_snapshot_payload and self.latest_snapshot_payload.get("image_path"):
                cand = Path(self.latest_snapshot_payload["image_path"])
                if cand.is_file():
                    actual_img = cand
            elif self.latest_render_path and self.latest_render_path.is_file():
                actual_img = self.latest_render_path
            return await build_ai_evidence_packet(
                self.studio_bridge,
                actual_image=actual_img,
                reference_image=self.reference_image,
                changed_files=self.code_touched_files,
                console_errors=self.gameplay_errors,
                run_studio_assertions=bool(args.get("run_studio_assertions", True)),
            )

        if name == "qa_check_scripts":
            adapter = get_platform_adapter(self.project_kind)
            cf = args.get("changed_files")
            return await adapter.check_scripts(
                self.project_root,
                all_files=bool(args.get("all_files", False)),
                changed_files=cf if isinstance(cf, list) else (self.code_touched_files or None),
            )

        if name == "qa_check_model":
            adapter = get_platform_adapter(self.project_kind)
            gz = args.get("ground_z")
            is_deep = bool(args.get("deep_audit", False))
            res_m = await adapter.check_model(
                self.project_root,
                rel_path=str(args.get("path") or ""),
                max_triangles=int(args["max_triangles"]) if args.get("max_triangles") else None,
                max_texture_side=int(args["max_texture_side"]) if args.get("max_texture_side") else None,
                deep_audit=is_deep,
                accessory=bool(args.get("accessory", False)),
                ground_z=float(gz) if gz is not None else None,
            )
            effective_deep = bool(
                is_deep
                or res_m.get("deepAudit")
                or res_m.get("blenderAudit")
                or bool(args.get("accessory", False))
                or gz is not None
            )
            if effective_deep and res_m.get("passed"):
                self.deep_model_audited = True
            return res_m

        if name == "qa_check_security":
            adapter = get_platform_adapter(self.project_kind)
            res_sec = await adapter.check_security(
                self.studio_bridge,
                self.project_root,
                max_remotes=int(args.get("max_remotes") or 24),
                stop_after=bool(args.get("stop_after", True)),
            )
            if res_sec.get("ok"):
                self.security_verified = bool(res_sec.get("passed", False))
            return res_sec

        if name == "generate_concept_art":
            ref_raw = str(args.get("reference_image") or "").strip()
            ref_p: Path | None = None
            if ref_raw:
                ref_p = _safe_image_path(self.project_root, ref_raw)
            elif str(args.get("mode") or "") == "expand_angles" and self.reference_image and self.reference_image.is_file():
                ref_p = self.reference_image
            res_gen = await generate_multiview_concept_art(
                project_id=self.project_id,
                project_root=self.project_root,
                subject=str(args.get("subject") or "游戏资产"),
                style_prompt=str(args.get("style_prompt") or ""),
                domain=str(args.get("domain") or "scene_prop_foliage"),
                sub_track=str(args.get("sub_track") or ""),
                mode=str(args.get("mode") or "multiview"),
                reference_image=ref_p,
                angles=args.get("angles") if isinstance(args.get("angles"), list) else None,
                engine_cfg=self.engine_cfg,
                active_provider=self.active_provider,
                active_model=self.active_model,
            )
            if res_gen.get("ok"):
                if res_gen.get("primaryPath"):
                    p_ref = Path(res_gen["primaryPath"])
                    if p_ref.is_file():
                        self.reference_image = p_ref
                for vp in res_gen.get("viewPayloads") or []:
                    self.concept_art_payloads.append(vp)
                sheet_pl = res_gen.get("sheetPayload")
                if isinstance(sheet_pl, dict):
                    self.concept_art_payloads.append(sheet_pl)
                    self.latest_snapshot_payload = sheet_pl
                    self._queue_vision_image(sheet_pl["image_path"], sheet_pl["title"])
                elif res_gen.get("viewPayloads"):
                    v0 = res_gen["viewPayloads"][0]
                    self.latest_snapshot_payload = v0
                    self._queue_vision_image(v0["image_path"], v0["title"])
                self.latest_visual_kind = "render"
                self.visual_verified = True
                return {
                    "ok": True,
                    "groupId": res_gen["groupId"],
                    "templateKey": res_gen["templateKey"],
                    "model": res_gen["model"],
                    "primaryRel": res_gen["primaryRel"],
                    "sheetRel": res_gen.get("sheetRel") or "",
                    "viewCount": len(res_gen.get("viewPayloads") or []),
                    "angles": [{"angle": v["angle"], "label": v["angle_label"], "path": v["project_rel"]} for v in (res_gen.get("viewPayloads") or [])],
                    "partialErrors": res_gen.get("partialErrors") or [],
                    "visionAttached": True,
                }
            return res_gen

        if name == "find_reference_art":
            found = discover_reference_images(
                db=self.db,
                project_id=self.project_id,
                project_root=self.project_root,
                user_text=str(args.get("query") or ""),
                domain=str(args.get("domain") or "scene_prop_foliage"),
                map_director_ref=self.reference_image,
            )
            out_find: dict[str, Any] = {
                "ok": True,
                "found": found["primaryPath"] is not None,
                "sourceTier": found["sourceTier"],
                "reason": found["reason"],
                "primaryRel": found["primaryRel"],
                "primaryPath": str(found["primaryPath"]) if found["primaryPath"] else "",
                "multiViewAngles": [
                    {"angle": v["angle"], "label": v["label"], "rel": v["rel"], "path": str(v["path"])}
                    for v in (found.get("multiViewPaths") or [])
                ],
                "ambiguousCandidates": found.get("ambiguousCandidates") or [],
            }
            if found["primaryPath"] is not None:
                self.reference_image = found["primaryPath"]
                self.reference_multiview = found.get("multiViewPaths") or []
                self._queue_vision_image(found["primaryPath"], f"自动命中效果图 · {found['primaryRel']}")
                out_find["visionAttached"] = True
                if bool(args.get("analyze_depth", False)):
                    d_out = SNAPSHOTS_DIR / self.project_id / f"snapdepth_{uuid.uuid4().hex[:8]}.png"
                    d_res = await asyncio.to_thread(analyze_reference_elevation_and_depth, found["primaryPath"], d_out)
                    out_find["depthAnalysis"] = d_res
                    if d_res.get("depthMapPath"):
                        self._queue_vision_image(d_res["depthMapPath"], "效果图深度与高低差分析图")
            return out_find

        if name == "qa_check_ui":
            adapter = get_platform_adapter(self.project_kind)
            res = await adapter.check_ui(
                self.studio_bridge,
                self.project_root,
                project_id=self.project_id,
            )
            if isinstance(res.get("snapshotPayload"), dict):
                self.latest_snapshot_payload = res["snapshotPayload"]
                self.latest_visual_kind = "snapshot"
                self._queue_vision_image(res["snapshotPayload"].get("image_path"), "多屏 UI 适配四端体检图")
            return {k: v for k, v in res.items() if k != "snapshotPayload"}

        if name == "roblox_open_cloud_upload_asset":
            p = _safe_project_path(self.project_root, str(args["path"]))
            pos = args.get("position")
            pos_list = [float(x) for x in pos] if isinstance(pos, list) and len(pos) == 3 else None
            res = await upload_and_insert_asset(
                self.studio_bridge,
                p,
                display_name=str(args.get("display_name") or ""),
                description=str(args.get("description") or ""),
                asset_type=str(args.get("asset_type") or ""),
                insert_into_scene=bool(args.get("insert_into_scene", True)),
                parent_path=str(args.get("parent_path") or ""),
                position=pos_list,
                poll_timeout_sec=float(args.get("poll_timeout_sec") or 45.0),
            )
            if res.get("inserted"):
                self.studio_touched = True
                self.studio_mutated = True
                self.visual_verified = False
            return res

        if name == "roblox_open_cloud_invoke":
            raw_files = args.get("files") if isinstance(args.get("files"), list) else None
            safe_files: list[dict[str, str]] | None = None
            if raw_files:
                safe_files = []
                for item in raw_files:
                    if isinstance(item, dict) and item.get("path") and item.get("name"):
                        fp = _safe_project_path(self.project_root, str(item["path"]))
                        entry: dict[str, str] = {"name": str(item["name"]), "path": str(fp)}
                        if item.get("contentType"):
                            entry["contentType"] = str(item["contentType"])
                        safe_files.append(entry)
            return await invoke_open_cloud(
                self.studio_bridge,
                endpoint=str(args.get("endpoint") or ""),
                method=str(args.get("method") or "GET"),
                body=args.get("body"),
                body_encoding=str(args.get("body_encoding") or "") or None,
                files=safe_files,
                scopes=args.get("scopes") if isinstance(args.get("scopes"), list) else None,
                confirm_high_risk=bool(args.get("confirm_high_risk", False)),
            )

        if name == "roblox_search_asset":
            return await search_roblox_assets(
                self.studio_bridge,
                query=str(args.get("query") or ""),
                asset_type=str(args.get("asset_type") or ""),
                scope=str(args.get("scope") or "auto"),
                max_results=int(args.get("max_results") or 8),
            )

        if name == "roblox_insert_asset":
            pos = args.get("position")
            pos_list = [float(x) for x in pos] if isinstance(pos, list) and len(pos) == 3 else None
            res = await insert_roblox_asset(
                self.studio_bridge,
                asset_id=str(args.get("asset_id") or ""),
                asset_name=str(args.get("asset_name") or ""),
                asset_type=str(args.get("asset_type") or ""),
                parent_path=str(args.get("parent_path") or ""),
                position=pos_list,
            )
            if res.get("ok"):
                self.studio_touched = True
                self.studio_mutated = True
                self.visual_verified = False
            return res

        if name == "ask_user":
            question = str(args.get("question") or "").strip() or "请选择接下来的执行方案："
            raw_opts = args.get("options") if isinstance(args.get("options"), list) else []
            opts: list[dict[str, Any]] = []
            for idx, item in enumerate(raw_opts[:6], start=1):
                if isinstance(item, str) and item.strip():
                    opts.append({"id": f"opt_{idx}", "label": item.strip()[:48], "description": "", "recommended": idx == 1})
                elif isinstance(item, dict) and str(item.get("label") or "").strip():
                    opts.append(
                        {
                            "id": str(item.get("id") or f"opt_{idx}")[:32],
                            "label": str(item.get("label") or "").strip()[:48],
                            "description": str(item.get("description") or "").strip()[:180],
                            "recommended": bool(item.get("recommended", False)),
                        }
                    )
            if not opts:
                return {"ok": False, "error": "ask_user requires at least one non-empty option"}
            self.pending_decision = {
                "question": question[:260],
                "recap": str(args.get("recap") or "").strip()[:260],
                "stepLabel": str(args.get("step_label") or "").strip()[:40],
                "allowCustom": bool(args.get("allow_custom", True)),
                "options": opts,
            }
            return {"ok": True, "awaitingUser": True, "decision": self.pending_decision}

        if name == "discover_capabilities":
            studio_connected = False
            studio_count = 0
            if self.allow_studio and self.studio_bridge is not None and hasattr(self.studio_bridge, "list_studios"):
                try:
                    studios = await self.studio_bridge.list_studios(poll_attempts=1, poll_delay=0.05)
                    studio_count = len(studios or [])
                    studio_connected = studio_count > 0
                except Exception:
                    studio_connected = False
            expansion_result: dict[str, Any] | None = None
            req_tools = args.get("request_tools") if isinstance(args.get("request_tools"), list) else None
            req_dom = str(args.get("request_domain") or "").strip()
            if req_tools or req_dom:
                expansion_result = self.request_scope_expansion(
                    request_tools=req_tools,
                    request_domain=req_dom,
                    studio_connected=studio_connected,
                )
            manifest = build_capability_manifest(
                engine=self.project_kind or "roblox",
                studio_connected=studio_connected,
                studio_count=studio_count,
                query=str(args.get("query") or ""),
                domain=str(args.get("domain") or ""),
                read_only=bool(self.read_only),
                allow_studio=bool(self.allow_studio),
                workflow_domain=self.turn_workflow_domain,
                micro_fast=self.turn_micro_fast,
                strength_profile=self.turn_strength_profile,
                task_stage=self.turn_task_stage,
                expanded_tools=self.expanded_tools,
            )
            if expansion_result is not None:
                manifest["scopeExpansion"] = expansion_result
            return manifest

        if name == "read_skill_section":
            from .knowledge import list_skills_catalog, load_skill_section, search_skills
            mode = str(args.get("mode") or "read").strip().lower()
            cluster = str(args.get("cluster") or "").strip()
            query = str(args.get("query") or "").strip()
            sid = str(args.get("skill_id") or "").strip()
            if mode == "catalog":
                raw_lim = args.get("limit")
                lim = int(raw_lim) if raw_lim is not None else 51
                return list_skills_catalog(cluster=cluster, query=query, limit=lim)
            if mode == "search":
                raw_lim = args.get("limit")
                lim = int(raw_lim) if raw_lim is not None else 8
                return search_skills(query or sid, cluster=cluster, limit=lim)
            if not sid:
                return {
                    "ok": False,
                    "error": "skill_id is required when mode='read'",
                    "hint": "Use mode='catalog' or mode='search' with query='...' to discover valid skill IDs.",
                }
            sec = str(args.get("section") or "code").strip()
            return load_skill_section(sid, sec)

        if name in CREATOR_WORKBENCH_TOOL_NAMES:
            from ..config import APP_DATA_DIR as _CWT_DATA_DIR
            res = await execute_creator_workbench_tool(
                name,
                args,
                data_dir=_CWT_DATA_DIR,
                studio_bridge=self.studio_bridge,
            )
            action_name = str(args.get("action") or "").strip().lower()
            if (
                name == "creation_flow_action"
                and action_name in ("inspect_instance_spatial", "verify_instance_constraints")
                and isinstance(res, dict)
                and res.get("ok")
            ):
                self.spatial_readback_verified = True
            if (name == "asset_workbench_action"
                    and action_name == "create_draft"
                    and isinstance(res, dict) and res.get("ok") and isinstance(res.get("draft"), dict)):
                self.model_draft = res["draft"]
                self.model_touched = True
            receipt = _classify_workbench_mutation(name, action_name, args, res)
            outcome = receipt["outcome"]
            if isinstance(res, dict):
                res = dict(res)
                res.setdefault("mutationOutcome", outcome)
                res.setdefault("mutationAttempted", receipt["studioAttempted"])
                res.setdefault("mutationConfirmed", receipt["studioConfirmed"])
            if outcome == "confirmed_studio_mutation":
                self.studio_touched = True
                self.studio_mutation_attempted = True
                self.studio_mutated = True
                self.studio_mutation_confirmed = True
                self.studio_last_mutation_failed = False
                self.visual_verified = False
            elif outcome in ("failed", "unknown", "partial") and receipt["studioAttempted"]:
                self.studio_touched = True
                self.studio_mutation_attempted = True
                self.studio_last_mutation_failed = True
                reason = receipt["reason"] or f"{name}:{action_name}:{outcome}"
                self.studio_failed_mutations.append(str(reason)[:160])
            return res

        return {"ok": False, "error": f"Unknown tool: {name}"}
