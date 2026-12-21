"""Tests for native Parametric Tree Modeling + Voice Tuning + Map Editor Scatter integration."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from gas.agent.creator_workbench_tools import execute_creator_workbench_tool
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager
from gas.engines.creation_flow import CreationFlowManager
from gas.engines.map_editor import MapEditorEngine
from gas.engines.procedural_tree import (
    ROBLOX_MAX_TRIS,
    TREE_SPECIES_PRESETS,
    generate_tree_parts,
    parse_tree_voice_patch,
)


class ParametricTreeWorkbenchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.asset_wb = AssetWorkbenchManager(self.data_dir)
        self.map_editor = MapEditorEngine(self.data_dir)
        self.flow = CreationFlowManager(self.data_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_all_seven_species_generate_valid_parts_and_roblox_lod_budget(self) -> None:
        self.assertEqual(len(TREE_SPECIES_PRESETS), 7)
        for sp_id in TREE_SPECIES_PRESETS:
            out = generate_tree_parts({"species": sp_id})
            self.assertGreaterEqual(len(out["parts"]), 5, f"{sp_id} should have trunk/branch parts")
            self.assertEqual(len(out["lodSummary"]), 5)
            for row in out["lodSummary"]:
                self.assertLessEqual(row["estimatedTris"], ROBLOX_MAX_TRIS)
                self.assertTrue(row["robloxCompliant"])
            leaf_parts = [p for p in out["parts"] if p["name"].startswith("LeafCluster_")]
            if sp_id == "winter_dead":
                self.assertEqual(len(leaf_parts), 0)
            else:
                self.assertGreater(len(leaf_parts), 0)

    def test_lod4_generates_two_crossed_billboard_cards(self) -> None:
        out = generate_tree_parts({"species": "oak", "lodLevel": 4})
        self.assertEqual(len(out["parts"]), 2)
        self.assertEqual([p["name"] for p in out["parts"]], ["Billboard_A", "Billboard_B"])
        self.assertEqual(out["activeLod"]["estimatedTris"], 4)

    def test_voice_real_time_tuning_chinese_and_english(self) -> None:
        base = generate_tree_parts({"species": "pine"})["recipe"]
        parsed = parse_tree_voice_patch("树冠发挤撑开一点、换成红枫、再高2米", base)
        self.assertTrue(parsed["ok"])
        patch = parsed["patch"]
        self.assertEqual(patch["species"], "maple")
        self.assertAlmostEqual(patch["trunkHeight"], TREE_SPECIES_PRESETS["maple"]["trunkHeight"] + 2.0, places=2)
        self.assertLess(patch["branchStartRatio"], TREE_SPECIES_PRESETS["maple"]["branchStartRatio"])
        self.assertGreater(patch["branchAngleDeg"], TREE_SPECIES_PRESETS["maple"]["branchAngleDeg"])
        self.assertGreater(patch["canopySpread"], TREE_SPECIES_PRESETS["maple"]["canopySpread"])

        parsed2 = parse_tree_voice_patch("切换冬天落叶状态，看看 LOD2", patch)
        self.assertTrue(parsed2["ok"])
        self.assertEqual(parsed2["patch"]["canopyDensity"], 0.0)
        self.assertEqual(parsed2["patch"]["lodLevel"], 2)

        parsed3 = parse_tree_voice_patch("换个随机种子", patch)
        self.assertTrue(parsed3["ok"])
        self.assertNotEqual(parsed3["patch"]["seed"], patch["seed"])

    def test_modeling_workbench_native_configure_and_version_lock(self) -> None:
        res1 = self.asset_wb.configure_parametric_tree(species="sakura", name="绯樱示范树")
        self.assertTrue(res1["ok"])
        did = res1["draft"]["draftId"]
        self.assertEqual(res1["draft"]["proceduralType"], "tree")
        self.assertEqual(res1["recipe"]["species"], "sakura")

        res2 = self.asset_wb.configure_parametric_tree(
            draft_id=did,
            voice_utterance="树冠撑开一点，再高2米，切换到 LOD1",
        )
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["draft"]["draftId"], did)
        self.assertEqual(res2["recipe"]["lodLevel"], 1)
        self.assertGreater(res2["recipe"]["trunkHeight"], res1["recipe"]["trunkHeight"])

        lock_res = self.asset_wb.set_version_lock(did, locked=True, reason="定稿保护")
        self.assertTrue(lock_res["ok"])
        blocked = self.asset_wb.configure_parametric_tree(draft_id=did, recipe_patch={"trunkHeight": 15.0})
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["error"], "version_locked")

    def test_end_to_end_modeling_tree_to_map_editor_scatter(self) -> None:
        res = self.asset_wb.configure_parametric_tree(
            species="maple",
            name="深秋红枫",
            voice_utterance="树冠撑开一点，树高11米",
        )
        self.assertTrue(res["ok"])
        draft_id = res["draft"]["draftId"]

        promoted = asyncio.run(
            self.flow.promote_asset_to_map(
                draft_id=draft_id,
                map_editor=self.map_editor,
                asset_wb=self.asset_wb,
                bridge=None,
                mode="place",
                position=[4.0, 0.0, -4.0],
            )
        )
        self.assertTrue(promoted["ok"])
        asset_id = promoted["assetId"]
        self.assertTrue(asset_id.startswith("wb_"))

        lib_asset = self.map_editor.library.get_asset(asset_id)
        self.assertIsNotNone(lib_asset)
        self.assertEqual(lib_asset["proceduralType"], "tree")
        self.assertEqual(lib_asset["treeRecipe"]["species"], "maple")
        self.assertGreater(len(lib_asset["parts"]), 5)

        est = self.map_editor.estimate_scatter(
            region=[-40, -40, 40, 40],
            asset_ids=[asset_id],
            max_items=10,
            min_spacing=6.0,
            seed=99,
        )
        self.assertTrue(est["ok"])
        self.assertGreaterEqual(est["estimatedCount"], 5)
        self.assertTrue(all(p["assetId"] == asset_id for p in est["placements"]))

    def test_agent_tool_tree_actions(self) -> None:
        presets = asyncio.run(
            execute_creator_workbench_tool(
                "asset_workbench_action",
                {"action": "tree_presets"},
                data_dir=self.data_dir,
            )
        )
        self.assertTrue(presets["ok"])
        self.assertEqual(len(presets["presets"]), 7)

        created = asyncio.run(
            execute_creator_workbench_tool(
                "asset_workbench_action",
                {
                    "action": "configure_tree",
                    "payload": {"species": "birch", "name": "白桦林木", "recipe": {"trunkHeight": 12.0}},
                },
                data_dir=self.data_dir,
            )
        )
        self.assertTrue(created["ok"])
        did = created["draft"]["draftId"]

        tuned = asyncio.run(
            execute_creator_workbench_tool(
                "asset_workbench_action",
                {
                    "action": "voice_tune_tree",
                    "payload": {"draftId": did, "utterance": "弯一点、切换秋叶、LOD3"},
                },
                data_dir=self.data_dir,
            )
        )
        self.assertTrue(tuned["ok"])
        self.assertEqual(tuned["recipe"]["season"], "autumn")
        self.assertEqual(tuned["recipe"]["lodLevel"], 3)


if __name__ == "__main__":
    unittest.main()
