"""Regression tests for GameCraft Dual-Speed Workflow Engine (all 5 core mechanisms)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import subprocess
import tempfile
import unittest

from fastapi.testclient import TestClient

from gas.engines.ai_native import (
    _extract_tagged_json,
    build_ai_evidence_packet,
    build_scene_graph_luau,
    compile_scene_patch_luau,
    compute_visual_metrics_vs_reference,
)
from gas.engines.spatial_studio import _parse_console_diagnostics, build_isolate_angle_luau
from gas.agent.feature_builder import (
    archive_step_proof,
    build_steps_to_workflow_stages,
    decompose_feature_steps,
    get_next_resumable_step,
    update_build_step,
    upsert_feature_plan,
)
from gas.agent.workflow import (
    CheckpointManager,
    SteerBroker,
    _extract_critic_json,
    build_session_memory_prompt,
    build_stage_plan,
    evaluate_hard_finish_gate,
    infer_verification_contract,
    resolve_execution_speed,
    update_session_facts_and_compact,
)
from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB


class _FakeStudioBridge:
    def __init__(self, online: bool = False):
        self.online = online

    async def list_studios(self, poll_attempts: int = 1, poll_delay: float = 0.1):
        return [{"id": "s1", "name": "TestPlace"}] if self.online else []

    async def resolve_studio_id(self):
        return "s1", {"id": "s1"}

    async def call_raw(self, tool: str, args: dict, timeout: float = 10.0):
        return {"ok": True, "tool": tool}

    async def close(self):
        return None


class _FakeExecutor:
    def __init__(self):
        self.studio_touched = False
        self.code_touched_files: list[str] = []
        self.model_touched = False
        self.motion_verified = False
        self.gameplay_verified = False
        self.gameplay_passed: bool | None = None
        self.gameplay_errors: list[str] = []
        self.visual_verified = False
        self.latest_snapshot_payload = None
        self.latest_motion_result = None
        self.latest_gameplay_result = None
        self.latest_render_path = None


class WorkflowEngineTests(unittest.TestCase):
    def test_steer_broker_and_stop_detection(self):
        broker = SteerBroker()
        e1 = broker.push("s1", "把草地改成蓝绿色")
        e2 = broker.push("s1", "屋顶稍微加宽")
        self.assertTrue(broker.has_pending("s1"))
        self.assertEqual(len(broker.peek("s1")), 2)
        self.assertFalse(broker.is_stop_request([e1, e2]))

        drained = broker.drain("s1")
        self.assertEqual(len(drained), 2)
        self.assertFalse(broker.has_pending("s1"))
        prompt = broker.format_injection(drained)
        self.assertIn("蓝绿色", prompt)
        self.assertIn("屋顶", prompt)

        # Batch 4 (N06/N07): free text steer never triggers regex stop; explicit cancel control does.
        text_note = broker.push("s1", "先停")
        self.assertFalse(broker.is_stop_request([text_note]))
        stop_note = broker.push("s1", "先停", kind="cancel")
        self.assertTrue(broker.is_stop_request([stop_note]))

    def test_stage_planner_domains(self):
        map_stages = build_stage_plan("按效果图把主岛地图做出来", has_reference=True, legacy_keyword_routing=True)
        self.assertEqual(len(map_stages), 4)
        self.assertEqual(map_stages[0]["id"], "layout_atmosphere_terrain")
        self.assertEqual(map_stages[1]["id"], "causal_dressing")
        self.assertEqual(map_stages[2]["id"], "multiangle_color_polish")
        self.assertEqual(map_stages[-1]["id"], "playability_final_audit")

        gp_stages = build_stage_plan("实现背包 UI 与烹饪交互玩法系统", legacy_keyword_routing=True)
        self.assertEqual(len(gp_stages), 4)
        self.assertEqual(gp_stages[-1]["gateKind"], "gameplay")

        mdl_stages = build_stage_plan("用 Blender 建模一个带摆动动画的风车模型", has_reference=True, legacy_keyword_routing=True)
        self.assertEqual(len(mdl_stages), 3)
        self.assertEqual(mdl_stages[-1]["gateKind"], "motion")

    def test_auto_speed_smart_routing(self):
        # Simple narrow tweak -> fast
        r_tweak = resolve_execution_speed("auto", "把这个屋顶颜色稍微调亮一点", has_picks=True)
        self.assertEqual(r_tweak["resolved"], "fast")
        self.assertTrue(r_tweak["autoRouted"])

        # Explicit full build -> continuous
        r_full = resolve_execution_speed("auto", "按效果图把整张主岛地图完整做出来，一直做到验收通过", has_reference=True)
        self.assertEqual(r_full["resolved"], "continuous")
        self.assertTrue(r_full["autoRouted"])

        # Explicit fixed overrides
        self.assertEqual(resolve_execution_speed("fast", "重做整张地图")["resolved"], "fast")
        self.assertEqual(resolve_execution_speed("continuous", "微调颜色")["resolved"], "continuous")
        # Read-only Plan/Ask always fast
        self.assertEqual(resolve_execution_speed("continuous", "重做整张地图", mode="plan")["resolved"], "fast")

    def test_hard_finish_gate_contract_and_blocking(self):
        c_readonly = infer_verification_contract(
            "修改背包脚本",
            mode="plan",
            studio_touched=True,
            code_touched_files=["src/Bag.luau"],
            model_touched=False,
            has_picks=False,
        )
        self.assertEqual(c_readonly["required"], "none")

        c_gp = infer_verification_contract(
            "修复背包 UI 点击报错",
            mode="agent",
            studio_touched=True,
            code_touched_files=["src/StarterGui/Bag.client.luau"],
            model_touched=False,
            has_picks=False,
        )
        self.assertEqual(c_gp["required"], "gameplay")

        ex = _FakeExecutor()
        ex.gameplay_verified = True
        ex.gameplay_passed = False
        ex.gameplay_errors = ["Attempt to index nil with 'Backpack'"]

        verdict = asyncio.run(
            evaluate_hard_finish_gate(
                contract=c_gp,
                studio_bridge=_FakeStudioBridge(online=False),  # type: ignore[arg-type]
                project_id="p1",
                project_root=Path.cwd(),
                executor=ex,
                user_text="修复背包 UI 点击报错",
                picks=[],
                reference_camera=None,
            )
        )
        self.assertFalse(verdict["passed"])
        self.assertIn("Backpack", verdict["reworkPrompt"])

    def test_visual_critic_json_rubric(self):
        raw = """```json
        {
          "score": 8.0,
          "pass": true,
          "summary": "主体构图接近但风车悬空",
          "defects": [
            {"severity": "high", "area": "风车底座", "issue": "底座悬空 1.2 stud", "fix": "向下射线贴地"},
            {"severity": "medium", "area": "地面草色", "issue": "偏灰暗", "fix": "提高蓝绿饱和度"},
            {"severity": "low", "area": "远景", "issue": "雾效偏淡", "fix": "略增 Atmosphere Density"}
          ]
        }
        ```"""
        parsed = _extract_critic_json(raw)
        self.assertIsNotNone(parsed)
        # Even though score=8.0, a HIGH severity defect MUST fail the gate!
        self.assertFalse(parsed["pass"])
        self.assertEqual(len(parsed["defects"]), 3)

    def test_checkpoint_create_and_restore_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            proj.mkdir()
            subprocess.run(["git", "init"], cwd=proj, capture_output=True, check=True)
            subprocess.run(["git", "config", "user.email", "test@local"], cwd=proj, capture_output=True, check=True)
            subprocess.run(["git", "config", "user.name", "Tester"], cwd=proj, capture_output=True, check=True)
            f1 = proj / "main.luau"
            f1.write_text("print('v1')\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=proj, capture_output=True, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=proj, capture_output=True, check=True)

            # Dirty working tree edit v2 before checkpoint
            f1.write_text("print('v2-safe')\n", encoding="utf-8")
            db = StudioDB(root / "test.sqlite3")
            mgr = CheckpointManager(db, studio_bridge=_FakeStudioBridge(online=False))  # type: ignore[arg-type]
            cp = asyncio.run(
                mgr.create(project_id="p1", project_root=proj, session_id="s1", label="修改前存档", save_studio=False)
            )
            self.assertTrue(cp["git_stash_ref"])

            # Simulate bad edit v3
            f1.write_text("print('v3-broken')\n", encoding="utf-8")
            res = asyncio.run(mgr.restore(cp["id"], proj))
            self.assertTrue(res["ok"])
            self.assertEqual(f1.read_text(encoding="utf-8"), "print('v2-safe')\n")

    def test_memory_compaction_and_workflow_endpoints(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "game"
            proj.mkdir()
            (proj / "demo.luau").write_text("return true\n", encoding="utf-8")

            cfg_store = ConfigStore(root / "config.json")
            cfg_store.save(
                {
                    "activeProjectId": "demo",
                    "projects": [{"id": "demo", "name": "Demo", "root": str(proj), "kind": "roblox"}],
                    "engine": {"provider": "cli_agy", "model": "gemini-4-neon-high", "autoCaptureAfterEdit": False},
                    "ui": {"theme": "system", "splitRatio": 0.36},
                }
            )
            db = StudioDB(root / "studio.sqlite3")
            sess = db.create_session("demo", "长会话测试")
            for i in range(18):
                db.add_message(sess["id"], "user" if i % 2 == 0 else "assistant", f"第 {i+1} 条测试消息，保持主岛草地蓝绿色")

            mem = update_session_facts_and_compact(
                db,
                session_id=sess["id"],
                project_id="demo",
                code_touched_files=["demo.luau"],
                user_text="记住不要删主岛风车",
                compact_threshold=16,
            )
            self.assertTrue(mem["compactedNow"])
            self.assertIn("早期对话压缩摘要", mem["summary_md"])
            injected = build_session_memory_prompt(db, sess["id"])
            self.assertIn("demo.luau", injected)

            app = create_app(config_store=cfg_store, db=db, studio_bridge=_FakeStudioBridge(online=False))  # type: ignore[arg-type]
            with TestClient(app) as client:
                r_steer = client.post(f"/api/sessions/{sess['id']}/steer", json={"message": "改成黄昏光影"})
                self.assertEqual(r_steer.status_code, 200)
                self.assertEqual(r_steer.json()["pendingCount"], 1)

                r_cp = client.post("/api/checkpoints", json={"project_id": "demo", "session_id": sess["id"], "label": "API 测试点", "save_studio": False})
                self.assertEqual(r_cp.status_code, 200)

                r_wf = client.get(f"/api/sessions/{sess['id']}/workflow")
                self.assertEqual(r_wf.status_code, 200)
                body = r_wf.json()
                self.assertIsNotNone(body["memory"])
                self.assertEqual(len(body["pendingSteers"]), 1)
                self.assertGreaterEqual(len(body["checkpoints"]), 1)

                r_cmp = client.post(f"/api/sessions/{sess['id']}/compact")
                self.assertEqual(r_cmp.status_code, 200)
                self.assertTrue(r_cmp.json()["ok"])

    def test_feature_build_pipeline_persistence_resume_and_api(self):
        from gas.cli import build_parser

        # Verify CLI parser exposes `gamecraft build list|next|plan|step`
        cli_p = build_parser()
        parsed_cli = cli_p.parse_args(["build", "step", "feat-1", "--status", "done", "--note", "ok"])
        self.assertEqual(parsed_cli.cmd, "build")
        self.assertEqual(parsed_cli.build_cmd, "step")
        self.assertEqual(parsed_cli.status, "done")

        # Verify decomposition modes
        gp_steps = decompose_feature_steps("做一套宠物跟随与喂食系统")
        self.assertEqual(len(gp_steps), 4)
        self.assertEqual(gp_steps[-1]["verifyKind"], "gameplay")

        fx_steps = decompose_feature_steps("制作捕捉枪吸入粒子特效与手感")
        self.assertEqual(len(fx_steps), 3)
        self.assertEqual(fx_steps[-1]["verifyKind"], "motion")

        custom_steps = decompose_feature_steps("1. 制作商店数据表\n2. 制作购买弹窗 UI\n3. Playtest 联调验收")
        self.assertEqual(len(custom_steps), 3)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "game"
            proj.mkdir()

            # Seed existing completed Genex step to confirm zero history loss
            seed = upsert_feature_plan(
                proj,
                steps=[{"id": "legacy-done", "title": "已完成老阶段", "status": "done", "note": "保留"}],
                summary="老进度",
            )
            self.assertEqual(seed["stats"]["done"], 1)

            # Append new feature plan
            planned = upsert_feature_plan(
                proj,
                goal="实现家园种植系统",
                mode="append",
                legacy_keyword_decomposition=True,
            )
            self.assertEqual(planned["stats"]["done"], 1)
            self.assertEqual(planned["stats"]["total"], 5)

            # Next resumable skips done step
            nxt = get_next_resumable_step(proj)
            self.assertIsNotNone(nxt)
            self.assertNotEqual(nxt["id"], "legacy-done")

            # Proof archiving + step update
            fake_img = root / "snap.png"
            fake_img.write_bytes(b"PNGDATA")
            proof_rel = archive_step_proof(proj, nxt["id"], fake_img)
            self.assertTrue(proof_rel.startswith("docs/proof/build_"))
            self.assertTrue((proj / proof_rel).is_file())

            upd = update_build_step(proj, step_id=nxt["id"], status="done", note="实机验收通过", proof_path=proof_rel)
            self.assertEqual(upd["stats"]["done"], 2)
            self.assertEqual(upd["step"]["proofPath"], proof_rel)

            stages = build_steps_to_workflow_stages([nxt])
            self.assertEqual(stages[0]["buildStepId"], nxt["id"])

            # Verify FastAPI REST endpoints
            cfg_store = ConfigStore(root / "config.json")
            cfg_store.save(
                {
                    "activeProjectId": "demo",
                    "projects": [{"id": "demo", "name": "Demo", "root": str(proj), "kind": "roblox"}],
                    "engine": {"provider": "cli_agy", "model": "gemini-4-neon-high", "autoCaptureAfterEdit": False},
                    "ui": {"theme": "system", "splitRatio": 0.36},
                }
            )
            db = StudioDB(root / "studio.sqlite3")
            app = create_app(config_store=cfg_store, db=db, studio_bridge=_FakeStudioBridge(online=False))  # type: ignore[arg-type]
            with TestClient(app) as client:
                r_next = client.get("/api/builds/next?project_id=demo")
                self.assertEqual(r_next.status_code, 200)
                self.assertEqual(r_next.json()["stats"]["done"], 2)

                r_plan = client.post("/api/builds/plan", json={"project_id": "demo", "goal": "新增签到奖励功能"})
                self.assertEqual(r_plan.status_code, 200)
                added_id = r_plan.json()["addedSteps"][0]["id"]

                r_st = client.post("/api/builds/step", json={"project_id": "demo", "step_id": added_id, "status": "in_progress", "note": "开发中"})
                self.assertEqual(r_st.status_code, 200)
                self.assertEqual(r_st.json()["step"]["status"], "in_progress")

                r_del = client.delete(f"/api/builds/step/{added_id}?project_id=demo")
                self.assertEqual(r_del.status_code, 200)
                self.assertEqual(r_del.json()["removed"], 1)

    def test_ai_native_scene_graph_patch_metrics_and_evidence(self):
        from PIL import Image
        from gas.cli import build_parser

        # 1) CLI parser exposes scene-graph, scene-patch, evidence
        p = build_parser()
        a1 = p.parse_args(["scene-graph", "--radius", "200", "--grid", "5"])
        self.assertEqual(a1.cmd, "scene-graph")
        self.assertEqual(a1.grid, 5)
        a2 = p.parse_args(["scene-patch", "--spec", '{"ops": []}'])
        self.assertEqual(a2.cmd, "scene-patch")
        a3 = p.parse_args(["evidence"])
        self.assertEqual(a3.cmd, "evidence")

        # 2) Luau generators produce valid ChangeHistoryService & tagged output
        sg_luau = build_scene_graph_luau(focus_center=[10, 5, -20], focus_radius=240, max_objects=50, grid_n=5)
        self.assertIn("GAMECRAFT_SCENE_GRAPH:", sg_luau)
        self.assertIn("openZones", sg_luau)

        patch_luau = compile_scene_patch_luau(
            {
                "label": "草地分区散布测试",
                "lighting": {"clockTime": 14.5, "brightness": 2.4},
                "ops": [
                    {"op": "ground_align", "targetPath": "Workspace.Windmill"},
                    {
                        "op": "scatter_poisson",
                        "templatePaths": ["ServerStorage.ResourceTemplates.GrassClump"],
                        "center": [0, 0],
                        "radius": 50,
                        "count": 20,
                        "minSpacing": 5,
                        "colorTint": "#3ec9a7",
                    },
                ],
            }
        )
        self.assertIn("ChangeHistoryService:TryBeginRecording", patch_luau)
        self.assertIn("GAMECRAFT_SCENE_PATCH:", patch_luau)
        self.assertIn("scatter_poisson", patch_luau)

        # 3) Perceptual Lab Delta-E visual metrics vs reference
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ref_img = root / "ref.png"
            dark_img = root / "actual_dark.png"
            match_img = root / "actual_match.png"
            Image.new("RGB", (160, 90), (110, 210, 175)).save(ref_img)
            Image.new("RGB", (160, 90), (45, 50, 52)).save(dark_img)
            Image.new("RGB", (160, 90), (108, 208, 174)).save(match_img)

            m_bad = compute_visual_metrics_vs_reference(dark_img, ref_img)
            self.assertTrue(m_bad["ok"])
            self.assertTrue(m_bad["hasReference"])
            self.assertGreater(m_bad["delta"]["overallDeltaE"], 30.0)
            self.assertLess(m_bad["delta"]["luminanceDelta"], -30.0)
            self.assertGreaterEqual(len(m_bad["tuningHints"]), 2)

            m_good = compute_visual_metrics_vs_reference(match_img, ref_img)
            self.assertLess(m_good["delta"]["overallDeltaE"], 3.0)
            self.assertGreaterEqual(m_good["matchScore"], 9.5)

            # 4) Unified AI Evidence Packet
            pkt = asyncio.run(
                build_ai_evidence_packet(
                    None,
                    actual_image=dark_img,
                    reference_image=ref_img,
                    changed_files=["src/Grass.luau"],
                    console_errors=["Nil reference in HUD"],
                    run_studio_assertions=False,
                )
            )
            self.assertFalse(pkt["allClear"])
            self.assertIn("src/Grass.luau", pkt["changedFiles"])
            self.assertTrue(any("运行期报错" in x for x in pkt["actionableIssues"]))

    def test_audit_p0_regressions_fixed(self):
        # 1) _extract_tagged_json unwraps StudioMCP dict wrappers cleanly
        wrapped = {"output": 'some log\nGAMECRAFT_SCENE_GRAPH:{"ok": true, "occupiedCount": 4, "occupiedBoxes": []}'}
        parsed = _extract_tagged_json(wrapped, "GAMECRAFT_SCENE_GRAPH:")
        self.assertTrue(parsed.get("ok"))
        self.assertEqual(parsed.get("occupiedCount"), 4)

        # 2) _parse_console_diagnostics does NOT false-positive on empty console dicts
        errs, warns, lines = _parse_console_diagnostics({"output": "", "errors": []})
        self.assertEqual(errs, [])
        self.assertEqual(warns, [])

        # 3) Edit-mode motion orbit angle builds without KeyError
        ang_luau = build_isolate_angle_luau(
            {"key": "m_0", "label": "F1", "az": 28.0, "el": 18.0, "dist": 2.35, "fov": 44.0},
            [0.0, 8004.0, 0.0],
            6.0,
        )
        self.assertIn("CurrentCamera", ang_luau)

        # 4) ConfigStore reads UTF-8 BOM-prefixed config.json without wiping settings
        with tempfile.TemporaryDirectory() as td:
            cfg_p = Path(td) / "config.json"
            cfg_p.write_bytes(b'\xef\xbb\xbf{"activeProjectId": "bom-proj", "ui": {"theme": "light"}}')
            cs = ConfigStore(cfg_p)
            loaded = cs.load()
            self.assertEqual(loaded["activeProjectId"], "bom-proj")
            self.assertEqual(loaded["ui"]["theme"], "light")


if __name__ == "__main__":
    unittest.main()
