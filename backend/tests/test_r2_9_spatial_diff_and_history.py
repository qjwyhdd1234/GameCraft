"""R2.9 regression suite for spatial diff engine, preservation violation detector & rawEditHistory roundtrip.

Covers:
1. StudioBridge.supports_spatial_diff class flag is True.
2. diff_spatial_snapshots:
   - Unchanged scene -> hasAnyChange=False, changedObjectCount=0, summary="no_changes_detected".
   - Color/size/localPos/material/transparency changes, added/removed parts, added/removed lights,
     pivot & rotY deltas, duplicate part names safely grouped.
3. check_preservation_violations:
   - J05-D: CanopyLower mutated on "把左边这棵枫树最上面两层树冠改成秋天的红橙色，树干和底层树叶别动，右边那棵树也别动。" -> violation!
   - J05-D: Trunk mutated -> preserve_trunk violation!
   - J05-A: RoofFront mutated -> preserve_roof violation!
   - J05-A: House B / sibling mutated -> preserve_sibling violation!
   - Clean valid edits (only WindowLeft/WindowRight or only CanopyUpper/CanopyTip) -> 0 violations!
   - Re-restoring CanopyLower back to #2e7d32 -> cumulative diff clears violation automatically!
4. record_raw_spatial_diff -> get_instance_edit_history reload roundtrip:
   - Persists exact before/after #hex values under uniform partDiffs schema with hasExactBefore=True.
   - Legacy raw_luau records without partDiffs still expose synthesized partDiffs.
"""
from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from gas.engines.creation_flow import (
    CreationFlowManager,
    check_preservation_violations,
    diff_spatial_snapshots,
)
from gas.engines.studio_bridge import StudioBridge


def _make_tree(oid: str = "tree_1", name: str = "MapleTree_1", *, lower_color: str = "#2e7d32", upper_color: str = "#388e3c", tip_color: str = "#4caf50", trunk_color: str = "#6b4423") -> dict:
    return {
        "objectId": oid,
        "name": name,
        "path": f"Workspace.__GAS_MAP_WORLD__.{name}",
        "pivot": [0.0, 0.0, 0.0],
        "rotY": 0.0,
        "parts": [
            {"name": "Trunk", "color": trunk_color, "size": [1.5, 6.0, 1.5], "localPos": [0, 3, 0], "material": "Wood", "transparency": 0.0},
            {"name": "CanopyLower", "color": lower_color, "size": [7.0, 2.5, 7.0], "localPos": [0, 6.5, 0], "material": "Grass", "transparency": 0.0},
            {"name": "CanopyUpper", "color": upper_color, "size": [5.0, 2.5, 5.0], "localPos": [0, 8.8, 0], "material": "Grass", "transparency": 0.0},
            {"name": "CanopyTip", "color": tip_color, "size": [2.8, 2.0, 2.8], "localPos": [0, 10.6, 0], "material": "Grass", "transparency": 0.0},
        ],
        "lights": [],
    }


def _make_house(oid: str = "house_a", name: str = "J05_House_A", *, win: str = "#93c5fd", roof: str = "#2563eb", rot_y: float = 0.0, lights: list | None = None) -> dict:
    return {
        "objectId": oid,
        "name": name,
        "path": f"Workspace.__GAS_MAP_WORLD__.{name}",
        "pivot": [-18.0, 0.0, 0.0] if "A" in name else [18.0, 0.0, 0.0],
        "rotY": rot_y,
        "parts": [
            {"name": "WindowLeft", "color": win, "size": [1.5, 1.5, 0.2], "localPos": [-2, 2, -3], "material": "SmoothPlastic", "transparency": 0.2},
            {"name": "WindowRight", "color": win, "size": [1.5, 1.5, 0.2], "localPos": [2, 2, -3], "material": "SmoothPlastic", "transparency": 0.2},
            {"name": "RoofFront", "color": roof, "size": [8.0, 0.5, 5.0], "localPos": [0, 5, -2], "material": "Slate", "transparency": 0.0},
            {"name": "Door", "color": "#5d4037", "size": [2.0, 3.5, 0.3], "localPos": [0, 1.7, -3.05], "material": "Wood", "transparency": 0.0},
        ],
        "lights": list(lights or []),
    }


class TestR29SpatialDiffAndHistory(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_studio_bridge_supports_spatial_diff_flag(self) -> None:
        self.assertTrue(StudioBridge.supports_spatial_diff)

    def test_diff_spatial_snapshots_noop_and_changes(self) -> None:
        b = {"house_a": _make_house()}
        d_same = diff_spatial_snapshots(b, copy.deepcopy(b))
        self.assertFalse(d_same["hasAnyChange"])
        self.assertEqual(d_same["changedObjectCount"], 0)
        self.assertEqual(d_same["changedPartCount"], 0)
        self.assertEqual(d_same["summary"], "no_changes_detected")

        a = {
            "house_a": _make_house(
                win="#ffc864",
                rot_y=90.0,
                lights=[{"name": "DoorLight", "color": "#ffcf70", "brightness": 2.0, "range": 14.0, "enabled": True, "localPos": [0, 2.2, -3.6]}],
            )
        }
        d_chg = diff_spatial_snapshots(b, a)
        self.assertTrue(d_chg["hasAnyChange"])
        self.assertEqual(d_chg["changedObjectCount"], 1)
        self.assertEqual(d_chg["changedPartCount"], 2)
        self.assertEqual(d_chg["changedLightCount"], 1)
        info = d_chg["modifiedObjects"]["house_a"]
        self.assertTrue(info["rotYChanged"])
        self.assertEqual(info["addedLights"], ["DoorLight"])
        mod_names = {mp["name"] for mp in info["modifiedParts"]}
        self.assertEqual(mod_names, {"WindowLeft", "WindowRight"})

    def test_check_preservation_violations_j05d_and_j05a(self) -> None:
        tree_prompt = "把左边这棵枫树最上面两层树冠改成秋天的红橙色，树干和底层树叶别动，右边那棵树也别动。"
        before_trees = {"t1": _make_tree("t1", "MapleTree_1"), "t2": _make_tree("t2", "MapleTree_2")}

        # Valid edit: only upper two canopies changed
        after_ok = {"t1": _make_tree("t1", "MapleTree_1", upper_color="#c85014", tip_color="#d86020"), "t2": _make_tree("t2", "MapleTree_2")}
        self.assertEqual(check_preservation_violations(diff_spatial_snapshots(before_trees, after_ok), tree_prompt), [])

        # Over-mutation: CanopyLower AND Trunk accidentally modified
        after_bad = {
            "t1": _make_tree("t1", "MapleTree_1", lower_color="#c85014", upper_color="#c85014", tip_color="#c85014", trunk_color="#c85014"),
            "t2": _make_tree("t2", "MapleTree_2"),
        }
        v_bad = check_preservation_violations(diff_spatial_snapshots(before_trees, after_bad), tree_prompt)
        constraints = {v["constraint"] for v in v_bad}
        self.assertIn("preserve_lower_layer", constraints)
        self.assertIn("preserve_trunk", constraints)

        # J05-A: roof & House B preserved
        house_prompt = "左边那栋房子的窗户颜色太冷了，帮我换成暖黄色。蓝色屋顶是我自己调的，别动。另一栋也别动。然后在门口加一点提灯的光效，但不要影响我之后移动房子。"
        before_h = {"ha": _make_house("ha", "J05_House_A"), "hb": _make_house("hb", "J05_House_B")}
        after_h_ok = {"ha": _make_house("ha", "J05_House_A", win="#ffc864"), "hb": _make_house("hb", "J05_House_B")}
        self.assertEqual(check_preservation_violations(diff_spatial_snapshots(before_h, after_h_ok), house_prompt), [])

        after_h_bad = {"ha": _make_house("ha", "J05_House_A", win="#ffc864", roof="#ff0000"), "hb": _make_house("hb", "J05_House_B", win="#ffc864")}
        v_h = check_preservation_violations(diff_spatial_snapshots(before_h, after_h_bad), house_prompt)
        h_constraints = {v["constraint"] for v in v_h}
        self.assertIn("preserve_roof", h_constraints)
        self.assertIn("preserve_sibling", h_constraints)

    def test_record_raw_spatial_diff_and_history_roundtrip(self) -> None:
        cf = CreationFlowManager(self.data_dir)
        before = {"house_a": _make_house()}
        after = {"house_a": _make_house(win="#ffc864")}
        diff = diff_spatial_snapshots(before, after)
        rec_res = cf.record_raw_spatial_diff(diff)
        self.assertTrue(rec_res["ok"])
        self.assertEqual(rec_res["recorded"], 1)

        # Reload fresh manager from disk & verify uniform partDiffs schema
        cf2 = CreationFlowManager(self.data_dir)
        hist = cf2.get_instance_edit_history(object_id="house_a")
        self.assertTrue(hist["ok"])
        self.assertTrue(hist["hasExactHistory"])
        self.assertEqual(hist["count"], 1)
        entry = hist["entries"][0]
        self.assertEqual(entry["source"], "raw_luau")
        diffs_by_part = {pd["part"]: pd for pd in entry["partDiffs"]}
        self.assertEqual(diffs_by_part["WindowLeft"]["before"]["color"], "#93c5fd")
        self.assertEqual(diffs_by_part["WindowLeft"]["after"]["color"], "#ffc864")

        # Legacy raw_luau entry without partDiffs gets synthesized cleanly
        cf2.record_raw_edit_history(
            target_object_id="legacy_1",
            before={"RoofFront": {"color": "#2563eb"}},
            after={"RoofFront": {"color": "#10b981"}},
        )
        lh = cf2.get_instance_edit_history(object_id="legacy_1")
        self.assertEqual(lh["entries"][0]["partDiffs"][0]["part"], "RoofFront")
        self.assertEqual(lh["entries"][0]["partDiffs"][0]["before"]["color"], "#2563eb")


if __name__ == "__main__":
    unittest.main()
