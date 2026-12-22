"""Regression suite for R2.2/R2.3 capability slice & NEXT.md item 5 (EN-C04, MP-C08, TR-C04, FX-C03, EN-C02, IN-C04).

Covers:
1. evaluate_instance_intent_constraints (deterministic geometry & exact-property verifier):
   - Rejects the exact R2.4 J05 doorway light bug (-18 X offset -> dist=18.0 > 6.0)
   - Rejects duplicate lights (2 != 1), back-wall lights (outwardDot < -0.35), and local drift
   - Passes doorway-side single lantern and remains invariant under translation AND 90-degree rotation (J05-A)
   - Rejects approximate revert hex (#96c8ff != #93c5fd) under exactPartColors (delta=[3,3,2])
   - Allows explicit approximatePartColors only when caller opts into natural-language tolerance
   - Verifies preservedParts (roof) and untouchedObjectIds (House B)
2. build_inspect_instance_spatial_luau & build_attach_vfx_luau:
   - Generates balanced Luau returning doorways, outwardNormal, recommendedLanternLocalPos, sockets, lights
   - build_attach_vfx_luau sets att.Parent BEFORE att.Position (never WorldPosition before Parent)
   - Auto-targets Door part for doorway/lantern sockets and supports recursive lookup in remove/toggle
3. LocalToolExecutor & evaluate_hard_finish_gate:
   - world_position_before_parent sets mutationVerified=False, mutationConfirmed=False, blocks visual gate
   - Raw Luau color revert without exact before/original evidence sets exactRevertHistoryMissing=True
4. CreationFlowManager.get_instance_edit_history:
   - Persists and returns exact original hex color (#93c5fd) across manager reload
   - Exposes inspect_instance_spatial, verify_instance_constraints, instance_edit_history via creator_workbench_tools
"""
from __future__ import annotations

import math
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from backend.tests.test_r2_4_luau_console_guard import _WarnCapturingStubBridge
from gas.agent.creator_workbench_tools import execute_creator_workbench_tool
from gas.agent.tools import LocalToolExecutor
from gas.agent.workflow import evaluate_hard_finish_gate
from gas.engines.asset_vfx_workbench import (
    AssetWorkbenchManager,
    VfxWorkbenchManager,
    build_attach_vfx_luau,
    build_remove_vfx_luau,
    build_set_vfx_enabled_luau,
)
from gas.engines.creation_flow import (
    CreationFlowManager,
    evaluate_instance_intent_constraints,
)
from gas.engines.map_editor import build_inspect_instance_spatial_luau


def _make_house_spatial(
    *,
    oid: str = "house_a",
    pivot: list[float] | None = None,
    rot_y_deg: float = 0.0,
    window_hex: str = "#93c5fd",
    roof_hex: str = "#2563eb",
    lights: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    px, py, pz = pivot or [-18.0, 0.0, 0.0]
    rad = math.radians(rot_y_deg)
    c, s = math.cos(rad), math.sin(rad)

    def to_world(lx: float, ly: float, lz: float) -> list[float]:
        wx = px + lx * c + lz * s
        wy = py + ly
        wz = pz - lx * s + lz * c
        return [round(wx, 3), round(wy, 3), round(wz, 3)]

    def vec_world(vx: float, vy: float, vz: float) -> list[float]:
        return [round(vx * c + vz * s, 3), round(vy, 3), round(-vx * s + vz * c, 3)]

    door_local = [0.0, 2.0, -2.66]
    door_world = to_world(*door_local)
    out_n = vec_world(0.0, 0.0, -1.0)
    return {
        "objectId": oid,
        "name": oid,
        "pivot": [px, py, pz],
        "rotY": rot_y_deg,
        "bboxCenter": [px, py + 3.0, pz],
        "bboxSize": [8.0, 6.0, 6.0],
        "forward": out_n,
        "parts": [
            {"name": "WindowLeft", "color": window_hex, "size": [1.5, 1.5, 0.3], "localPos": [-2.2, 2.5, -2.66], "worldPos": to_world(-2.2, 2.5, -2.66)},
            {"name": "WindowRight", "color": window_hex, "size": [1.5, 1.5, 0.3], "localPos": [2.2, 2.5, -2.66], "worldPos": to_world(2.2, 2.5, -2.66)},
            {"name": "RoofFront", "color": roof_hex, "size": [8.4, 0.6, 3.4], "localPos": [0.0, 5.5, -1.6], "worldPos": to_world(0.0, 5.5, -1.6)},
            {"name": "RoofBack", "color": roof_hex, "size": [8.4, 0.6, 3.4], "localPos": [0.0, 5.5, 1.6], "worldPos": to_world(0.0, 5.5, 1.6)},
            {"name": "Door", "color": "#7c5838", "size": [2.0, 4.0, 0.4], "localPos": door_local, "worldPos": door_world, "isDoorway": True},
        ],
        "doorways": [
            {
                "name": "Door",
                "localPos": door_local,
                "worldPos": door_world,
                "size": [2.0, 4.0, 0.4],
                "outwardNormal": out_n,
                "outwardLocalNormal": [0.0, 0.0, -1.0],
                "clearanceWidth": 2.0,
                "clearanceHeight": 4.0,
                "recommendedLanternLocalPos": [0.0, 3.4, -3.61],
                "recommendedLanternWorldPos": to_world(0.0, 3.4, -3.61),
            }
        ],
        "sockets": [],
        "lights": list(lights or []),
    }


class TestR26SpatialIntentVerification(unittest.IsolatedAsyncioTestCase):
    def test_doorway_light_rejects_r24_offset_bug_and_backside_and_duplicates(self) -> None:
        base_a = _make_house_spatial(oid="house_a", pivot=[-18.0, 0.0, 0.0])

        # Exact R2.4 bug: House A at X=-18, light at X=-36 (-18 offset!)
        buggy_a = _make_house_spatial(
            oid="house_a",
            pivot=[-18.0, 0.0, 0.0],
            window_hex="#ffc864",
            lights=[{
                "name": "LanternLight",
                "worldPos": [-36.0, 3.7, 2.5],
                "localPos": [-18.0, 3.7, 2.5],
                "attachedInsideTarget": True,
            }],
        )
        verdict = evaluate_instance_intent_constraints(
            buggy_a,
            {
                "doorwayLight": {
                    "expectedLightCount": 1,
                    "maxDistanceToDoor": 6.0,
                    "requireFrontSide": True,
                },
                "preservedParts": ["RoofFront", "RoofBack"],
            },
            baseline_obj=base_a,
        )
        self.assertFalse(verdict["passed"])
        self.assertTrue(any("light_too_far_from_doorway" in d for d in verdict["defects"]))

        # Back-wall placement (+3Z when door is at -2.66Z facing -Z)
        back_a = _make_house_spatial(
            oid="house_a",
            pivot=[-18.0, 0.0, 0.0],
            lights=[{
                "name": "BackLight",
                "worldPos": [-18.0, 2.2, 3.0],
                "localPos": [0.0, 2.2, 3.0],
                "attachedInsideTarget": True,
            }],
        )
        v_back = evaluate_instance_intent_constraints(
            back_a,
            {"doorwayLight": {"expectedLightCount": 1, "maxDistanceToDoor": 6.0, "requireFrontSide": True}},
        )
        self.assertFalse(v_back["passed"])
        self.assertTrue(any("light_behind_doorway" in d for d in v_back["defects"]))

        # Duplicate lights (2 != 1)
        dup_a = _make_house_spatial(
            oid="house_a",
            pivot=[-18.0, 0.0, 0.0],
            lights=[
                {"name": "L1", "worldPos": [-18.0, 3.4, -3.61], "localPos": [0.0, 3.4, -3.61], "attachedInsideTarget": True},
                {"name": "L2", "worldPos": [-18.0, 3.4, -3.61], "localPos": [0.0, 3.4, -3.61], "attachedInsideTarget": True},
            ],
        )
        v_dup = evaluate_instance_intent_constraints(
            dup_a,
            {"doorwayLight": {"expectedLightCount": 1, "maxDistanceToDoor": 6.0}},
        )
        self.assertFalse(v_dup["passed"])
        self.assertTrue(any("light_count_mismatch" in d for d in v_dup["defects"]))

    def test_doorway_light_passes_translation_and_90deg_rotation_j05_a(self) -> None:
        base_a = _make_house_spatial(oid="house_a", pivot=[-18.0, 0.0, 0.0])
        base_b = _make_house_spatial(oid="house_b", pivot=[18.0, 0.0, 0.0])

        # House A moved to [-30, 0, 12] AND rotated 90 degrees around Y (J05-A)
        # Local lantern [0, 3.4, -3.61] rotates under rotY=90 (c=0, s=1) to world [-30 - 3.61, 3.4, 12]
        moved_rot_a = _make_house_spatial(
            oid="house_a",
            pivot=[-30.0, 0.0, 12.0],
            rot_y_deg=90.0,
            window_hex="#ffc864",
            lights=[{
                "name": "DoorLantern",
                "worldPos": [-33.61, 3.4, 12.0],
                "localPos": [0.0, 3.4, -3.61],
                "attachedInsideTarget": True,
            }],
        )
        verdict = evaluate_instance_intent_constraints(
            moved_rot_a,
            {
                "approximatePartColors": {"WindowLeft": {"target": "#ffc864", "maxChannelDelta": 10}},
                "preservedParts": ["RoofFront", "RoofBack"],
                "doorwayLight": {
                    "expectedLightCount": 1,
                    "maxDistanceToDoor": 3.0,
                    "requireFrontSide": True,
                    "expectedLocalPos": [0.0, 3.4, -3.61],
                    "localPosTolerance": 0.1,
                },
                "untouchedObjectIds": ["house_b"],
            },
            baseline_obj=base_a,
            other_objects={"house_a": moved_rot_a, "house_b": base_b},
            baseline_other_objects={"house_a": base_a, "house_b": base_b},
        )
        self.assertTrue(verdict["passed"], verdict["defects"])

    def test_exact_revert_rejects_approximate_96c8ff_and_accepts_exact_93c5fd(self) -> None:
        approx_revert = _make_house_spatial(oid="house_a", window_hex="#96c8ff")
        v_fail = evaluate_instance_intent_constraints(
            approx_revert,
            {"exactPartColors": {"WindowLeft": "#93c5fd", "WindowRight": "#93c5fd"}},
        )
        self.assertFalse(v_fail["passed"])
        self.assertEqual(len(v_fail["defects"]), 2)
        self.assertEqual(v_fail["checks"][0]["channelDelta"], [3, 3, 2])

        exact_revert = _make_house_spatial(oid="house_a", window_hex="#93c5fd")
        v_ok = evaluate_instance_intent_constraints(
            exact_revert,
            {"exactPartColors": {"WindowLeft": "#93c5fd", "WindowRight": "#93c5fd"}},
        )
        self.assertTrue(v_ok["passed"], v_ok["defects"])

    def test_luau_builders_balanced_and_parent_before_offset(self) -> None:
        sp_luau = build_inspect_instance_spatial_luau(["house_a"])
        self.assertIn("outwardNormal", sp_luau)
        self.assertIn("recommendedLanternLocalPos", sp_luau)
        self.assertIn("PointToObjectSpace", sp_luau)
        self.assertIn("attachedInsideTarget", sp_luau)

        vfx_luau = build_attach_vfx_luau(
            target_object_id="house_a",
            socket_name="Socket_Doorway",
            vfx_id="lantern_v1",
            vfx_name="Lantern",
            layers=[{"layerId": "l1", "type": "light", "params": {"color": "#ffcf70", "brightness": 2.0, "range": 14.0}}],
        )
        self.assertIn("findDoorPart(target)", vfx_luau)
        idx_parent = vfx_luau.index("att.Parent = attachPart")
        idx_pos = vfx_luau.index("att.Position =")
        self.assertLess(idx_parent, idx_pos)
        self.assertIn("socketLocalPos", vfx_luau)
        self.assertIn("lightCount", vfx_luau)

        rm_luau = build_remove_vfx_luau(target_object_id="house_a", socket_name="Socket_Doorway", vfx_id="lantern_v1")
        en_luau = build_set_vfx_enabled_luau(target_object_id="house_a", socket_name="Socket_Doorway", vfx_id="lantern_v1", enabled=False)
        self.assertIn('target:FindFirstChild("Socket_Doorway", true)', rm_luau)
        self.assertIn('target:FindFirstChild("Socket_Doorway", true)', en_luau)

        for code in (sp_luau, vfx_luau, rm_luau, en_luau):
            stripped = re.sub(r'"(?:\\.|[^"\\])*"', '""', code)
            stripped = re.sub(r"--[^\n]*", "", stripped)
            self.assertEqual(stripped.count("("), stripped.count(")"))
            self.assertEqual(stripped.count("{"), stripped.count("}"))

    async def test_world_position_before_parent_blocks_visual_finish_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bridge = _WarnCapturingStubBridge({"changed": 1}, [])
            ex = LocalToolExecutor(
                project_root=root,
                project_id="iso",
                studio_bridge=bridge,
                read_only=False,
                allow_studio=True,
            )
            bad_script = (
                'local att = Instance.new("Attachment")\n'
                'att.WorldPosition = Vector3.new(-18, 3.5, -3)\n'
                'att.Parent = workspace.HouseA.Door\n'
                'local lt = Instance.new("PointLight")\n'
                'lt.Parent = att\n'
                'return {changed = 1}\n'
            )
            res = await ex.execute("studio_execute_luau", {"script": bad_script})
            self.assertTrue(res["ok"])
            self.assertFalse(res["mutationVerified"])
            self.assertFalse(res["mutationConfirmed"])
            self.assertEqual(res["warning"], "spatial_offset_bug_world_position_before_parent")

            gate = await evaluate_hard_finish_gate(
                contract={"required": "visual"},
                studio_bridge=bridge,
                project_id="iso",
                project_root=root,
                executor=ex,
                user_text="在门口加盏灯",
                picks=[],
                reference_camera=None,
                cli_signals={"visual_verified": True},
                require_mutation=True,
            )
            self.assertFalse(gate["passed"])
            self.assertTrue(any("spatial_offset_bug_world_position_before_parent" in d for d in gate["defects"]))

    async def test_raw_luau_revert_without_before_history_flags_missing_exact_history(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bridge = _WarnCapturingStubBridge({"changed": 2}, [])
            ex = LocalToolExecutor(
                project_root=root,
                project_id="iso",
                studio_bridge=bridge,
                read_only=False,
                allow_studio=True,
            )
            revert_script = (
                '-- 改回原来的窗户颜色\n'
                'local w = workspace:FindFirstChild("WindowLeft", true)\n'
                'w.Color = Color3.fromRGB(150, 200, 255)\n'
                'return {changed = 2}\n'
            )
            res = await ex.execute("studio_execute_luau", {"script": revert_script})
            self.assertTrue(res["ok"])
            self.assertTrue(res.get("exactRevertHistoryMissing"))
            self.assertTrue(any("exact_revert_history_missing" in w for w in (res.get("warnings") or [])))

    async def test_instance_edit_history_and_workbench_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            aw = AssetWorkbenchManager(data_dir)
            aw._state.setdefault("replacements", []).append({
                "replacementId": "rep_win_01",
                "kind": "stage_parts",
                "mode": "patch_diff",
                "targetObjectId": "house_a",
                "targetPath": "Workspace.HouseA",
                "targetObjectIds": ["house_a"],
                "previous": {"parts": [{"name": "WindowLeft", "color": "#93c5fd"}]},
                "after": {"parts": [{"name": "WindowLeft", "color": "#ffc864"}]},
                "diff": {"modifiedParts": [{"name": "WindowLeft", "fields": ["color"]}]},
                "rolledBack": False,
                "createdAt": "2026-12-22T06:00:00Z",
            })
            aw._save()

            # Query via creator_workbench_tools dispatcher (fresh load from disk)
            res = await execute_creator_workbench_tool(
                "creation_flow_action",
                {"action": "instance_edit_history", "payload": {"objectId": "house_a"}},
                data_dir=data_dir,
                studio_bridge=None,
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["hasExactHistory"])
            self.assertEqual(res["count"], 1)
            self.assertEqual(res["entries"][0]["partDiffs"][0]["before"]["color"], "#93c5fd")
            self.assertEqual(res["entries"][0]["partDiffs"][0]["after"]["color"], "#ffc864")


if __name__ == "__main__":
    unittest.main()
