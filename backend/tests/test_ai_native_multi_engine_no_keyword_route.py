"""W1 AI-native regression: production paths must never use keyword routing for multi-engine writes."""

from __future__ import annotations

import ast
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from gas.agent import creator_workbench_tools as cwt
from gas.agent.tools import _classify_workbench_mutation
from gas.app import create_app
from gas.engines import multi_engine_adapter as mea


BACKEND_GAS_ROOT = Path(__file__).resolve().parents[1] / "gas"


class TestW1AiNativeMultiEngineNoKeywordRoute(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.router = mea.MultiEngineCommandRouter(self.data_dir)
        self.router.godot.reset_fixture()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def test_play_and_unknown_studio_modes_cannot_move_or_undo(self) -> None:
        bridge = AsyncMock()
        router = mea.MultiEngineCommandRouter(self.data_dir, roblox_bridge=bridge)
        for mode in ("Play", "Paused", None):
            bridge.list_studios.return_value = [{"id": "qa", "mode": mode}]
            for action in ("move", "undo"):
                result = await router.execute_structured_command(
                    engine_id="roblox", action=action, object_id="lamp", delta=[1, 0, 0],
                    expected_position=[0, 0, 0])
                self.assertFalse(result["ok"])
                self.assertEqual(result["error"], "studio_not_in_edit_mode")
        bridge.execute_luau.assert_not_awaited()
        bridge.execute_luau.return_value = {"ok": False, "error": "studio_not_in_edit_mode"}
        await router.roblox.set_position("lamp", [1, 0, 0], [0, 0, 0])
        script = bridge.execute_luau.await_args.args[0]
        self.assertLess(script.index(":IsEdit()"), script.index(":PivotTo("))

    async def test_01_production_tool_rejects_natural_language_with_zero_writes(self) -> None:
        before = self.router.godot.scene_path.read_text(encoding="utf-8")
        for args in [
            {"action": "execute_spoken", "engine": "godot", "utterance": "把中间那盏灯往右移2米"},
            {"action": "execute_spoken", "engine": "godot", "utterance": "move lamp right 2m"},
            {"action": "execute_spoken", "engine": "godot", "utterance": "delete lamp"},
            {"action": "move", "engine": "godot", "utterance": "把中间那盏灯往右移2米"},
        ]:
            res = await cwt.execute_creator_workbench_tool(
                "multi_engine_command",
                args,
                data_dir=self.data_dir,
            )
            self.assertFalse(res["ok"], f"expected rejection for {args}, got {res}")
            self.assertEqual(res.get("code") or res.get("error"), "AI_NATIVE_STRUCTURED_ONLY")
            self.assertNotIn("undoToken", res)
            self.assertNotIn("txId", res)
        self.assertEqual(self.router.godot.scene_path.read_text(encoding="utf-8"), before)

    async def test_02_tool_schema_and_classifier_exclude_execute_spoken(self) -> None:
        schema = next(t for t in cwt.CREATOR_WORKBENCH_TOOL_SCHEMAS if t["name"] == "multi_engine_command")
        self.assertNotIn("execute_spoken", schema["description"])
        self.assertNotIn("utterance", schema["parameters"].get("properties", {}))
        rejected = _classify_workbench_mutation(
            "multi_engine_command",
            "execute_spoken",
            {"action": "execute_spoken", "engine": "roblox", "utterance": "往右移2米"},
            {"ok": False, "error": "AI_NATIVE_STRUCTURED_ONLY"},
        )
        self.assertEqual(rejected["outcome"], "failed")
        self.assertFalse(rejected["studioAttempted"])
        self.assertFalse(rejected["studioConfirmed"])

        godot_move = _classify_workbench_mutation(
            "multi_engine_command",
            "move",
            {"action": "move", "engine": "godot", "objectId": "lamp_mid"},
            {"ok": True, "engine": "godot", "action": "move", "verified": True},
        )
        self.assertEqual(godot_move["outcome"], "offline_draft")
        self.assertFalse(godot_move["studioAttempted"])

        roblox_move = _classify_workbench_mutation(
            "multi_engine_command",
            "move",
            {"action": "move", "engine": "roblox", "objectId": "lamp_mid"},
            {"ok": True, "engine": "roblox", "action": "move", "verified": True},
        )
        self.assertEqual(roblox_move["outcome"], "confirmed_studio_mutation")
        self.assertTrue(roblox_move["studioConfirmed"])

    async def test_03_structured_move_verify_and_undo_work_even_if_parse_spoken_command_raises(self) -> None:
        with patch.object(mea, "parse_spoken_command", side_effect=AssertionError("keyword parser must not be called")):
            sel = await cwt.execute_creator_workbench_tool(
                "multi_engine_command",
                {"action": "select", "engine": "godot", "objectId": "lamp_mid", "sessionId": "s_struct"},
                data_dir=self.data_dir,
            )
            self.assertTrue(sel["ok"], sel)
            self.assertEqual(sel["selected"]["objectId"], "lamp_mid")
            self.assertEqual(sel["selected"]["pos"], [0.0, 0.0, 0.0])

            mv = await cwt.execute_creator_workbench_tool(
                "multi_engine_command",
                {
                    "action": "move",
                    "engine": "godot",
                    "objectId": "lamp_mid",
                    "delta": [2.0, 0.0, 0.0],
                    "expectedPosition": [0.0, 0.0, 0.0],
                    "sessionId": "s_struct",
                    "reason": "shift middle lamp east by 2 units",
                },
                data_dir=self.data_dir,
            )
            self.assertTrue(mv["ok"] and mv["verified"], mv)
            self.assertEqual(mv["beforePos"], [0.0, 0.0, 0.0])
            self.assertEqual(mv["afterPos"], [2.0, 0.0, 0.0])
            self.assertTrue(mv.get("txId"))

            ud = await cwt.execute_creator_workbench_tool(
                "multi_engine_command",
                {"action": "undo", "engine": "godot", "objectId": "lamp_mid", "sessionId": "s_struct"},
                data_dir=self.data_dir,
            )
            self.assertTrue(ud["ok"] and ud["verified"], ud)
            self.assertEqual(ud["restoredPos"], [0.0, 0.0, 0.0])

    async def test_04_missing_required_fields_performs_zero_writes(self) -> None:
        before = self.router.godot.scene_path.read_text(encoding="utf-8")
        for bad_args in [
            {"action": "move", "engine": "godot", "delta": [2, 0, 0], "expectedPosition": [0, 0, 0]},
            {"action": "move", "engine": "godot", "objectId": "lamp_mid", "expectedPosition": [0, 0, 0]},
            {"action": "move", "engine": "godot", "objectId": "lamp_mid", "delta": [2, 0, 0]},
            {"action": "move", "engine": "godot", "objectId": "lamp_mid", "delta": [2, 0], "expectedPosition": [0, 0, 0]},
            {"action": "select", "engine": "godot"},
        ]:
            res = await cwt.execute_creator_workbench_tool(
                "multi_engine_command",
                bad_args,
                data_dir=self.data_dir,
            )
            self.assertFalse(res["ok"], f"expected failure for {bad_args}, got {res}")
        self.assertEqual(self.router.godot.scene_path.read_text(encoding="utf-8"), before)

    async def test_05_rejects_duplicate_object_id_stale_position_and_external_manual_edit(self) -> None:
        # 1. Stale expectedPosition rejected with conflict=True and zero writes
        before = self.router.godot.scene_path.read_text(encoding="utf-8")
        stale = await cwt.execute_creator_workbench_tool(
            "multi_engine_command",
            {
                "action": "move",
                "engine": "godot",
                "objectId": "lamp_mid",
                "delta": [2, 0, 0],
                "expectedPosition": [5, 0, 0],
                "sessionId": "s_guard",
            },
            data_dir=self.data_dir,
        )
        self.assertFalse(stale["ok"])
        self.assertTrue(stale.get("conflict"))
        self.assertEqual(self.router.godot.scene_path.read_text(encoding="utf-8"), before)

        # 2. Version mismatch rejected with zero writes
        ver_err = await cwt.execute_creator_workbench_tool(
            "multi_engine_command",
            {
                "action": "move",
                "engine": "godot",
                "objectId": "lamp_mid",
                "delta": [2, 0, 0],
                "expectedPosition": [0, 0, 0],
                "expectedVersion": "stale_version_xyz",
                "sessionId": "s_guard",
            },
            data_dir=self.data_dir,
        )
        self.assertFalse(ver_err["ok"])
        self.assertTrue(ver_err.get("conflict"))
        self.assertEqual(self.router.godot.scene_path.read_text(encoding="utf-8"), before)

        # 3. External manual edit after move blocks undo cleanly
        mv = await cwt.execute_creator_workbench_tool(
            "multi_engine_command",
            {
                "action": "move",
                "engine": "godot",
                "objectId": "lamp_mid",
                "delta": [2, 0, 0],
                "expectedPosition": [0, 0, 0],
                "sessionId": "s_guard",
            },
            data_dir=self.data_dir,
        )
        self.assertTrue(mv["ok"])
        await self.router.godot.set_position("lamp_mid", [9.0, 0.0, 0.0])
        ud = await cwt.execute_creator_workbench_tool(
            "multi_engine_command",
            {"action": "undo", "engine": "godot", "objectId": "lamp_mid", "sessionId": "s_guard"},
            data_dir=self.data_dir,
        )
        self.assertFalse(ud["ok"])
        self.assertTrue(ud.get("conflict"))
        self.assertEqual(self.router.godot.select_object("lamp_mid")["pos"], [9.0, 0.0, 0.0])

        # 4. Duplicate GameCraftObjectId in scene blocks write with zero modification
        dup_scene = self.router.godot.scene_path.read_text(encoding="utf-8") + (
            '\n[node name="Lamp_Mid_Copy" type="Node3D" parent="."]\n'
            'transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 9, 0, 0)\n'
            'metadata/GameCraftObjectId = "lamp_mid"\n'
        )
        self.router.godot.scene_path.write_text(dup_scene, encoding="utf-8")
        dup_res = await cwt.execute_creator_workbench_tool(
            "multi_engine_command",
            {
                "action": "move",
                "engine": "godot",
                "objectId": "lamp_mid",
                "delta": [1, 0, 0],
                "expectedPosition": [9, 0, 0],
                "sessionId": "s_guard",
            },
            data_dir=self.data_dir,
        )
        self.assertFalse(dup_res["ok"])
        self.assertEqual(dup_res.get("error"), "duplicate_object_id")
        self.assertEqual(self.router.godot.scene_path.read_text(encoding="utf-8"), dup_scene)

    def test_06_http_endpoint_rejects_utterance_and_accepts_structured_move(self) -> None:
        app = create_app()
        client = TestClient(app)
        with patch.object(mea, "parse_spoken_command", side_effect=AssertionError("HTTP route must not parse keywords")):
            r_bad = client.post(
                "/api/multi-engine/execute",
                json={"engine": "godot", "utterance": "把中间那盏灯往右移2米", "sessionId": "http_s1"},
            )
            self.assertEqual(r_bad.status_code, 410, r_bad.text)
            body = r_bad.json()
            self.assertFalse(body["ok"])
            self.assertEqual(body.get("code"), "AI_NATIVE_STRUCTURED_ONLY")

            r_bad2 = client.post(
                "/api/multi-engine/execute",
                json={"engine": "godot", "action": "execute_spoken", "sessionId": "http_s1"},
            )
            self.assertEqual(r_bad2.status_code, 410, r_bad2.text)

            r_fix = client.post("/api/multi-engine/godot/fixture")
            self.assertEqual(r_fix.status_code, 200)
            r_ok = client.post(
                "/api/multi-engine/execute",
                json={
                    "engine": "godot",
                    "action": "move",
                    "objectId": "lamp_mid",
                    "delta": [2, 0, 0],
                    "expectedPosition": [0, 0, 0],
                    "sessionId": "http_s1",
                },
            )
            self.assertEqual(r_ok.status_code, 200, r_ok.text)
            self.assertTrue(r_ok.json()["ok"])
            self.assertEqual(r_ok.json()["afterPos"], [2.0, 0.0, 0.0])

    def test_07_static_redline_no_production_code_calls_parse_spoken_command(self) -> None:
        offenders: list[str] = []
        for py_file in BACKEND_GAS_ROOT.rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            rel = py_file.relative_to(BACKEND_GAS_ROOT).as_posix()
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    fn = node.func
                    name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
                    if name == "parse_spoken_command":
                        # Only allowed inside deprecated migration helper execute_spoken_command in multi_engine_adapter.py
                        if rel != "engines/multi_engine_adapter.py":
                            offenders.append(f"{rel}:{node.lineno} calls parse_spoken_command")
                    if name == "execute_spoken_command":
                        offenders.append(f"{rel}:{node.lineno} calls execute_spoken_command")
        self.assertEqual(offenders, [], f"Production code must not call keyword router: {offenders}")


if __name__ == "__main__":
    unittest.main()
