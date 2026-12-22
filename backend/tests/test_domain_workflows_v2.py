"""Comprehensive regression tests for V2 8-domain workflows, sub-tracks, Stage 0 concept art,
4-tier reference radar, multi-layer spatial graph/patch, elevation contours, and code-level hard gates.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import tempfile
import unittest

from PIL import Image

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from gas.agent.domain_workflows import (
    build_domain_stage_plan,
    build_stage_execution_footer,
    classify_workflow_domain,
)
from gas.agent.diagnostics import render_turn_report_md
from gas.agent.orchestrator import _is_whole_sector_pick, build_spatial_context_prompt
from gas.agent.workflow import detect_cli_mutations, evaluate_hard_finish_gate, is_micro_fast_task
from gas.cli import build_parser
from gas.engines.ai_native import (
    build_scene_graph_luau,
    compile_scene_patch_luau,
    compute_visual_metrics_vs_reference,
    render_elevation_contour_and_profiles,
)
from gas.engines.concept_art import (
    analyze_reference_elevation_and_depth,
    detect_concept_art_intent,
    discover_reference_images,
    get_multiview_template,
    render_multiview_concept_sheet,
)
from gas.engines.spatial_studio import (
    build_orbit_camera_luau,
    build_place_camera_luau,
    build_sector_probe_luau,
    build_smart_camera_luau,
    render_reference_vs_live_comparison_board,
)


def _make_png(path: Path, color: tuple[int, int, int] = (90, 120, 150), size: tuple[int, int] = (160, 120)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", size, color)
    im.save(path, format="PNG")
    return path


class _FakeDB:
    def __init__(self, snapshots: list[dict]):
        self._snaps = snapshots

    def list_snapshots(self, project_id: str, limit: int = 60):
        return self._snaps[:limit]

    def get_snapshot(self, sid: str):
        return next((s for s in self._snaps if s.get("id") == sid), None)


class _DummyExecutor:
    def __init__(self, **kwargs):
        self.project_kind = "roblox"
        self.studio_disconnected = False
        self.studio_disconnect_error = ""
        self.studio_mutated = False
        self.code_touched_files = []
        self.remote_scripts_touched = []
        self.touched_model_paths = []
        self.model_touched = False
        self.deep_model_audited = False
        self.security_verified = False
        self.motion_verified = False
        self.gameplay_verified = False
        self.gameplay_passed = None
        self.gameplay_errors = []
        self.visual_verified = False
        self.latest_render_path = None
        self.latest_snapshot_payload = None
        self.latest_visual_kind = ""
        self.loop_exhausted = False
        for k, v in kwargs.items():
            setattr(self, k, v)


class _OfflineBridge:
    async def list_studios(self, **_kwargs):
        return []


class DomainWorkflowsV2Tests(unittest.TestCase):
    def test_01_character_humanoid_vs_creature_morphology_split(self) -> None:
        # Armored humanoid Boss -> stays on humanoid_outfit + splits Part 4 weapon
        d_knight = classify_workflow_domain("做一个暗黑重甲守夜骑士Boss，含头盔、肩甲、披风和双手大剑")
        self.assertEqual(d_knight["domain"], "character_outfit")
        self.assertEqual(d_knight["subTrack"], "humanoid_outfit")
        stages_k = build_domain_stage_plan(d_knight, "做一个暗黑重甲守夜骑士Boss，含头盔、肩甲、披风和双手大剑", has_reference=True)
        ids_k = [s["id"] for s in stages_k]
        self.assertIn("part_1_master", ids_k)
        self.assertIn("part_4_hero_weapon", ids_k)

        # Quadruped dragon monster -> routes to creature_monster (blockout first, no helmet part_1_master)
        d_dragon = classify_workflow_domain("建模一只四足烈焰巨龙怪物Boss模型")
        self.assertEqual(d_dragon["domain"], "character_outfit")
        self.assertEqual(d_dragon["subTrack"], "creature_monster")
        stages_d = build_domain_stage_plan(d_dragon, "建模一只四足烈焰巨龙怪物Boss模型", has_reference=True)
        ids_d = [s["id"] for s in stages_d]
        self.assertIn("creature_blockout_silhouette", ids_d)
        self.assertIn("creature_head_focal", ids_d)
        self.assertNotIn("part_1_master", ids_d)
        self.assertIn("完全以多角度效果图实测轮廓为准", stages_d[0]["focus"])

    def test_02_stage_0_triggers_missing_explicit_expand_and_tweak_guard(self) -> None:
        d_prop = classify_workflow_domain("做一座哥特风残破石桥模型")
        self.assertEqual(d_prop["domain"], "scene_prop_foliage")
        # 1) Missing reference -> Stage 0 inserted
        s_missing = build_domain_stage_plan(d_prop, "做一座哥特风残破石桥模型", has_reference=False)
        self.assertEqual(s_missing[0]["id"], "stage_0_concept")
        self.assertTrue(s_missing[0].get("readOnlyOrPlanning"))

        # 2) Has reference, normal build -> Stage 0 skipped
        s_has_ref = build_domain_stage_plan(d_prop, "按石桥效果图做一座石桥模型", has_reference=True)
        self.assertNotEqual(s_has_ref[0]["id"], "stage_0_concept")

        # 3) Explicit request to generate fresh concept art -> Stage 0 FORCED even when has_reference=True!
        s_explicit = build_domain_stage_plan(d_prop, "先重新生成一张哥特石桥效果图，再按它制作", has_reference=True)
        self.assertEqual(s_explicit[0]["id"], "stage_0_concept")

        # 4) Explicit expand angles from 1 image -> Stage 0 inserted with expand_angles
        d_map = classify_workflow_domain("根据这张地图效果图补出其他角度的俯视和背面效果图并建图")
        s_expand = build_domain_stage_plan(d_map, "根据这张地图效果图补出其他角度的俯视和背面效果图并建图", has_reference=True)
        self.assertEqual(s_expand[0]["id"], "stage_0_concept")
        self.assertIn("expand_angles", s_expand[0]["focus"])

        # 5) Minor local tweak -> NEVER triggers Stage 0 even if has_reference=False!
        intent_tweak = detect_concept_art_intent("把头盔颜色调暗一点")
        self.assertTrue(intent_tweak["isMinorLocalTweak"])
        d_char = classify_workflow_domain("把头盔颜色调暗一点")
        s_tweak = build_domain_stage_plan(d_char, "把头盔颜色调暗一点", has_reference=False)
        self.assertNotEqual(s_tweak[0]["id"], "stage_0_concept")

    def test_03_four_tier_reference_radar_and_domain_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            map_img = _make_png(root / "docs" / "design" / "island_map_hero.png", (60, 140, 200))
            bridge_f = _make_png(root / "docs" / "design" / "concepts" / "gothic_bridge_front.png", (120, 120, 130))
            bridge_s = _make_png(root / "docs" / "design" / "concepts" / "gothic_bridge_side.png", (130, 120, 120))
            # PBR noise file that must be ignored!
            _make_png(root / "assets" / "gothic_bridge_normal.png", (128, 128, 255))
            knight_canvas = _make_png(root / "snap_knight.png", (40, 40, 50))

            fake_db = _FakeDB(
                [
                    {
                        "id": "snap_c1",
                        "source": "concept_art",
                        "title": "暗黑守夜骑士效果图",
                        "image_path": str(knight_canvas),
                        "meta": {"sourcePath": "knight_concept.png", "conceptArt": {"subject": "守夜骑士", "angle": "hero_34"}},
                    }
                ]
            )

            # L2 canvas hit without dragging into chat
            res_k = discover_reference_images(
                db=fake_db,
                project_id="p1",
                project_root=root,
                user_text="开始精雕守夜骑士头盔",
                domain="character_outfit",
                map_director_ref=map_img,
                map_director_rel="docs/design/island_map_hero.png",
            )
            self.assertEqual(res_k["sourceTier"], "L2_canvas")
            self.assertEqual(res_k["primaryPath"], knight_canvas)

            # L3 project directory scan finds bridge + bundles sibling angle, ignores _normal.png!
            res_b = discover_reference_images(
                db=fake_db,
                project_id="p1",
                project_root=root,
                user_text="制作 gothic bridge 石桥模型",
                domain="scene_prop_foliage",
                map_director_ref=map_img,
                map_director_rel="docs/design/island_map_hero.png",
            )
            self.assertEqual(res_b["sourceTier"], "L3_project")
            mv_names = {m["path"].name for m in res_b["multiViewPaths"]}
            self.assertIn("gothic_bridge_front.png", mv_names)
            self.assertIn("gothic_bridge_side.png", mv_names)
            self.assertNotIn("gothic_bridge_normal.png", mv_names)

            # Domain isolation: asking for an unmentioned sword must NOT hijack the island map reference!
            res_sw = discover_reference_images(
                db=fake_db,
                project_id="p1",
                project_root=root,
                user_text="做一把全新的圣光大剑武器模型",
                domain="scene_prop_foliage",
                map_director_ref=map_img,
                map_director_rel="docs/design/island_map_hero.png",
            )
            self.assertIsNone(res_sw["primaryPath"])
            self.assertEqual(res_sw["sourceTier"], "none")

            # Map domain DOES use MapDirector ref
            res_m = discover_reference_images(
                db=fake_db,
                project_id="p1",
                project_root=root,
                user_text="开始搭建地图光影和地形",
                domain="map_level",
                map_director_ref=map_img,
                map_director_rel="docs/design/island_map_hero.png",
            )
            self.assertEqual(res_m["primaryPath"].resolve(), map_img.resolve())

    def test_04_dynamic_stage_footers_no_cross_domain_leak(self) -> None:
        # Read-only debug stage must NEVER say studio_scene_graph or forbid read-only probing
        d_dbg = classify_workflow_domain("排查一下商店点击购买报错为什么")
        st_dbg = build_domain_stage_plan(d_dbg, "排查一下商店点击购买报错为什么")
        f_dbg = build_stage_execution_footer(d_dbg, st_dbg[0])
        self.assertIn("只读", f_dbg)
        self.assertNotIn("studio_scene_graph", f_dbg)
        self.assertNotIn("严禁只做只读探测", f_dbg)

        # Character modeling stage uses Blender/deep_audit, NOT studio_scene_graph
        d_ch = classify_workflow_domain("分部件精雕骑士头盔")
        st_ch = build_domain_stage_plan(d_ch, "分部件精雕骑士头盔", has_reference=True)
        f_ch = build_stage_execution_footer(d_ch, st_ch[0])
        self.assertIn("blender_run", f_ch)
        self.assertNotIn("studio_scene_graph", f_ch)

        # Map stage uses contour + multi_angle
        d_mp = classify_workflow_domain("按效果图建整张地图")
        st_mp = build_domain_stage_plan(d_mp, "按效果图建整张地图", has_reference=True)
        self.assertEqual(len(st_mp), 4)
        self.assertIn("DayNightConfig", st_mp[0]["focus"])
        f_mp = build_stage_execution_footer(d_mp, st_mp[0])
        self.assertIn("render_contour=True", f_mp)
        self.assertIn("multi_angle=True", f_mp)

    def test_05_gameplay_ui_and_anim_vfx_subtracks(self) -> None:
        # Workflow 4: LiveTuning Config contract + functional Playtest assertion
        d_gp = classify_workflow_domain("从零开发一套完整战斗系统与商店系统")
        st_gp = build_domain_stage_plan(d_gp, "从零开发一套完整战斗系统与商店系统")
        self.assertIn("LiveTuning", st_gp[0]["focus"])
        self.assertIn("ask_user", st_gp[0]["focus"])
        self.assertIn("server_test_luau", st_gp[-1]["focus"])

        # Workflow 5: Big new UI without ref triggers Stage 0 mockup
        d_ui = classify_workflow_domain("从零设计制作一套完整HUD和主菜单UI界面")
        self.assertEqual(d_ui["domain"], "ui_hud")
        st_ui = build_domain_stage_plan(d_ui, "从零设计制作一套完整HUD和主菜单UI界面", has_reference=False)
        self.assertEqual(st_ui[0]["id"], "stage_0_concept")

        # Workflow 6: VFX sub-track vs Rig Animation sub-track
        d_vfx = classify_workflow_domain("制作火焰斩击刀光特效和粒子打击感顿帧")
        self.assertEqual(d_vfx["domain"], "animation_vfx")
        self.assertEqual(d_vfx["subTrack"], "vfx_juice")
        st_vfx = build_domain_stage_plan(d_vfx, "制作火焰斩击刀光特效和粒子打击感顿帧")
        self.assertEqual(st_vfx[0]["id"], "vfx_layers_config")

        d_rig = classify_workflow_domain("给巨龙绑骨刷权并做挥爪攻击循环步态动画")
        self.assertEqual(d_rig["domain"], "animation_vfx")
        self.assertEqual(d_rig["subTrack"], "rig_animation")
        st_rig = build_domain_stage_plan(d_rig, "给巨龙绑骨刷权并做挥爪攻击循环步态动画")
        self.assertIn("dual_angle=True", st_rig[-1]["focus"])

    def test_06_spatial_graph_multilayer_5pt_patch_contour_and_multiview_sheets(self) -> None:
        sg_lua = build_scene_graph_luau(grid_n=12)
        self.assertIn("probeVerticalStack", sg_lua)
        self.assertIn("verticalProbes", sg_lua)
        self.assertIn("elevationSummary", sg_lua)

        patch_lua = compile_scene_patch_luau(
            {
                "label": "test",
                "roadCorridors": [[0, 0, 100, 0, 14]],
                "ops": [
                    {"op": "place_clone", "templatePath": "ServerStorage.House", "x": 30, "z": 30, "targetY": 12, "autoFoundation": True, "facePoint": [30, 0]},
                    {"op": "scatter_clusters", "heroTemplatePath": "ServerStorage.Tree", "clusterCount": 4},
                ],
            }
        )
        self.assertIn("probeOffsets", patch_lua)
        self.assertIn("_AutoFoundationPlinth", patch_lua)
        self.assertIn("hitsRoadCorridors", patch_lua)
        self.assertIn("scatter_clusters", patch_lua)

        cam_lua = build_smart_camera_luau(preset="side_flank")
        self.assertIn("Enum.CameraType.Custom", cam_lua)
        self.assertIn("side_flank", cam_lua)

        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            # Elevation contour + X/Z profiles rendering
            fake_graph = {
                "elevationSummary": {"multiLevelZones": 2},
                "occupiedBoxes": [{"name": "Tower", "min": [0, 0, 0], "max": [20, 40, 20]}],
                "verticalProbes": [{"tag": "Bridge", "x": 10, "z": 10, "layerCount": 3}],
                "terrainHeightGrid": [
                    {"x": float(ix * 20), "z": float(iz * 20), "y": float(ix * 4 + iz * 2), "slopeDeg": 35.0 if ix == 2 else 8.0}
                    for ix in range(4)
                    for iz in range(4)
                ],
            }
            contour_p = render_elevation_contour_and_profiles(fake_graph, tdir / "contour.png")
            self.assertIsNotNone(contour_p)
            self.assertTrue(contour_p.is_file())

            # Multi-view concept sheet + depth analysis + ref-vs-live board + 3-band metrics
            v1 = _make_png(tdir / "v1.png", (70, 130, 190))
            v2 = _make_png(tdir / "v2.png", (90, 150, 120))
            sheet = render_multiview_concept_sheet([("Front", v1), ("Top", v2)], tdir / "mv_sheet.png")
            self.assertTrue(sheet.is_file())

            cmp_board = render_reference_vs_live_comparison_board(v1, v2, tdir / "cmp.png")
            self.assertTrue(cmp_board.is_file())

            depth_res = analyze_reference_elevation_and_depth(v1, tdir / "depth.png")
            self.assertTrue(depth_res["ok"])
            self.assertTrue((tdir / "depth.png").is_file())

            vm = compute_visual_metrics_vs_reference(v2, v1)
            self.assertTrue(vm["ok"])
            self.assertIn("skyLuminanceDelta", vm["delta"])
            self.assertIn("midLuminanceDelta", vm["delta"])
            self.assertIn("groundLuminanceDelta", vm["delta"])

            tpl_key, angles = get_multiview_template("map_level")
            self.assertEqual(tpl_key, "map_level")
            self.assertEqual(len(angles), 4)

    def test_07_hard_gates_security_and_offline_motion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Write an intentionally vulnerable RemoteEvent server script (zero validation!)
            vuln = root / "src" / "server" / "ShopServer.server.luau"
            vuln.parent.mkdir(parents=True, exist_ok=True)
            vuln.write_text(
                "local ReplicatedStorage = game:GetService('ReplicatedStorage')\n"
                "local BuyEvent = ReplicatedStorage.BuyEvent\n"
                "BuyEvent.OnServerEvent:Connect(function(player, amount)\n"
                "    player.leaderstats.Gold.Value += amount\n"
                "end)\n",
                encoding="utf-8",
            )
            ex_sec = _DummyExecutor(
                code_touched_files=["src/server/ShopServer.server.luau"],
                remote_scripts_touched=["src/server/ShopServer.server.luau"],
            )
            res_sec = asyncio.run(
                evaluate_hard_finish_gate(
                    contract={"required": "gameplay", "reason": "test"},
                    studio_bridge=_OfflineBridge(),
                    project_id="p1",
                    project_root=root,
                    executor=ex_sec,
                    user_text="实现商店购买",
                    picks=[],
                    reference_camera=None,
                    allow_studio=True,
                )
            )
            self.assertFalse(res_sec["passed"])
            self.assertTrue(any("安全门禁拦截" in d for d in res_sec["defects"]))

            # Offline motion gate intercepts when model was touched without multi-frame render
            ex_mot = _DummyExecutor(model_touched=True, latest_render_path=None)
            res_mot = asyncio.run(
                evaluate_hard_finish_gate(
                    contract={"required": "motion", "reason": "test"},
                    studio_bridge=_OfflineBridge(),
                    project_id="p1",
                    project_root=root,
                    executor=ex_mot,
                    user_text="做角色攻击动画",
                    picks=[],
                    reference_camera=None,
                    allow_studio=True,
                )
            )
            self.assertFalse(res_mot["passed"])
            self.assertTrue(any("多帧" in d for d in res_mot["defects"]))

    def test_08_log_audit_fixes_micro_fast_cli_mutations_and_multiangle_cli(self) -> None:
        # 1) "给这个板块再做其他三个视角的实机画面截图" with picks must NOT be misrouted into micro_fast!
        self.assertFalse(is_micro_fast_task("给这个板块再做其他三个视角的实机画面截图", has_picks=True))
        # Genuine micro-op with picks still enters micro_fast!
        self.assertTrue(is_micro_fast_task("删掉这个树", has_picks=True))

        # 2) Read-only CLI `Get-ChildItem .studio` listing mentioning "roblox" must NOT flag studio_touched!
        ro_events = [
            {"tool": "run_command", "ok": True, "detail": "Get-ChildItem .studio", "summary": "roblox_bridge.json"},
            {"tool": "read_file", "ok": True, "detail": "pick.png", "summary": ""},
        ]
        sig_ro = detect_cli_mutations(ro_events, "未挂载 Roblox Studio MCP")
        self.assertFalse(sig_ro["studio_touched"])
        # Actual gamecraft execute-luau / scene-patch DOES flag studio_touched
        mut_events = [{"tool": "run_command", "ok": True, "detail": "gamecraft execute-luau --code '...'", "summary": "ok"}]
        sig_mut = detect_cli_mutations(mut_events, "done")
        self.assertTrue(sig_mut["studio_touched"])

        # 3) CLI parser supports `capture --multi-angle --angles ...` and `execute-luau`
        parser = build_parser()
        ns_cap = parser.parse_args(["capture", "--multi-angle", "--angles", "top_overview,side_flank,back_reverse", "--target", "Workspace.Bridge"])
        self.assertTrue(ns_cap.multi_angle)
        self.assertEqual(ns_cap.target, "Workspace.Bridge")
        ns_lua = parser.parse_args(["execute-luau", "--code", "return 1"])
        self.assertEqual(ns_lua.code, "return 1")

        # 4) Diagnostic report includes workflowDomain, subTrack & refSourceTier
        md = render_turn_report_md(
            {
                "turnId": "turn_test",
                "status": "ok",
                "workflowDomain": "map_level",
                "subTrack": "",
                "refSourceTier": "L2_canvas",
                "refRel": "docs/design/map_hero.png",
                "metrics": {},
            }
        )
        self.assertIn("map_level", md)
        self.assertIn("L2_canvas", md)

    def test_09_no_local_contour_defaults_to_whole_sector_rule(self) -> None:
        # 1) Whole-island contour (box area ~0.69) -> whole_sector, never narrows to center prop!
        whole_pick = {
            "anchor": {
                "kind": "roblox_studio",
                "box": [0.1168, 0.0638, 0.8575, 0.9996],
                "primary": {
                    "worldPosition": [507.8, 72.1, 83.4],
                    "ownerModel": {"name": "S4_WillowSpring_GlassAqueduct", "fullName": "Workspace.SRDecoKit_v1.S4_WillowSpring_GlassAqueduct"},
                },
            }
        }
        self.assertTrue(_is_whole_sector_pick(whole_pick))
        prompt_w, _ = build_spatial_context_prompt("给这个板块拍其他三个视角", [whole_pick])
        self.assertIn('"selectionScope": "whole_sector"', prompt_w)
        self.assertIn("centerReferenceHit", prompt_w)
        self.assertNotIn('"primaryHit"', prompt_w)

        # 2) Localized small contour (box area ~0.04) -> local_part, keeps exact primaryHit!
        local_pick = {
            "anchor": {
                "kind": "roblox_studio",
                "box": [0.42, 0.45, 0.62, 0.65],
                "primary": {
                    "worldPosition": [507.8, 72.1, 83.4],
                    "ownerModel": {"name": "S4_WillowSpring_GlassAqueduct", "fullName": "Workspace.SRDecoKit_v1.S4_WillowSpring_GlassAqueduct"},
                },
            }
        }
        self.assertFalse(_is_whole_sector_pick(local_pick))
        prompt_l, _ = build_spatial_context_prompt("把这个拱桥调高一点", [local_pick])
        self.assertIn('"selectionScope": "local_part"', prompt_l)
        self.assertIn('"primaryHit"', prompt_l)

        # 3) Zero-pick orbit camera auto-raycasts center along look vector & never excludes Terrain
        orb_lua = build_orbit_camera_luau(None, {"pos": [334.5, 233.9, 193.5], "look": [0.707, -0.584, -0.399], "fov": 70.0}, delta_az_deg=90.0)
        self.assertIn("ws:Raycast(basePos, baseLook * 1800", orb_lua)
        self.assertIn('not ch:IsA("Terrain")', orb_lua)
        self.assertIn("targetFillX = isIndoor and 0.80 or 0.85", orb_lua)
        self.assertIn("local applyDeltaDeg = 90.00", orb_lua)

    def test_10_unified_complex_terrain_sector_probe_and_verification_standard(self) -> None:
        probe_lua = build_sector_probe_luau(
            [507.8, 72.1, 83.4],
            {"pos": [334.5, 233.9, 193.5], "look": [0.707, -0.584, -0.399], "fov": 70.0},
            target_path="Workspace.S4_WillowCascades",
        )
        # 1-pass probe mode (applyDeltaDeg = nil) returning all 4 cardinal angles + top overview
        self.assertIn("local applyDeltaDeg = nil", probe_lua)
        self.assertIn("deg_0 = packSol(sol0)", probe_lua)
        self.assertIn("deg_270 = packSol(sol270)", probe_lua)
        # Anti-bridge-leak + Terrain-safe filter
        self.assertIn('not ch:IsA("Terrain")', probe_lua)
        self.assertIn("isBridgeLikeName", probe_lua)
        # 2-level mainland container match + open mainland disc fallback
        self.assertIn("continent_folder", probe_lua)
        self.assertIn("open_mainland", probe_lua)
        # Indoor ceiling/wall safety + basin elevation + hybrid fixed-radius turntable + external LOS
        self.assertIn("indoor_safe", probe_lua)
        self.assertIn("isBasin", probe_lua)
        self.assertIn("fixed_radius", probe_lua)
        self.assertIn("elongated_fit", probe_lua)
        self.assertIn("extCheckDist", probe_lua)

        place_lua = build_place_camera_luau([907.1, 299.8, 366.3], [707.4, 6.3, 51.9], fov=70.0)
        self.assertIn("CFrame.lookAt(p, t)", place_lua)
        self.assertIn("Enum.CameraType.Custom", place_lua)

    def test_11_log_audit_cli_help_no_false_autosave_and_idle_timeout(self) -> None:
        # Running `gamecraft --help` outputs `execute-luau, scene-patch` in stdout summary;
        # detect_cli_mutations MUST NOT mistake that help text for a Studio mutation!
        help_events = [
            {
                "tool": "run_command",
                "detail": "gamecraft --help; Get-ChildItem docs/design",
                "summary": "usage: gamecraft {status,capture,execute-luau,scene-patch,verify-gameplay}",
            },
            {
                "tool": "read_file",
                "detail": "06_concept_world_panorama.jpg",
                "summary": "",
            },
        ]
        sig_help = detect_cli_mutations(help_events, "已生成3个视角效果图")
        self.assertFalse(sig_help["studio_touched"])

        # Real Studio mutation command MUST still be detected
        mut_events = [
            {
                "tool": "run_command",
                "detail": "gamecraft execute-luau --file @edit.luau",
                "summary": '{"ok": true}',
            }
        ]
        sig_mut = detect_cli_mutations(mut_events, "已修改场景")
        self.assertTrue(sig_mut["studio_touched"])

    def test_12_disk_concept_canvas_sync_playtest_filter_cli_bloat_and_log_isolation(self) -> None:
        from unittest.mock import patch
        from gas.agent.diagnostics import _effective_logs_dir, analyze_turn_diagnostics
        from gas.agent.orchestrator import inspect_cli_conversation_bloat
        from gas.engines.concept_art import build_disk_concept_art_payloads, _is_noise_image

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cref = root / "docs" / "design" / "map-sectors-v2" / "concept_refs"
            f_v2 = _make_png(cref / "07_eastbay_view2_aerial_overview.png", (70, 150, 190))
            f_v3 = _make_png(cref / "08_eastbay_view3_side_elevation.png", (80, 160, 140))
            f_v4 = _make_png(cref / "09_eastbay_view4_reverse_vista.png", (90, 140, 180))
            f_sheet = _make_png(cref / "10_eastbay_4views_sheet.png", (110, 170, 150))
            f_playtest = _make_png(root / "docs" / "design" / "map-sectors-v2" / "v5_playtest_01.png", (40, 40, 40))
            f_norm = _make_png(cref / "brick_normal.png", (128, 128, 255))
            f_concept06 = _make_png(cref / "06_concept_world_panorama.jpg", (90, 180, 160))

            # 1) side_elevation is a valid concept angle, NOT noise; playtest & normal maps ARE noise!
            self.assertFalse(_is_noise_image(f_v3))
            self.assertTrue(_is_noise_image(f_playtest))
            self.assertTrue(_is_noise_image(f_norm))

            # 2) build_disk_concept_art_payloads converts all 4 views, drops playtest/normal, puts 4views sheet LAST
            snap_tmp = root / "_snaps"
            with patch("gas.engines.concept_art.SNAPSHOTS_DIR", snap_tmp):
                payloads = build_disk_concept_art_payloads(
                    project_id="test_proj_sync",
                    project_root=root,
                    files=[f_sheet, f_playtest, f_v3, f_norm, f_v2, f_v4],
                    domain="map_level",
                    subject="东湾板块",
                )
            self.assertEqual(len(payloads), 4)
            self.assertEqual(payloads[-1]["angle"], "sheet")
            self.assertIn("10_eastbay_4views_sheet.png", payloads[-1]["project_rel"])
            self.assertTrue(all(Path(p["image_path"]).is_file() for p in payloads))

            # 3) L2 canvas snapshot pointing to v5_playtest_01.png (stored as snap_xxx.png) MUST be filtered out!
            snap_playtest_copy = _make_png(root / "snap_abc123.png", (40, 40, 40))
            snap_concept_copy = _make_png(root / "snap_def456.png", (90, 180, 160))
            db = _FakeDB(
                [
                    {
                        "id": "snap_playtest",
                        "source": "upload",
                        "title": "v5_playtest_01.png",
                        "image_path": str(snap_playtest_copy),
                        "meta": {"sourcePath": "docs/design/map-sectors-v2/v5_playtest_01.png"},
                    },
                    {
                        "id": "snap_concept",
                        "source": "upload",
                        "title": "06_concept_world_panorama.jpg",
                        "image_path": str(snap_concept_copy),
                        "meta": {"sourcePath": "docs/design/map-sectors-v2/concept_refs/06_concept_world_panorama.jpg"},
                    },
                ]
            )
            disc = discover_reference_images(
                db=db,
                project_id="p1",
                project_root=root,
                user_text="给这个板块的效果图出其他3个视角的效果图",
                domain="map_level",
            )
            self.assertNotIn("playtest", disc["primaryRel"].lower())
            self.assertIn("concept", disc["primaryRel"].lower())

            # 4) CLI conversation bloat detector catches both high token counts and bloated transcript files
            broot = root / "brain"
            small_dir = broot / "cid_small" / ".system_generated" / "logs"
            small_dir.mkdir(parents=True, exist_ok=True)
            (small_dir / "transcript.jsonl").write_text('{"a":1}\n' * 5, encoding="utf-8")
            rot_small, _ = inspect_cli_conversation_bloat("cli_agy", "cid_small", last_input_tokens=120_000, brain_root=broot)
            self.assertFalse(rot_small)

            rot_tok, rsn_tok = inspect_cli_conversation_bloat("cli_agy", "cid_small", last_input_tokens=600_000, brain_root=broot)
            self.assertTrue(rot_tok)
            self.assertIn("600,000", rsn_tok)

            big_dir = broot / "cid_big" / ".system_generated" / "logs"
            big_dir.mkdir(parents=True, exist_ok=True)
            (big_dir / "transcript.jsonl").write_text(("x" * 1600 + "\n") * 45, encoding="utf-8")
            rot_big, rsn_big = inspect_cli_conversation_bloat("cli_agy", "cid_big", last_input_tokens=0, brain_root=broot)
            self.assertTrue(rot_big)
            self.assertTrue(bool(rsn_big))

            # 5) Diagnostics isolate unittest from real user LOGS_DIR, unless explicitly patched; flags bloat + timeout
            self.assertIsNone(_effective_logs_dir())
            custom_logs = root / "custom_logs"
            with patch("gas.agent.diagnostics.LOGS_DIR", custom_logs):
                self.assertEqual(_effective_logs_dir(), custom_logs)
            f_bloat = analyze_turn_diagnostics({"status": "timeout", "error": "idle timeout", "metrics": {"inputTokens": 900_000}})
            codes = {f["code"] for f in f_bloat}
            self.assertIn("turn_timeout", codes)
            self.assertIn("cli_session_bloat", codes)

    def test_13_retry_preserves_contour_pick_metadata_and_prompt_summary(self) -> None:
        from gas.agent.orchestrator import build_spatial_context_prompt

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ann = _make_png(root / "pick_ann.png", (60, 120, 180))
            crop = _make_png(root / "pick_crop.png", (90, 150, 210))
            pick = {
                "id": "pick_retry_contour",
                "snapshot_id": "snap_1",
                "u": 0.42,
                "v": 0.55,
                "box": [0.30, 0.40, 0.55, 0.70],
                "annotated_path": str(ann),
                "crop_path": str(crop),
                "anchor": {
                    "kind": "roblox_studio",
                    "uv": [0.42, 0.55],
                    "box": [0.30, 0.40, 0.55, 0.70],
                    "silhouette": {
                        "label": "拱桥",
                        "centroid": [0.42, 0.55],
                        "areaRatio": 0.08,
                        "polygons": [[[0.30, 0.40], [0.55, 0.40], [0.55, 0.70], [0.30, 0.70]]],
                    },
                    "containedParts": [{"name": "ArchStone", "fullName": "Workspace.Bridge.ArchStone"}],
                },
            }
            prompt, imgs = build_spatial_context_prompt("把这个轮廓里的拱桥改高一点", [pick], ["Workspace.Bridge.ArchStone"])
            self.assertEqual(len(imgs), 2)
            self.assertIn(ann, imgs)
            self.assertIn(crop, imgs)
            self.assertIn('"selectedContour"', prompt)
            self.assertIn('"hasExplicitContour": true', prompt)
            self.assertIn("Workspace.Bridge.ArchStone", prompt)

    def test_14_agy_brain_watchdog_activity_and_timeout_image_rescue(self) -> None:
        import os
        import time
        from gas.agent.models import scan_agy_brain_activity
        from gas.agent.orchestrator import recover_agy_brain_images

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            broot = root / "brain"
            cid = "cid_subagent_test"
            bdir = broot / cid
            bdir.mkdir(parents=True, exist_ok=True)
            t_start = time.time() - 10.0

            # 1) Before any new image, brain activity stays at since_mtime
            mt0, imgs0 = scan_agy_brain_activity(cid, t_start, brain_root=broot)
            self.assertEqual(mt0, t_start)
            self.assertEqual(imgs0, [])

            # 2) Subagent writes v1 then v2 for view2, and v1 for view4
            v2_1 = _make_png(bdir / "eastbay_view2_right_90deg_1797397774592.png", (70, 140, 190))
            v2_2 = _make_png(bdir / "eastbay_view2_right_90deg_v2_1797397908195.png", (80, 150, 200))
            v4_1 = _make_png(bdir / "eastbay_view4_left_270deg_1797397787348.png", (90, 160, 170))
            os.utime(v2_1, (t_start + 2.0, t_start + 2.0))
            os.utime(v4_1, (t_start + 4.0, t_start + 4.0))
            os.utime(v2_2, (t_start + 8.0, t_start + 8.0))

            mt1, imgs1 = scan_agy_brain_activity(cid, t_start, brain_root=broot)
            self.assertGreater(mt1, t_start + 7.0)
            self.assertEqual(len(imgs1), 3)

            # 3) recover_agy_brain_images picks newest version per logical view (v2 for view2, v1 for view4)
            proj = root / "proj"
            proj.mkdir(parents=True, exist_ok=True)
            rescued = recover_agy_brain_images(cid, proj, t_start, brain_root=broot)
            self.assertEqual(len(rescued), 2)
            names = sorted(p.name for p in rescued)
            self.assertEqual(names, ["eastbay_view2_right_90deg.png", "eastbay_view4_left_270deg.png"])
            self.assertTrue(all(p.is_file() for p in rescued))

    def test_15_concept_art_single_pass_and_user_review_rules(self) -> None:
        from gas.agent.domain_workflows import build_domain_stage_plan, build_stage_execution_footer

        dom = {"domain": "map_level", "subTrack": ""}
        stages = build_domain_stage_plan(
            dom,
            "给这个板块的效果图出其他3个视角的效果图",
            has_reference=True,
            wants_concept_art=True,
            wants_angle_expand=True,
        )
        s0 = next((s for s in stages if s.get("id") == "stage_0_concept"), None)
        self.assertIsNotNone(s0)
        self.assertIn("STRICT: Call generate_image ONCE only", s0["focus"])
        self.assertIn("用户", s0["focus"])

        footer = build_stage_execution_footer(dom, s0)
        self.assertIn("STRICT: Call generate_image ONCE only", footer)
        self.assertIn("用户", footer)

    def test_16_full_checkup_fixes_and_token_speed_optimizations(self) -> None:
        import math
        import sys
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        import gas.app as gas_app
        from gas.agent.models import _resolve_agy_model_and_effort
        from gas.agent.workflow import is_quick_qa_task, resolve_execution_speed
        from gas.engines.live_tuning import patch_luau_config_param
        from gas.engines.spatial_studio import _parse_console_diagnostics
        from gas.engines.updater import _determine_apply_mode

        # 1) Quick Q&A fast lane routes read-only questions cleanly without grabbing build tasks
        self.assertTrue(is_quick_qa_task("为什么我的脚本报错了？"))
        sp_qa = resolve_execution_speed("auto", "为什么我的脚本报错了？", mode="agent")
        self.assertTrue(sp_qa["quickQa"])
        self.assertEqual(sp_qa["resolved"], "fast")

        self.assertFalse(is_quick_qa_task("制作一把中世纪宝剑"))
        self.assertFalse(is_quick_qa_task("给这个板块的效果图出其他3个视角的效果图"))

        # 2) agy resolution preserves explicit suffix/effort on all lanes and rejects conflicting suffix vs effort
        self.assertEqual(
            _resolve_agy_model_and_effort("gemini-4-neon-high", "high", micro_fast=True),
            ("gemini-4-neon-high", ""),
        )
        self.assertEqual(
            _resolve_agy_model_and_effort("gemini-4-neon-high", "high", micro_fast=False),
            ("gemini-4-neon-high", ""),
        )
        self.assertEqual(
            _resolve_agy_model_and_effort("gemini-4-neon-high", "", micro_fast=True),
            ("gemini-4-neon-high", ""),
        )
        with self.assertRaisesRegex(ValueError, "冲突"):
            _resolve_agy_model_and_effort("gemini-4-neon-high", "low", micro_fast=True)
        with self.assertRaisesRegex(ValueError, "冲突"):
            _resolve_agy_model_and_effort("gemini-4-neon-high", "low", micro_fast=False)

        # 3) Non-visual debug Q&A does not falsely attach unrelated canvas concept art
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            snap_img = _make_png(root / "eastbay_orbit_270_left.png", (70, 120, 180))
            db = _FakeDB(
                [
                    {
                        "id": "snap_eastbay",
                        "source": "concept_art",
                        "title": "eastbay_orbit_270_left.png",
                        "image_path": str(snap_img),
                        "meta": {},
                    }
                ]
            )
            disc = discover_reference_images(
                db=db,
                project_id="p1",
                project_root=root,
                user_text="为什么我的脚本报错了？",
                domain="debug_qa_opt",
            )
            self.assertEqual(disc["sourceTier"], "none")
            self.assertIsNone(disc["primaryPath"])

            # 4) /api/snapshots/{snapshot_id}/image returns 200 (was 404 before fix!)
            snaps_dir = root / "snapshots"
            snaps_dir.mkdir(parents=True, exist_ok=True)
            real_snap = _make_png(snaps_dir / "snap_live_ok.png", (30, 160, 120))
            fake_snap_rec = {"id": "snap_live_ok", "image_path": str(real_snap)}
            with patch.object(gas_app, "SNAPSHOTS_DIR", snaps_dir), patch(
                "gas.db.StudioDB.get_snapshot", return_value=fake_snap_rec
            ):
                client = TestClient(gas_app.create_app())
                r_ok = client.get("/api/snapshots/snap_live_ok/image")
                self.assertEqual(r_ok.status_code, 200)
                self.assertEqual(r_ok.headers.get("content-type"), "image/png")

            # 5) patch_luau_config_param rejects NaN / Inf instead of corrupting Luau source
            cfg_luau = root / "config.luau"
            cfg_luau.write_text("return {\n\tMoveSpeed = 16,\n}\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                patch_luau_config_param(root, "config.luau", 2, "MoveSpeed", float("nan"))
            with self.assertRaises(ValueError):
                patch_luau_config_param(root, "config.luau", 2, "MoveSpeed", math.inf)

        # 6) Frozen updater refuses to overwrite binary install with raw git source archive zip
        with patch.object(sys, "frozen", True, create=True):
            mode = _determine_apply_mode(
                "GameCraft-v1.0.6.zip",
                "https://gitcode.com/foo/bar/archive/refs/tags/v1.0.6.zip",
                is_source_archive=True,
            )
            self.assertEqual(mode, "browser")

        # 7) Console diagnostics does not false-positive on "0 errors" / "no errors"
        errs, warns, _tail = _parse_console_diagnostics({"output": "All unit tests passed: 0 errors, no errors found."})
        self.assertEqual(errs, [])
        self.assertEqual(warns, [])

    def test_17_colloquial_routing_zero_hit_fallback_and_full_code_coverage(self) -> None:
        from gas.agent.domain_workflows import select_turn_subtopic_skills

        # 1) Colloquial character + weapon prompt routes to character_outfit and mounts humanoid + weapons skills
        prompt_char = "帮我做一个赛博朋克女角色和一把能量刀"
        dom_char = classify_workflow_domain(prompt_char)
        self.assertEqual(dom_char["domain"], "character_outfit")
        self.assertEqual(dom_char["subTrack"], "humanoid_outfit")
        picked_char = select_turn_subtopic_skills(dom_char["domain"], dom_char["subTrack"], prompt_char, max_total=3)
        keys_char = [f"{cluster}:{s['id']}" for cluster, items in picked_char.items() for s in items]
        self.assertIn("modeling:humanoid_characters_outfits", keys_char)
        self.assertIn("modeling:weapons_gear", keys_char)

        # 2) Pure 3-topic audio prompt mounts 3 audio skills without 0-hit gameplay fallback hijacking a slot
        prompt_audio = "搭建游戏音频总线、战斗打击分层音效和室内外低通遮挡混响"
        dom_audio = classify_workflow_domain(prompt_audio)
        picked_audio = select_turn_subtopic_skills(dom_audio["domain"], dom_audio["subTrack"], prompt_audio, max_total=3)
        keys_audio = [f"{cluster}:{s['id']}" for cluster, items in picked_audio.items() for s in items]
        self.assertEqual(len(keys_audio), 3)
        self.assertTrue(all(k.startswith("audio:") for k in keys_audio), keys_audio)
        self.assertNotIn("gameplay:multiplayer_server_authority_anticheat", keys_audio)

        # 3) All 51 sub-topic skills across all 7 clusters contain runnable code fences
        knowledge_root = BACKEND_ROOT.parent / "knowledge"
        clusters = ("modeling", "level_design", "lighting_atmosphere", "gameplay", "animation_vfx", "ui_hud", "audio")
        skill_files = []
        missing_code = []
        for c in clusters:
            for md in sorted((knowledge_root / c).glob("*.md")):
                skill_files.append(md)
                text = md.read_text(encoding="utf-8")
                if "```" not in text:
                    missing_code.append(f"{c}/{md.name}")
        self.assertEqual(len(skill_files), 51)
        self.assertEqual(missing_code, [])


if __name__ == "__main__":
    unittest.main()
