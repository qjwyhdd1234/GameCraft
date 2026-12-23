"""Regression tests for GameCraft 0.10.5 independent audit P0 + P1 fixes."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from backend.gas.agent import editor_tasks
from backend.gas.app import create_app
from backend.gas.config import ConfigStore
from backend.gas.db import StudioDB
from backend.gas.engines.asset_vfx_workbench import (
    AssetWorkbenchManager,
    VfxWorkbenchManager,
    _normalize_vfx_layers_input,
)
from backend.gas.engines.intent_resolution import extract_constraints, resolve_intent
from backend.gas.engines.map_editor import MapEditorEngine, _terrain_op_region
from backend.tests.test_modeling_roundtrip_and_workbench_routes import _FakeStudioRoundtripBridge
from backend.tests.test_runtime_audit_fixes import _MockStudioBridge


class TestAudit0105IntentAndIsolation(unittest.IsolatedAsyncioTestCase):
    def test_intent_constraints_negation_and_self_conflict(self) -> None:
        # 1. Forbid-block & unchanged patterns
        c_block = [c["target"] for c in extract_constraints("不要挡住村口，做一片森林")]
        self.assertIn("村口", c_block)

        c_unchanged = [c["target"] for c in extract_constraints("把树冠改白，树干不变")]
        self.assertIn("树干", c_unchanged)

        # 2. Same-sentence self-conflict
        r_conflict = resolve_intent("不要动房子，把房子改成红色")
        self.assertEqual(r_conflict["strategy"], "confirm_constraint_conflict")
        self.assertGreaterEqual(len(r_conflict["constraintConflicts"]), 1)

        # 3. Bulk destructive expansion
        for q in ("删除之前做的所有建筑", "把这些建筑全部删掉", "把之前那个项目全部换掉"):
            r = resolve_intent(q)
            self.assertEqual(r["strategy"], "confirm_high_risk", q)

        # 4. Negated high-risk preview-only queries must NOT trigger confirm_high_risk
        for q in ("先不要写回实机，只看预览", "别清空场景，先给我看看"):
            r = resolve_intent(q)
            self.assertEqual(r["strategy"], "execute_local_preview", q)

        # 5. Closed workbench must ignore stale selectedPart; dict selectedPart must extract name
        r_open = resolve_intent("把这个调大一点", workbench_ctx={"activeEditor": "workbench", "selectedPart": {"name": "Canopy"}})
        self.assertEqual(r_open["strategy"], "execute_with_checkpoint")
        self.assertEqual(r_open["selectedPart"], "Canopy")

        r_closed = resolve_intent("把这个调大一点", workbench_ctx={"open": False, "activeEditor": "map", "selectedPart": {"name": "Canopy"}})
        self.assertEqual(r_closed["strategy"], "clarify_target")
        self.assertEqual(r_closed["selectedPart"], "")

    async def test_editor_tasks_entry_gate_and_bilingual_constraint_validator(self) -> None:
        from unittest.mock import patch
        from backend.gas.agent.orchestrator import AgentOrchestrator
        from backend.gas.agent.runtime.providers import Provider

        orch = AsyncMock()
        orch.plan_editor_task.return_value = json.dumps({
            "edits": [{"index": 0, "name": "Trunk", "color": "#ffffff"}]
        })
        control = AsyncMock()
        snap = {
            "session": "s1",
            "project": "p1",
            "editor": "workbench",
            "title": "Tree",
            "revision": "rev1",
            "selectedPartName": "",
            "parts": [
                {"name": "Trunk", "shape": "cylinder", "pos": [0, 1, 0], "size": [1, 2, 1], "color": "#333333"},
                {"name": "Canopy", "shape": "ball", "pos": [0, 3, 0], "size": [3, 3, 3], "color": "#228833"},
            ],
        }
        # 1) Legacy edit_stage entrypoint must remain disabled with zero side effects
        with self.assertRaisesRegex(RuntimeError, "旧执行入口已停用"):
            await editor_tasks.edit_stage(orch, control, dict(snap), "把这个调大一点", lambda: ["p1", "s1"], progress=AsyncMock(), steering={"notes": []}, map_editor=None)
        self.assertEqual(orch.plan_editor_task.await_count, 0)
        self.assertEqual(control.dispatch_command.await_count, 0)

        # 2) Bilingual constraint validator still intercepts Trunk edits directly
        bilingual = extract_constraints("树冠改白，不要动树干")
        direct_err = editor_tasks._validate_workbench_constraints_before_apply(
            snap["parts"],
            [{"name": "Trunk", "shape": "cylinder", "pos": [0, 1, 0], "size": [1, 2, 1], "color": "#ffffff"}, snap["parts"][1]],
            bilingual,
        )
        self.assertIsNotNone(direct_err)
        self.assertIn("Trunk", direct_err or "")

        # 3) Current AgentOrchestrator.run_turn path enforces bilingual preserve constraint before stage_apply
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            root = data / "proj"
            root.mkdir()
            cfg = ConfigStore(data / "config.json")
            cfg.save({
                "activeProjectId": "p1",
                "projects": [{"id": "p1", "name": "P1", "root": str(root), "kind": "roblox"}],
                "engine": {"provider": "openai_compat", "model": "gpt-test", "effort": "high"},
            })
            db = StudioDB(data / "db.sqlite")
            db.create_session("p1")
            sid = db.list_sessions("p1")[0]["id"]
            live_snap = {**copy.deepcopy(snap), "ok": True, "session": sid}
            ctrl = AsyncMock()
            ctrl.dispatch_command = AsyncMock(return_value={"ok": True, "result": live_snap})
            agent = AgentOrchestrator(cfg, db, AsyncMock())
            agent.control_plane = ctrl
            bad_plan = json.dumps({
                "kind": "call",
                "tool": "stage.edit",
                "args": {"editor": "workbench", "baseRevision": "rev1", "edits": [{"index": 0, "name": "Trunk", "color": "#ffffff"}]},
                "final": True,
            })
            with patch.object(Provider, "ask", new=AsyncMock(side_effect=[{"text": bad_plan}, {"text": json.dumps({"kind": "finish", "message": "已拦截"})}])):
                # Batch 4 (N04): object protection is enforced via explicit typed locked_part_paths, not user_text regex.
                res = await agent.run_turn(
                    session_id=sid,
                    user_text="树冠改白，不要动树干",
                    model_context=live_snap,
                    locked_part_paths=["Trunk"],
                    allow_studio=False,
                )
            self.assertFalse(res["mutated"])
            applied = [c for c in ctrl.dispatch_command.await_args_list if c.args and c.args[0] == "agent.stage_apply"]
            self.assertEqual(applied, [])
            tool_events = res["assistantMessage"]["tool_events"]
            self.assertTrue(any(not ev["ok"] and "Trunk" in ev.get("summary", "") for ev in tool_events))

    def test_cross_project_checkpoint_restore_and_chat_hard_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            qa_dir = root / "qa_proj"
            other_dir = root / "other_proj"
            backup_dir = root / "qa_backup"
            qa_dir.mkdir()
            other_dir.mkdir()
            backup_dir.mkdir()
            (qa_dir / "example.txt").write_text("QA later", encoding="utf-8")
            (other_dir / "example.txt").write_text("Other later", encoding="utf-8")
            (backup_dir / "files").mkdir(parents=True, exist_ok=True)
            (backup_dir / "files" / "example.txt").write_text("QA initial", encoding="utf-8")

            cfg = ConfigStore(root / "config.json")
            db = StudioDB(root / "studio.sqlite3")
            cfg.add_project(str(qa_dir), "QA", "roblox")
            cfg.add_project(str(other_dir), "Other", "roblox")
            projs = {p["name"]: p["id"] for p in cfg.load()["projects"]}
            qa_pid = projs["QA"]
            other_pid = projs["Other"]
            sid = db.create_session(qa_pid, provider="openai_chat")["id"]
            cp = db.create_checkpoint(
                checkpoint_id="cp_audit_qa",
                project_id=qa_pid,
                session_id=sid,
                label="fixture",
                backup_dir=str(backup_dir),
                meta={"projectRoot": str(qa_dir)},
            )

            app = create_app(config_store=cfg, db=db)
            client = TestClient(app)

            # Cross-project restore MUST return 409 and leave Other untouched
            res_cross = client.post(f"/api/checkpoints/{cp['id']}/restore", json={"project_id": other_pid, "restore_place": False})
            self.assertEqual(res_cross.status_code, 409)
            self.assertEqual((other_dir / "example.txt").read_text(encoding="utf-8"), "Other later")

            # Same-project restore succeeds
            res_same = client.post(f"/api/checkpoints/{cp['id']}/restore", json={"project_id": qa_pid, "restore_place": False})
            self.assertEqual(res_same.status_code, 200)
            self.assertEqual((qa_dir / "example.txt").read_text(encoding="utf-8"), "QA initial")

            # Cross-project workbench context must not leak
            client.post("/api/workbench/context", json={"project": other_pid, "open": True, "activeEditor": "workbench", "selectedPart": {"name": "Roof"}})
            r_intent = client.post("/api/intent/resolve", json={"projectId": qa_pid, "message": "把这个调大一点"}).json()["resolution"]
            self.assertEqual(r_intent["strategy"], "clarify_target")
            self.assertEqual(r_intent["selectedPart"], "")

            # Batch 4 (N02): /api/chat/turn no longer pre-blocks text with resolve_intent(); it passes verbatim to run_turn.
            r_gate = client.post("/api/chat/turn", json={"session_id": sid, "message": "清空整个场景"}).json()
            self.assertFalse(r_gate.get("gated", False))
            self.assertEqual(r_gate.get("mutated", False), False)


class TestAudit0105TerrainModelAndVfx(unittest.IsolatedAsyncioTestCase):
    async def test_terrain_snapshot_precondition_uncertain_and_overlap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for case in ("snapshot_error", "empty_rle", "large", "apply_response_lost", "same_region_twice"):
                bridge = AsyncMock()
                bridge.list_studios.return_value = [{"id": "demo", "mode": "Edit"}]
                mgr = MapEditorEngine(root / case)
                calls: list[str] = []

                async def capture(script: str, **kwargs):
                    if "WriteVoxels" in script:
                        calls.append("restore")
                        return {"ok": True, "restored": True}
                    if "ReadVoxels" in script:
                        calls.append("snapshot")
                        if case == "snapshot_error":
                            return {"ok": False, "error": "no snapshot"}
                        low, high, vol = _terrain_op_region({"op": "raise", "center": [0, 0, 0], "radius": 18, "height": 6})
                        sz = [max(1, (high[i] - low[i]) // 4) for i in range(3)]
                        return {"ok": True, "min": low, "max": high, "size": sz, "resolution": 4, "palette": ["Air"], "runs": [] if case == "empty_rle" else [[1, 0, vol]]}
                    calls.append("sculpt")
                    if case == "apply_response_lost":
                        return {"ok": False, "error": "timeout"}
                    return {"ok": True}

                bridge.execute_luau.side_effect = capture
                res = await mgr.sculpt_terrain(bridge, radius=200 if case == "large" else 18, height=6)
                if case == "same_region_twice":
                    self.assertTrue(res["ok"])
                    await mgr.sculpt_terrain(bridge, radius=18, height=6)
                    undo = await mgr.undo_terrain_op(bridge, res["terrainOp"]["opId"])
                    self.assertFalse(undo["ok"])
                    self.assertEqual(undo["error"], "overlap_conflict")
                else:
                    self.assertFalse(res["ok"], case)
                    self.assertFalse(res["terrainOp"]["reversible"], case)
                    if case != "apply_response_lost":
                        self.assertNotIn("sculpt", calls, case)
                    undo = await mgr.undo_terrain_op(bridge, res["terrainOp"]["opId"])
                    self.assertFalse(undo["ok"], case)
                    self.assertFalse(undo.get("studioApplied"), case)

    async def test_model_unlisted_sibling_protection_and_vfx_strict_readback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            studio = _FakeStudioRoundtripBridge()
            mgr = AssetWorkbenchManager(root / "wb")
            model = studio.models["lamp_center"]
            orig = copy.deepcopy(model["parts"])
            orig[2]["color"] = "#ffffff"
            model["parts"].append(dict(model["parts"][0], name="UserPart"))
            res = await mgr.apply_stage_parts_in_place(studio, target_object_id="lamp_center", target_path=model["path"], parts=orig, sockets=model["sockets"])
            self.assertFalse(res["ok"])
            self.assertTrue(any(p["name"] == "UserPart" for p in model["parts"]))

            # VFX intensity preserved + strict readback rejects missing/mismatched params
            layers = {"core": {"color": "#1234ab", "intensity": 1.8}, "sparks": {"rate": 64}, "smoke": {"opacity": 0.2}}
            norm = _normalize_vfx_layers_input(layers)
            self.assertEqual(norm[0]["params"]["intensity"], 1.8)

            vfx = VfxWorkbenchManager(root / "vfx")
            for mounted in (
                [{"layerId": "layer_core", "color": "#1234ab"}, {"layerId": "layer_sparks", "rate": 64}, {"layerId": "layer_smoke", "opacity": 0.95}],
                [{"layerId": "layer_core"}, {"layerId": "layer_sparks"}, {"layerId": "layer_smoke"}],
            ):
                ack = {"ok": True, "targetObjectId": "lamp", "socketName": "lantern_flame", "vfxId": "wind_lantern_flame", "mountedLayers": mounted}
                bridge = _MockStudioBridge({"ok": True, "output": "@@GAS_JSON@@" + json.dumps(ack) + "@@END_GAS_JSON@@"})
                r = await vfx.attach_vfx_to_socket(bridge, vfx_id="wind_lantern_flame", target_object_id="lamp", layers=layers)
                self.assertFalse(r["ok"])
                self.assertEqual(r["error"], "mount_readback_mismatch")
