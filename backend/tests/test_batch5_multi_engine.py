"""Batch 5 (E · M3 扩展验证) acceptance tests: Multi-Engine Adapter & Godot minimal slice."""
from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict

from gas.engines.multi_engine_adapter import (
    MultiEngineCommandRouter,
    check_engine_capability,
)


class _FakeRobloxMoveBridge:
    def __init__(self) -> None:
        self.objs = {
            "lamp_left": {"objectId": "lamp_left", "name": "Lamp_Left", "role": "left", "pos": [-6.0, 0.0, 0.0]},
            "lamp_mid": {"objectId": "lamp_mid", "name": "Lamp_Mid", "role": "middle", "pos": [0.0, 0.0, 0.0]},
            "lamp_right": {"objectId": "lamp_right", "name": "Lamp_Right", "role": "right", "pos": [6.0, 0.0, 0.0]},
        }

    async def execute_luau(self, code: str) -> Dict[str, Any]:
        if "local out={}" in code:
            return {"ok": True, "output": json.dumps({"ok": True, "objects": list(self.objs.values())})}
        m_oid = re.search(r'local oid=(".*?")', code)
        m_cf = re.search(r"CFrame\.new\(([\d.-]+),([\d.-]+),([\d.-]+)\)", code)
        if m_oid and m_cf:
            oid = json.loads(m_oid.group(1))
            if oid in self.objs:
                self.objs[oid]["pos"] = [float(m_cf.group(1)), float(m_cf.group(2)), float(m_cf.group(3))]
                return {"ok": True, "output": json.dumps({"ok": True, "verified": True, "object": self.objs[oid]})}
        return {"ok": True, "output": json.dumps({"ok": False, "error": "roblox_object_not_found"})}


class TestBatch5MultiEngine(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.roblox_bridge = _FakeRobloxMoveBridge()
        self.router = MultiEngineCommandRouter(self.data_dir, roblox_bridge=self.roblox_bridge)
        self.router.godot.reset_fixture()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    async def test_01_capability_matrix_never_claims_parity_and_preflights_unsupported(self) -> None:
        caps = self.router.capabilities()
        self.assertTrue(caps["ok"])
        self.assertFalse(caps["parityClaim"])
        self.assertEqual(caps["engines"]["roblox"]["open_cloud_upload"]["status"], "supported")
        self.assertEqual(caps["engines"]["godot"]["open_cloud_upload"]["status"], "unsupported")
        self.assertEqual(caps["engines"]["godot"]["light_tune"]["status"], "partial")

        for utterance, expected_op in [
            ("把灯笼上传到 Open Cloud", "open_cloud_upload"),
            ("给灯笼挂载火光特效", "vfx_socket_attach"),
            ("部署雨夜找路模板", "playable_luau_deploy"),
        ]:
            before_text = self.router.godot.scene_path.read_text(encoding="utf-8")
            res = await self.router.execute_spoken_command(engine_id="godot", utterance=utterance)
            self.assertFalse(res["ok"])
            self.assertTrue(res["preflightBlocked"])
            self.assertFalse(res["supported"])
            self.assertEqual(res["capability"]["operation"], expected_op)
            self.assertTrue(res["capability"]["alternative"])
            self.assertEqual(self.router.godot.scene_path.read_text(encoding="utf-8"), before_text)

    async def test_02_godot_tscn_select_move_verify_undo(self) -> None:
        sel = await self.router.execute_spoken_command(engine_id="godot", utterance="选中中间那盏灯")
        self.assertTrue(sel["ok"] and sel["verified"])
        self.assertEqual(sel["selected"]["objectId"], "lamp_mid")

        mv = await self.router.execute_spoken_command(engine_id="godot", utterance="把中间那盏灯往右移2米")
        self.assertTrue(mv["ok"] and mv["verified"])
        self.assertEqual(mv["beforePos"], [0.0, 0.0, 0.0])
        self.assertEqual(mv["afterPos"], [2.0, 0.0, 0.0])

        disk_objs = {o["objectId"]: o["pos"] for o in self.router.godot.list_objects()}
        self.assertEqual(disk_objs["lamp_mid"], [2.0, 0.0, 0.0])
        self.assertEqual(disk_objs["lamp_left"], [-6.0, 0.0, 0.0])
        self.assertEqual(disk_objs["lamp_right"], [6.0, 0.0, 0.0])

        ud = await self.router.execute_spoken_command(engine_id="godot", utterance="撤销刚才的移动")
        self.assertTrue(ud["ok"] and ud["verified"])
        self.assertEqual(ud["restoredPos"], [0.0, 0.0, 0.0])
        self.assertEqual(self.router.godot.select_object("lamp_mid")["pos"], [0.0, 0.0, 0.0])

    async def test_03_godot_undo_protects_external_manual_edit(self) -> None:
        mv = await self.router.execute_spoken_command(engine_id="godot", utterance="把中间那盏灯往右移2米")
        self.assertTrue(mv["ok"])
        await self.router.godot.set_position("lamp_mid", [9.5, 0.0, 0.0])

        ud = await self.router.execute_spoken_command(engine_id="godot", utterance="恢复刚才的移动")
        self.assertFalse(ud["ok"])
        self.assertTrue(ud["conflict"])
        self.assertEqual(ud["actualPos"], [9.5, 0.0, 0.0])
        self.assertEqual(self.router.godot.select_object("lamp_mid")["pos"], [9.5, 0.0, 0.0])

    async def test_04_same_spoken_command_runs_identically_on_roblox_and_godot(self) -> None:
        for eng in ("roblox", "godot"):
            mv = await self.router.execute_spoken_command(
                engine_id=eng, utterance="把中间那盏灯往右移2米", session_id="cross_eng"
            )
            self.assertTrue(mv["ok"] and mv["verified"], f"{eng} move failed: {mv}")
            self.assertEqual(mv["selected"]["objectId"], "lamp_mid")
            self.assertEqual(mv["afterPos"], [2.0, 0.0, 0.0])

            ud = await self.router.execute_spoken_command(
                engine_id=eng, utterance="撤销刚才的移动", session_id="cross_eng"
            )
            self.assertTrue(ud["ok"] and ud["verified"], f"{eng} undo failed: {ud}")
            self.assertEqual(ud["restoredPos"], [0.0, 0.0, 0.0])


    async def test_05_roblox_adapter_handles_preparsed_dict_and_disconnected_bridge(self) -> None:
        from gas.engines.multi_engine_adapter import RobloxMoveAdapter

        class _PreParsedBridge:
            async def execute_luau(self, code: str):
                if "local out={}" in code:
                    return {"ok": True, "objects": [{"objectId": "lamp_mid", "name": "Lamp_Mid", "role": "middle", "pos": [0.0, 0.0, 0.0]}]}
                return {"ok": True, "verified": True, "object": {"objectId": "lamp_mid", "name": "Lamp_Mid", "pos": [2.0, 0.0, 0.0]}}

        adp = RobloxMoveAdapter(_PreParsedBridge())
        objs = await adp.list_objects_async()
        self.assertEqual(len(objs), 1)
        self.assertEqual(objs[0]["objectId"], "lamp_mid")
        res = await adp.set_position("lamp_mid", [2.0, 0.0, 0.0])
        self.assertTrue(res["ok"] and res["verified"])

        class _DeadBridge:
            async def execute_luau(self, code: str):
                raise RuntimeError("No Roblox Studio instance connected")

        dead = RobloxMoveAdapter(_DeadBridge())
        self.assertEqual(await dead.list_objects_async(), [])
        dres = await dead.set_position("lamp_mid", [2.0, 0.0, 0.0])
        self.assertFalse(dres["ok"])
        self.assertEqual(dres["error"], "studio_disconnected")

if __name__ == "__main__":
    unittest.main()
