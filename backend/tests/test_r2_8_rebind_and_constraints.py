"""R2.8 regression suite for 65ef96a review P0-1, P0-2, and P1-3 fixes.

Turns every observation from E:\\wb\\outputs\\GameCraft-review-65ef96a\\probe.py into strict assertions:
1. P0-1 Full-path place identity:
   - C:\\tmp\\123.rbxl vs D:\\Copies\\123.rbxl -> rejected (place_file_mismatch), 0 writes, 0 persisted changes.
   - C:\\tmp\\123.rbxl vs D:\\Copies\\Other.rbxl -> rejected (place_file_mismatch), 0 writes.
   - C:\\tmp\\123.rbxl vs bare "123.rbxl" -> rejected (place_identity_unverified), 0 writes.
   - C:\\tmp\\123.rbxl vs C:\\tmp\\123.rbxl -> succeeds!
2. P0-2a Strict JSON boolean confirmation:
   - confirmRebind="false", "true", 1 via execute_creator_workbench_tool AND engine methods ->
     rejected (invalid_confirm_rebind_type), 0 writes, 0 state changes.
3. P0-2b Atomic multi-manager rebind & scoped single-object undo:
   - First list_studios() returns live, second returns [] -> aborted with 0 persisted changes
     across CreationFlowManager, AssetWorkbenchManager, and VfxWorkbenchManager.
   - Single-object undo_instance_edit(object_id="j05_live_house_a", confirm_rebind=True)
     MUST NOT rebind unrelated object "other_obj".
4. P1-3 Intent constraint verifier (evaluate_instance_intent_constraints):
   - Missing baseline for preservedParts -> passed=False, status="insufficient_evidence".
   - Empty constraints {} -> passed=False, status="insufficient_evidence".
   - Changed roof color -> passed=False, status="failed".
   - Duplicate part name -> passed=False, status="ambiguous", ambiguous_duplicate_part:WindowLeft.
   - Untouched sibling B rotated / part added / part resized / light brightness changed -> passed=False.
   - Missing doorPartName="Gone" -> passed=False, status="target_missing", door_target_missing:Gone.
   - ignoreFields echoed in receipt and honored.
"""
from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path
from typing import Any

from backend.tests.test_r2_6_spatial_intent_verify import _make_house_spatial as make_house
from backend.tests.test_r2_7_cross_restart_rebind import TestR27CrossRestartRebind
from gas.agent.creator_workbench_tools import execute_creator_workbench_tool, workbench_service
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager, VfxWorkbenchManager
from gas.engines.creation_flow import CreationFlowManager, evaluate_instance_intent_constraints


class TestR28RebindAndConstraints(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._fx = TestR27CrossRestartRebind()
        self._fx.setUp()
        self.data_dir = self._fx.data_dir
        workbench_service.cache_clear()

    def tearDown(self) -> None:
        workbench_service.cache_clear()
        self._fx.tearDown()

    async def test_p0_1_full_path_identity_rejects_same_name_copy_and_bare_filename(self) -> None:
        for label, live_path, exp_err in (
            ("different", r"D:\Copies\Other.rbxl", "place_file_mismatch"),
            ("basename_copy", r"D:\Copies\123.rbxl", "place_file_mismatch"),
            ("bare_filename", "123.rbxl", "place_identity_unverified"),
        ):
            with self.subTest(case=label):
                studio, aw, vw, cf, _ = await self._fx._stage_patched_house()
                studio.studio_id = "sid_new"
                studio.place_file = live_path
                studio.write_calls = 0

                res = await cf.undo_instance_edit(
                    bridge=studio,
                    asset_wb=aw,
                    vfx_wb=vw,
                    object_id="j05_live_house_a",
                    expected_project_id="proj_A",
                    confirm_rebind=True,
                    expected_place_file=r"C:\tmp\123.rbxl",
                )
                self.assertFalse(res["ok"], f"{label} should fail: {res}")
                self.assertEqual(res["error"], exp_err)
                self.assertEqual(studio.write_calls, 0)
                reloaded_cf = CreationFlowManager(self.data_dir)
                self.assertEqual(reloaded_cf._state["instanceRefs"]["j05_live_house_a"]["studioId"], "sid_old")

    async def test_p0_1_same_full_path_succeeds(self) -> None:
        studio, aw, vw, cf, _ = await self._fx._stage_patched_house()
        studio.studio_id = "sid_new"
        studio.place_file = r"C:\tmp\123.rbxl"
        studio.write_calls = 0
        res = await cf.undo_instance_edit(
            bridge=studio,
            asset_wb=aw,
            vfx_wb=vw,
            object_id="j05_live_house_a",
            expected_project_id="proj_A",
            confirm_rebind=True,
            expected_place_file=r"C:\tmp\123.rbxl",
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(studio.write_calls, 1)
        self.assertEqual(studio.parts["WindowLeft"]["color"], "#93c5fd")

    async def test_p0_2a_strict_json_boolean_confirm_rebind(self) -> None:
        studio, aw, vw, cf, _ = await self._fx._stage_patched_house()
        studio.studio_id = "sid_new"
        studio.write_calls = 0
        for bad_val in ("false", "true", 1, 0, None, ["true"]):
            with self.subTest(bad_val=bad_val):
                r_http = await execute_creator_workbench_tool(
                    "creation_flow_action",
                    {
                        "action": "undo_instance_edit",
                        "payload": {
                            "objectId": "j05_live_house_a",
                            "projectId": "proj_A",
                            "expectedPlaceFile": r"C:\tmp\123.rbxl",
                            "confirmRebind": bad_val,
                        },
                    },
                    data_dir=self.data_dir,
                    studio_bridge=studio,
                )
                self.assertFalse(r_http["ok"])
                self.assertEqual(r_http["error"], "invalid_confirm_rebind_type")
                self.assertEqual(studio.write_calls, 0)

                r_cf = await cf.rebind_studio_session(
                    bridge=studio,
                    asset_wb=aw,
                    vfx_wb=vw,
                    confirm_rebind=bad_val,
                    expected_place_file=r"C:\tmp\123.rbxl",
                )
                self.assertFalse(r_cf["ok"])
                self.assertEqual(r_cf["error"], "invalid_confirm_rebind_type")
        self.assertEqual(CreationFlowManager(self.data_dir)._state["instanceRefs"]["j05_live_house_a"]["studioId"], "sid_old")

    async def test_p0_2b_switch_mid_rebind_leaves_zero_persisted_changes(self) -> None:
        studio, aw, vw, cf, _ = await self._fx._stage_patched_house()
        studio.studio_id = "sid_new"
        studio.write_calls = 0
        orig = studio.list_studios
        calls: list[int] = []

        async def changing(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            calls.append(1)
            return await orig() if len(calls) == 1 else []

        studio.list_studios = changing  # type: ignore[method-assign]
        res = await cf.undo_instance_edit(
            bridge=studio,
            asset_wb=aw,
            vfx_wb=vw,
            object_id="j05_live_house_a",
            expected_project_id="proj_A",
            confirm_rebind=True,
            expected_place_file=r"C:\tmp\123.rbxl",
        )
        self.assertFalse(res["ok"])
        self.assertEqual(studio.write_calls, 0)
        # All 3 managers MUST still point at sid_old on disk!
        self.assertEqual(CreationFlowManager(self.data_dir)._state["instanceRefs"]["j05_live_house_a"]["studioId"], "sid_old")
        self.assertEqual(AssetWorkbenchManager(self.data_dir)._state["replacements"][0]["studioId"], "sid_old")
        self.assertEqual(VfxWorkbenchManager(self.data_dir)._state["mounts"][0]["studioId"], "sid_old")

    async def test_p0_2b_single_object_undo_does_not_rebind_unrelated_objects(self) -> None:
        studio, aw, vw, cf, _ = await self._fx._stage_patched_house()
        cf._state["instanceRefs"]["unrelated_obj"] = {
            "objectId": "unrelated_obj",
            "draftId": "d2",
            "assetId": "a2",
            "studioId": "sid_old",
            "placeFile": r"C:\tmp\123.rbxl",
            "projectId": "proj_A",
            "status": "active",
        }
        cf._save()
        studio.studio_id = "sid_new"
        res = await cf.undo_instance_edit(
            bridge=studio,
            asset_wb=aw,
            vfx_wb=vw,
            object_id="j05_live_house_a",
            expected_project_id="proj_A",
            confirm_rebind=True,
            expected_place_file=r"C:\tmp\123.rbxl",
        )
        self.assertTrue(res["ok"])
        reloaded = CreationFlowManager(self.data_dir)._state["instanceRefs"]
        self.assertEqual(reloaded["j05_live_house_a"]["studioId"], "sid_new")
        self.assertEqual(reloaded["unrelated_obj"]["studioId"], "sid_old")

    def test_p1_3_intent_constraints_statuses_and_full_diffs(self) -> None:
        a = make_house()
        b = make_house(oid="house_b")

        # 1. Missing baseline for preservedParts -> insufficient_evidence
        r_no_bl = evaluate_instance_intent_constraints(a, {"preservedParts": ["RoofFront"]})
        self.assertFalse(r_no_bl["passed"])
        self.assertEqual(r_no_bl["status"], "insufficient_evidence")
        self.assertIn("baseline_obj", r_no_bl["missingEvidence"])

        # 2. Empty constraints -> insufficient_evidence
        r_empty = evaluate_instance_intent_constraints(a, {})
        self.assertFalse(r_empty["passed"])
        self.assertEqual(r_empty["status"], "insufficient_evidence")

        # 3. Changed roof color -> failed
        r_roof = evaluate_instance_intent_constraints(make_house(roof_hex="#111111"), {"preservedParts": ["RoofFront"]}, baseline_obj=a)
        self.assertFalse(r_roof["passed"])
        self.assertEqual(r_roof["status"], "failed")

        # 4. Duplicate part name -> ambiguous
        dup = dict(a, parts=[dict(a["parts"][0], color="#111111")] + list(a["parts"]))
        r_dup = evaluate_instance_intent_constraints(dup, {"exactPartColors": {"WindowLeft": "#93c5fd"}})
        self.assertFalse(r_dup["passed"])
        self.assertEqual(r_dup["status"], "ambiguous")
        self.assertTrue(any("ambiguous_duplicate_part:WindowLeft" in d for d in r_dup["defects"]))

        # 5. Untouched sibling B: rotate / add / resize / light brightness all FAIL!
        for change in ("rotate", "add", "resize", "light_brightness"):
            alt = copy.deepcopy(b)
            if change == "rotate":
                alt = make_house(oid="house_b", rot_y_deg=90)
            elif change == "add":
                alt["parts"].append({"name": "Added", "color": "#111111"})
            elif change == "resize":
                alt["parts"][0]["size"] = [40, 1, 1]
            elif change == "light_brightness":
                alt["lights"] = [{"name": "L", "color": "#ffcf70", "brightness": 5.0, "range": 10.0, "enabled": True, "localPos": [0, 0, -3]}]
                b_with_l = copy.deepcopy(b)
                b_with_l["lights"] = [{"name": "L", "color": "#ffcf70", "brightness": 1.0, "range": 10.0, "enabled": True, "localPos": [0, 0, -3]}]
                r_l = evaluate_instance_intent_constraints(a, {"untouchedObjectIds": ["house_b"]}, other_objects={"house_b": alt}, baseline_other_objects={"house_b": b_with_l})
                self.assertFalse(r_l["passed"], change)
                continue
            r_b = evaluate_instance_intent_constraints(a, {"untouchedObjectIds": ["house_b"]}, other_objects={"house_b": alt}, baseline_other_objects={"house_b": b})
            self.assertFalse(r_b["passed"], f"B {change} should fail: {r_b}")

        # 6. Far lamp with missing doorPartName="Gone" -> target_missing (NOT passed!)
        lights = [{"name": "Lamp", "attachedInsideTarget": True, "worldPos": [900, 0, 0], "localPos": [918, 0, 0]}]
        r_gone = evaluate_instance_intent_constraints(
            make_house(lights=lights),
            {"doorwayLight": {"expectedLightCount": 1, "doorPartName": "Gone", "maxDistanceToDoor": 3, "requireFrontSide": True}},
        )
        self.assertFalse(r_gone["passed"])
        self.assertEqual(r_gone["status"], "target_missing")
        self.assertIn("door_target_missing:Gone", r_gone["defects"])

        # 7. ignoreFields echoed & honored
        r_ign = evaluate_instance_intent_constraints(
            make_house(roof_hex="#111111"),
            {"preservedParts": ["RoofFront"], "ignoreFields": ["color"]},
            baseline_obj=a,
        )
        self.assertTrue(r_ign["passed"])
        self.assertEqual(r_ign["status"], "passed")
        self.assertEqual(r_ign["ignoredFields"], ["color"])


if __name__ == "__main__":
    unittest.main()
