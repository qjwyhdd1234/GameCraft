"""Unified local tool registry exposed natively to Gemini/OpenAI agent loops."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
from typing import Any

from ..engines.ai_native import (
    apply_declarative_scene_patch,
    build_ai_evidence_packet,
    export_scene_spatial_graph,
)
from ..engines.blender_runner import run_blender_script
from ..engines.forma_runner import run_sculta_eval
from ..engines.spatial_3d import inspect_glb_hierarchy
from ..engines.spatial_studio import (
    AUDIT_SCENE_LUAU,
    capture_studio_motion_preview,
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
        "description": "Capture a live Roblox Studio viewport screenshot with exact Camera.CFrame, FOV, and 2D object bounding boxes. Prefer preset='reference_match' when a locked reference camera exists, or 'hero_34'/'eye_level'/'overview_45' for clean anti-occlusion framing.",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "preset": {
                    "type": "string",
                    "enum": ["reference_match", "hero_34", "eye_level", "overview_45", "closeup", "current"],
                    "description": "Camera framing preset (auto anti-occlusion).",
                },
                "target_path": {"type": "string", "description": "Optional Workspace path (e.g. Workspace.MainIsland.Windmill) to frame."},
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
        "description": "Run headless Blender 5.2 Python script for organic vegetation, sculpting, PBR baking, and GLB export.",
        "parameters": {
            "type": "object",
            "properties": {
                "script_path": {"type": "string"},
                "code": {"type": "string"},
            },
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
        "description": "Create or append structured feature build steps into the project's live Builds progress tracker (`docs/design/.genex-builds.json`). Preserves completed history unless mode='replace_pending'.",
        "parameters": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "Feature goal text (auto-decomposed if steps is omitted)"},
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
        "description": "AI-NATIVE FIRST CHOICE before placing or editing scene layouts: export compact JSON Spatial Graph of live Roblox Studio (exact AABBs of existing buildings, 7x7 terrain elevation+slope grid, Lighting/Atmosphere params, and mathematically collision-free openZones). Never guess coordinates from pixels when you can query the exact spatial graph.",
        "parameters": {
            "type": "object",
            "properties": {
                "focus_center": {"type": "array", "items": {"type": "number"}, "description": "Optional [x,y,z] center (defaults to camera focus)"},
                "focus_radius": {"type": "number", "description": "Search radius in studs (default 280)"},
                "max_objects": {"type": "integer", "description": "Max major occupied AABBs (default 80)"},
                "grid_n": {"type": "integer", "description": "Terrain sample grid resolution NxN (3..11, default 7)"},
            },
        },
    },
    {
        "name": "studio_apply_scene_patch",
        "description": "AI-NATIVE ATOMIC BATCH MUTATOR: apply declarative Lighting/Atmosphere tuning + batch spatial ops (`ground_align`, `move_transform`, `restyle`, `place_clone`, `scatter_poisson`) inside ONE atomic ChangeHistoryService transaction with automatic raycast grounding, collision avoidance against finished buildings, and Poisson biome scatter.",
        "parameters": {
            "type": "object",
            "properties": {
                "label": {"type": "string", "description": "Undo recording label"},
                "lighting": {"type": "object", "description": "Optional Lighting/Atmosphere/ColorCorrection declarative patch"},
                "ops": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "List of ops: {op:'ground_align'|'move_transform'|'restyle'|'place_clone'|'scatter_poisson', ...}",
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
]


class LocalToolExecutor:
    """Executes native local tools safely inside the selected project root."""

    def __init__(
        self,
        project_id: str,
        project_root: Path,
        studio_bridge: StudioBridge,
        *,
        reference_camera: dict[str, Any] | None = None,
        reference_image: Path | None = None,
        worker_manager: Any = None,
        desktop_uia: Any = None,
    ):
        self.project_id = project_id
        self.project_root = project_root.resolve()
        self.studio_bridge = studio_bridge
        self.reference_camera = reference_camera
        self.reference_image = reference_image
        self.worker_manager = worker_manager
        self.desktop_uia = desktop_uia
        self.studio_touched = False
        self.code_touched_files: list[str] = []
        self.model_touched = False
        self.motion_verified = False
        self.gameplay_verified = False
        self.gameplay_passed: bool | None = None
        self.gameplay_errors: list[str] = []
        self.visual_verified = False
        self.latest_snapshot_payload: dict[str, Any] | None = None
        self.latest_isolation_result: dict[str, Any] | None = None
        self.latest_motion_result: dict[str, Any] | None = None
        self.latest_gameplay_result: dict[str, Any] | None = None
        self.latest_render_path: Path | None = None

    async def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "list_files":
            p = _safe_project_path(self.project_root, str(args.get("path") or "."))
            if not p.is_dir():
                return {"ok": False, "error": f"Not a directory: {p}"}
            items = []
            for child in sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower()))[:120]:
                if child.name in (".git", "node_modules", "__pycache__"):
                    continue
                items.append({"name": child.name, "isDir": child.is_dir(), "size": child.stat().st_size if child.is_file() else 0})
            return {"ok": True, "path": str(p), "items": items}

        if name == "read_file":
            p = _safe_project_path(self.project_root, str(args["path"]))
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            start = max(1, int(args.get("start_line") or 1))
            end = min(len(lines), int(args.get("end_line") or min(len(lines), start + 240)))
            snippet = "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, end + 1))
            return {"ok": True, "path": str(p), "totalLines": len(lines), "content": snippet}

        if name == "write_file":
            p = _safe_project_path(self.project_root, str(args["path"]))
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(str(args["content"]), encoding="utf-8")
            rel_s = p.relative_to(self.project_root).as_posix()
            if rel_s not in self.code_touched_files:
                self.code_touched_files.append(rel_s)
            return {"ok": True, "path": str(p), "bytes": p.stat().st_size}

        if name == "edit_file":
            p = _safe_project_path(self.project_root, str(args["path"]))
            text = p.read_text(encoding="utf-8")
            target = str(args["target"])
            if target not in text:
                return {"ok": False, "error": "Target text not found in file."}
            updated = text.replace(target, str(args["replacement"]), 1)
            p.write_text(updated, encoding="utf-8")
            rel_s = p.relative_to(self.project_root).as_posix()
            if rel_s not in self.code_touched_files:
                self.code_touched_files.append(rel_s)
            return {"ok": True, "path": str(p)}

        if name == "studio_execute_luau":
            self.studio_touched = True
            res = await self.studio_bridge.execute_luau(str(args["script"]))
            return {"ok": True, "result": res}

        if name == "studio_capture_snapshot":
            preset = str(args.get("preset") or ("reference_match" if self.reference_camera else "current"))
            restore_cam = self.reference_camera if (preset == "reference_match" and self.reference_camera) else None
            snap = await capture_studio_spatial_snapshot(
                self.studio_bridge,
                self.project_id,
                title=str(args.get("title") or "Roblox Studio 实机快照"),
                restore_camera=restore_cam,
                camera_preset="current" if (restore_cam or preset == "reference_match") else preset,
                target_path=str(args.get("target_path") or ""),
            )
            self.latest_snapshot_payload = snap
            self.visual_verified = True
            return {
                "ok": True,
                "snapshot_id": snap["snapshot_id"],
                "image_path": snap["image_path"],
                "usedPreset": preset,
                "object_count": len(snap["meta"].get("objects") or []),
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
            self.visual_verified = True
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
                title=str(args.get("title") or ""),
            )
            self.latest_motion_result = mot
            self.latest_snapshot_payload = mot["anim_payload"]
            self.motion_verified = True
            self.visual_verified = True
            return {
                "ok": True,
                "anim_snapshot_id": mot["anim_payload"]["snapshot_id"],
                "anim_image_path": mot["anim_payload"]["image_path"],
                "sheet_snapshot_id": mot["sheet_payload"]["snapshot_id"],
                "sheet_image_path": mot["sheet_payload"]["image_path"],
                "motion": mot["motion"],
            }

        if name == "studio_verify_gameplay":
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
            self.latest_gameplay_result = gp
            self.latest_snapshot_payload = gp["anim_payload"]
            self.gameplay_verified = True
            self.gameplay_passed = bool(gp["passed"])
            self.gameplay_errors = list(gp.get("errors") or [])
            self.visual_verified = True
            return {
                "ok": True,
                "passed": gp["passed"],
                "errors": gp["errors"],
                "warnings": gp["warnings"],
                "consoleTail": gp["consoleTail"],
                "probeResults": gp["probeResults"],
                "anim_image_path": gp["anim_payload"]["image_path"],
                "sheet_image_path": gp["sheet_payload"]["image_path"],
            }

        if name == "studio_sync_script":
            self.studio_touched = True
            p = _safe_project_path(self.project_root, str(args["local_path"]))
            rel_s = p.relative_to(self.project_root).as_posix()
            if rel_s not in self.code_touched_files:
                self.code_touched_files.append(rel_s)
            src = p.read_text(encoding="utf-8-sig")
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
            return {"ok": True, "result": res}

        if name == "studio_save_place":
            sid, _ = await self.studio_bridge.resolve_studio_id()
            res = await self.studio_bridge.call_raw("save_place", {"studio_id": sid}, timeout=30)
            return {"ok": True, "saved": True, "raw": str(res)[:300]}

        if name in ("sculta_eval", "forma_eval"):
            self.model_touched = True
            res = await asyncio.to_thread(
                run_sculta_eval,
                self.project_root,
                code=args.get("code"),
                out_mesh=args.get("out_mesh"),
                render_png=args.get("render_png"),
            )
            if res.get("render_png"):
                self.latest_render_path = Path(res["render_png"])
                self.visual_verified = True
            return res

        if name == "blender_run":
            self.model_touched = True
            res = await asyncio.to_thread(
                run_blender_script,
                self.project_root,
                script_path=args.get("script_path"),
                code=args.get("code"),
            )
            return res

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
            return await export_scene_spatial_graph(
                self.studio_bridge,
                focus_center=args.get("focus_center") if isinstance(args.get("focus_center"), list) else None,
                focus_radius=float(args.get("focus_radius") or 280.0),
                max_objects=int(args.get("max_objects") or 80),
                grid_n=int(args.get("grid_n") or 7),
            )

        if name == "studio_apply_scene_patch":
            self.studio_touched = True
            return await apply_declarative_scene_patch(self.studio_bridge, args)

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

        return {"ok": False, "error": f"Unknown tool: {name}"}
