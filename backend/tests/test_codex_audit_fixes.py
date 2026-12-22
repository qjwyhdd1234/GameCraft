from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gas.agent.domain_workflows import (
    build_domain_workflow_prompt,
    classify_workflow_domain,
    select_turn_subtopic_skills,
)
from gas.agent.editor_tasks import edit_stage, read_stage
from gas.agent.model_strength import (
    record_turn_outcome_to_ledger,
    resolve_model_strength_profile,
)
from gas.engines.asset_vfx_workbench import (
    AssetWorkbenchManager,
    _stage_parts_command,
    build_studio_mesh_snapshot_luau,
)
from gas.engines.scene_transaction import resolve_scene_target
from gas.engines.voice_adapter import VoiceAdapterEngine


class TestP01SelfEvolutionAndAutoPromote(unittest.TestCase):
    def test_auto_promote_paused_but_safety_downgrade_active(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            good_dir = Path(tmp) / "good"
            for _ in range(8):
                record_turn_outcome_to_ledger(
                    model_name="qwen3-coder",
                    domain="gameplay_system",
                    strategy="balanced_scaffold",
                    first_pass=True,
                    final_pass=True,
                    rework_count=0,
                    duration_sec=10.0,
                    ledger_dir=good_dir,
                )
            paused = resolve_model_strength_profile(
                "qwen3-coder",
                "gameplay_system",
                ledger_dir=good_dir,
                allow_auto_promote=False,
            )
            self.assertEqual(paused["tier"], "S3")
            promoted = resolve_model_strength_profile(
                "qwen3-coder",
                "gameplay_system",
                ledger_dir=good_dir,
                allow_auto_promote=True,
            )
            self.assertIn(promoted["tier"], ("S4", "S5_PLUS"))

            bad_dir = Path(tmp) / "bad"
            for _ in range(4):
                record_turn_outcome_to_ledger(
                    model_name="claude-opus-4-6",
                    domain="gameplay_system",
                    strategy="minimal_autonomy",
                    first_pass=False,
                    final_pass=False,
                    rework_count=2,
                    duration_sec=30.0,
                    ledger_dir=bad_dir,
                )
            downgraded = resolve_model_strength_profile(
                "claude-opus-4-6",
                "gameplay_system",
                ledger_dir=bad_dir,
                allow_auto_promote=False,
            )
            self.assertNotEqual(downgraded["tier"], "S5_PLUS")


class TestP02TargetBindingAndMiddleSelector(unittest.TestCase):
    def _make_lamps(self, count: int) -> list[dict]:
        return [
            {
                "objectId": f"lamp_{i}",
                "name": f"BarLamp_{i}",
                "path": f"Workspace.Bar.BarLamp_{i}",
                "className": "Model",
                "pos": [float(i * 4), 3.0, 0.0],
                "viewport": [0.1 + 0.15 * i, 0.5, True],
                "light": {"path": f"Workspace.Bar.BarLamp_{i}.Bulb.PointLight", "brightness": 1.0},
            }
            for i in range(1, count + 1)
        ]

    def test_middle_selector_odd_picks_exact_median(self) -> None:
        res5 = resolve_scene_target(self._make_lamps(5), "中间那盏灯")
        self.assertTrue(res5["ok"])
        self.assertEqual(res5["matchedBy"], "spatialMiddle")
        self.assertEqual(res5["target"]["name"], "BarLamp_3")

        res3 = resolve_scene_target(self._make_lamps(3), "正中那盏灯")
        self.assertTrue(res3["ok"])
        self.assertEqual(res3["target"]["name"], "BarLamp_2")

    def test_middle_selector_even_or_small_is_ambiguous(self) -> None:
        res4 = resolve_scene_target(self._make_lamps(4), "中间那盏灯")
        self.assertFalse(res4["ok"])
        self.assertTrue(res4["ambiguous"])

        res2 = resolve_scene_target(self._make_lamps(2), "middle lamp")
        self.assertFalse(res2["ok"])
        self.assertTrue(res2["ambiguous"])

    def test_transfer_only_verbs_do_not_trigger_wants_edit(self) -> None:
        from backend.gas.engines.voice_navigation import match_navigation

        # Voice no longer classifies modeling edit verbs directly; raw utterances forward to backend Agent.
        self.assertFalse(hasattr(VoiceAdapterEngine, "_instruction_wants_modeling_edit"))
        for phrase in (
            "把地图里这盏灯拉到建模编辑器",
            "把这棵树放到模型编辑器里",
            "把当前选中对象导入建模编辑器",
            "把地图里这盏灯拉到建模编辑器，顺便把灯罩调亮",
            "把这棵树放到模型编辑器然后把树干拉高",
        ):
            self.assertIsNone(match_navigation(phrase), phrase)

    def test_read_stage_blocks_loading_failed_and_truncated(self) -> None:
        async def _run() -> None:
            ctrl = MagicMock()
            ctrl.dispatch_command = AsyncMock(
                return_value={"ok": True, "result": {"ok": False, "loading": True, "error": "loading"}}
            )
            with self.assertRaises(ValueError):
                await read_stage(ctrl, ["p1", "s1"], "workbench")

            ctrl.dispatch_command = AsyncMock(
                return_value={
                    "ok": True,
                    "result": {
                        "ok": True,
                        "project": "p1",
                        "session": "s1",
                        "revision": "rev1",
                        "editor": "workbench",
                        "truncated": True,
                        "parts": [{"name": "P1", "size": [1, 1, 1], "pos": [0, 0, 0]}],
                    },
                }
            )
            with self.assertRaises(ValueError):
                await read_stage(ctrl, ["p1", "s1"], "workbench")

        asyncio.run(_run())

    def test_edit_stage_rejects_mismatched_target_receipt(self) -> None:
        async def _run() -> None:
            orch = MagicMock()
            orch.plan_editor_task = AsyncMock(
                return_value=json.dumps({"steps": [{"edits": [{"index": 0, "name": "Shade", "color": "#ffaa00"}]}]})
            )
            ctrl = MagicMock()
            ctrl.dispatch_command = AsyncMock(
                return_value={
                    "ok": True,
                    "result": {
                        "ok": True,
                        "project": "p1",
                        "session": "s1",
                        "editor": "workbench",
                        "revision": "rev2",
                        "targetObjectId": "obj_B_wrong",
                        "targetPath": "Workspace.LampB",
                        "parts": [
                            {
                                "name": "Shade",
                                "shape": "block",
                                "pos": [0, 0, 0],
                                "rot": [0, 0, 0],
                                "size": [1, 1, 1],
                                "color": "#ffaa00",
                                "transparency": 0,
                            }
                        ],
                    },
                }
            )
            snapshot = {
                "ok": True,
                "project": "p1",
                "session": "s1",
                "editor": "workbench",
                "revision": "rev1",
                "title": "LampA",
                "targetObjectId": "obj_A_locked",
                "targetPath": "Workspace.LampA",
                "parts": [
                    {
                        "name": "Shade",
                        "shape": "block",
                        "pos": [0, 0, 0],
                        "rot": [0, 0, 0],
                        "size": [1, 1, 1],
                        "color": "#ffffff",
                        "transparency": 0,
                    }
                ],
            }
            # 1) Legacy edit_stage entrypoint must remain disabled with zero dispatches
            with self.assertRaisesRegex(RuntimeError, "旧执行入口已停用"):
                await edit_stage(
                    orch,
                    ctrl,
                    snapshot,
                    "把灯罩改成暖色",
                    lambda: ["p1", "s1"],
                    progress=AsyncMock(),
                    steering={"notes": []},
                    map_editor=None,
                )
            self.assertEqual(ctrl.dispatch_command.await_count, 0)

            # 2) Current AgentOrchestrator.run_turn path rejects mismatched targetObjectId/targetPath readback
            from pathlib import Path
            from unittest.mock import patch
            from backend.gas.agent.orchestrator import AgentOrchestrator
            from backend.gas.agent.runtime.providers import Provider
            from backend.gas.config import ConfigStore
            from backend.gas.db import StudioDB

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
                sid = db.create_session("p1")["id"]
                live_snap = {**snapshot, "session": sid}
                bad_receipt = {
                    **live_snap,
                    "revision": "rev2",
                    "targetObjectId": "obj_B_wrong",
                    "targetPath": "Workspace.LampB",
                    "parts": [
                        {
                            "name": "Shade",
                            "shape": "block",
                            "pos": [0, 0, 0],
                            "rot": [0, 0, 0],
                            "size": [1, 1, 1],
                            "color": "#ffaa00",
                            "transparency": 0,
                        }
                    ],
                }
                rt_ctrl = MagicMock()

                async def _dispatch(cmd, payload=None, **_kwargs):
                    if cmd == "agent.stage_apply":
                        return {"ok": True, "result": bad_receipt}
                    return {"ok": True, "result": live_snap}

                rt_ctrl.dispatch_command = AsyncMock(side_effect=_dispatch)
                agent = AgentOrchestrator(cfg, db, MagicMock())
                agent.control_plane = rt_ctrl
                decision = json.dumps({
                    "kind": "call",
                    "tool": "stage.edit",
                    "args": {"editor": "workbench", "baseRevision": "rev1", "edits": [{"index": 0, "name": "Shade", "color": "#ffaa00"}]},
                    "final": True,
                })
                with patch.object(Provider, "ask", new=AsyncMock(return_value={"text": decision})):
                    res = await agent.run_turn(session_id=sid, user_text="把灯罩改成暖色", model_context=live_snap, allow_studio=False)
                self.assertEqual(res["status"], "unknown")
                self.assertFalse(res["ok"])
                self.assertFalse(res["operationReceipt"]["undoToken"])

        asyncio.run(_run())


class TestP03SnapshotTruncationAndRollbackBinding(unittest.TestCase):
    def test_luau_scripts_enforce_truncation_and_strict_oid(self) -> None:
        snap_luau = build_studio_mesh_snapshot_luau(object_id="gc_obj_123")
        self.assertIn("totalPartCount", snap_luau)
        self.assertIn("truncated", snap_luau)
        self.assertIn("hasDuplicateNames", snap_luau)
        self.assertIn("object_id_not_found", snap_luau)

        apply_luau = _stage_parts_command({"objectId": "gc_obj_123", "path": "Workspace.Lamp", "parts": []})
        self.assertIn("object_id_not_found", apply_luau)
        self.assertIn("part_count_exceeds_limit", apply_luau)
        self.assertIn("duplicate_part_names_unsupported", apply_luau)

    def test_apply_rejects_over_64_and_duplicate_names(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                wb = AssetWorkbenchManager(Path(tmp))
                bridge = MagicMock()
                too_many = [{"name": f"P{i}", "size": [1, 1, 1]} for i in range(65)]
                res_many = await wb.apply_stage_parts_in_place(bridge, target_object_id="oid1", parts=too_many)
                self.assertFalse(res_many["ok"])
                self.assertIn("64", res_many["error"])

                dup_parts = [{"name": "Leg", "size": [1, 1, 1]}, {"name": "Leg", "size": [1, 1, 1]}]
                res_dup = await wb.apply_stage_parts_in_place(bridge, target_object_id="oid1", parts=dup_parts)
                self.assertFalse(res_dup["ok"])
                self.assertIn("同名", res_dup["error"])

        asyncio.run(_run())

    def test_rollback_enforces_target_binding(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                wb = AssetWorkbenchManager(Path(tmp))
                wb._state["replacements"] = [
                    {
                        "replacementId": "rep_A",
                        "kind": "stage_parts",
                        "targetObjectId": "obj_A",
                        "targetPath": "Workspace.A",
                        "targetObjectIds": ["obj_A"],
                        "studioId": "sid1",
                        "previous": {"pivot": [0] * 12, "parts": [], "sockets": []},
                        "after": {"pivot": [0] * 12, "parts": [], "sockets": []},
                        "rolledBack": False,
                    }
                ]
                bridge = MagicMock()
                res_none = await wb.rollback_replacement(bridge, target_object_id="obj_B")
                self.assertFalse(res_none["ok"])
                self.assertEqual(res_none["error"], "no_rollback_target")

                res_mismatch = await wb.rollback_replacement(
                    bridge, replacement_id="rep_A", target_object_id="obj_B"
                )
                self.assertFalse(res_mismatch["ok"])
                self.assertEqual(res_mismatch["error"], "rollback_target_mismatch")

        asyncio.run(_run())


class TestRoutingNegationAndSfxPrecision(unittest.TestCase):
    def test_negated_clauses_do_not_trigger_excluded_domains(self) -> None:
        res = classify_workflow_domain("只做大厅UI HUD布局，不要特效，也别做动画和音效")
        self.assertEqual(res["domain"], "ui_hud")
        prompt = build_domain_workflow_prompt(res, user_text="只做大厅UI HUD布局，不要特效，也别做动画和音效")
        self.assertNotIn("audio_camera_feel_experience", prompt)

    def test_combat_layered_sfx_matches_foley_skill(self) -> None:
        selected = select_turn_subtopic_skills("gameplay_system", "", "给武器做战斗打击的三层分层音效，避免重复疲劳")
        audio_ids = [s["id"] for s in selected.get("audio", [])]
        self.assertIn("combat_foley_sfx_layering_variation", audio_ids)


if __name__ == "__main__":
    unittest.main()
