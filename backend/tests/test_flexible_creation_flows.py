from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from gas.agent.creator_workbench_tools import CREATOR_WORKBENCH_TOOL_NAMES, execute_creator_workbench_tool
from gas.agent.domain_workflows import (
    _should_insert_stage_0,
    build_domain_workflow_prompt,
    classify_creation_entry_mode,
    classify_workflow_domain,
)
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager, VfxWorkbenchManager
from gas.engines.creation_flow import CREATION_ENTRY_MODES, CreationFlowManager
from gas.engines.map_editor import MapEditorEngine


class TestFlexibleCreationFlows(unittest.TestCase):
    def test_five_entry_modes_and_stage0_non_blocking(self):
        # 1. Explicit direct 3D map bypasses Stage 0
        need_s0, reason = _should_insert_stage_0(
            "map_level",
            "不用先画效果图，直接做出一个3D森林营地地图场景给我看一下",
            has_reference=False,
        )
        self.assertFalse(need_s0)
        self.assertEqual(reason, "direct_3d_bypass")
        self.assertEqual(
            classify_creation_entry_mode("不用先画效果图，直接做出一个3D森林营地地图场景给我看一下", "map_level"),
            "direct_3d_map",
        )

        # 2. Standalone prop/tree direct 3D bypasses Stage 0
        need_s0_prop, reason_prop = _should_insert_stage_0(
            "scene_prop_foliage",
            "先做一个3D古松树模型看看",
            has_reference=False,
        )
        self.assertFalse(need_s0_prop)
        self.assertEqual(reason_prop, "direct_3d_bypass")
        self.assertEqual(
            classify_creation_entry_mode("先做一个3D古松树模型看看", "scene_prop_foliage"),
            "standalone_prop_asset",
        )

        # 3. Standalone character entry mode
        self.assertEqual(
            classify_creation_entry_mode("独立做一个赛博骑士角色模型", "character_outfit"),
            "standalone_character",
        )

        # 4. Local refinement bypasses Stage 0
        need_s0_loc, reason_loc = _should_insert_stage_0(
            "map_level",
            "把这棵树拉进建模工作台精修再原位写回",
            has_reference=False,
            has_picks=True,
        )
        self.assertFalse(need_s0_loc)
        self.assertEqual(reason_loc, "local_refinement_bypass")
        self.assertEqual(
            classify_creation_entry_mode("把这棵树拉进建模工作台精修再原位写回", "map_level", has_picks=True),
            "local_refinement",
        )

        # 5. Concept-first still inserts Stage 0 when requested or no direct-3D skip
        need_s0_cf, reason_cf = _should_insert_stage_0(
            "map_level",
            "建一张古风小镇地图",
            has_reference=False,
        )
        self.assertTrue(need_s0_cf)
        self.assertEqual(reason_cf, "missing_ref")

        info = classify_workflow_domain("不用效果图，直接做一个3D营地地图场景给我看一下")
        self.assertEqual(info.get("creationEntryMode"), "direct_3d_map")
        prompt = build_domain_workflow_prompt(info, user_text="不用效果图，直接做一个3D营地地图场景给我看一下")
        self.assertIn("direct_3d_map", prompt)

    def test_bidirectional_asset_map_vfx_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            cf = CreationFlowManager(data_dir)
            me = MapEditorEngine(data_dir)
            aw = AssetWorkbenchManager(data_dir)
            vw = VfxWorkbenchManager(data_dir)

            self.assertEqual(len(CREATION_ENTRY_MODES), 5)
            started = cf.start_flow(
                entry_mode="standalone_prop_asset",
                prompt="做一棵古松树并撒播成林",
                recipe={"species": "pine", "canopyLayers": 4},
                seed=77,
            )
            self.assertTrue(started["ok"])
            self.assertEqual(started["flow"]["seed"], 77)

            # 1. Create standalone draft
            draft = aw.create_asset_draft(name="AncientPine", category="foliage", dimensions=[3.0, 8.0, 3.0])
            did = draft["draftId"]

            # 2. Promote draft to map (single place)
            placed = asyncio.run(
                cf.promote_asset_to_map(
                    draft_id=did,
                    map_editor=me,
                    asset_wb=aw,
                    mode="place",
                    position=[10.0, 0.0, -5.0],
                    recipe={"species": "pine"},
                    seed=77,
                )
            )
            self.assertTrue(placed["ok"])
            self.assertEqual(len(placed["placedObjectIds"]), 1)
            oid = placed["placedObjectIds"][0]

            # 3. Promote same draft via scatter mode
            scattered = asyncio.run(
                cf.promote_asset_to_map(
                    draft_id=did,
                    map_editor=me,
                    asset_wb=aw,
                    mode="scatter",
                    region=[-20.0, -20.0, 20.0, 20.0],
                    max_items=4,
                    min_spacing=8.0,
                    seed=77,
                )
            )
            self.assertTrue(scattered["ok"])
            self.assertGreaterEqual(len(scattered["placedObjectIds"]), 1)

            # 4. Extract map object back to workbench (should reuse linked draft)
            extracted = cf.extract_map_object_to_workbench(object_id=oid, map_editor=me, asset_wb=aw)
            self.assertTrue(extracted["ok"])
            self.assertTrue(extracted["reused"])
            self.assertEqual(extracted["draftId"], did)

            # 5. Modify material in workbench & writeback to map
            aw.update_material_profile(did, base_color="#2d5a27", roughness=0.75)
            wb_res = asyncio.run(
                cf.writeback_draft_to_map(draft_id=did, map_editor=me, asset_wb=aw, scope="single", target_object_ids=[oid])
            )
            self.assertTrue(wb_res["ok"])
            self.assertEqual(me._state["objects"][oid]["colorHex"], "#2d5a27")

            # 6. Lock protection prevents writeback
            me._state["objects"][oid]["locked"] = True
            me._save()
            locked_res = asyncio.run(
                cf.writeback_draft_to_map(draft_id=did, map_editor=me, asset_wb=aw, scope="single", target_object_ids=[oid])
            )
            self.assertFalse(locked_res["ok"])
            self.assertEqual(locked_res["error"], "map_object_locked")

            # 7. Attach VFX to draft and sync to linked map objects
            vfx = vw.create_vfx_preset(name="PineFireflies", layers=[{"type": "particle", "params": {"rate": 8.0, "lifetime": 1.2}}])
            vid = vfx["vfxId"]
            sync_res = asyncio.run(
                cf.attach_vfx_and_sync(
                    vfx_id=vid,
                    draft_id=did,
                    socket_name="Socket_Canopy",
                    propagate_to_map=True,
                    vfx_wb=vw,
                    asset_wb=aw,
                    map_editor=me,
                )
            )
            self.assertTrue(sync_res["ok"])
            self.assertFalse(sync_res["studioApplied"])
            self.assertEqual(sync_res["syncedMapObjectIds"], [])
            self.assertIn(oid, sync_res["plannedMapObjectIds"])

            # 8. Retroactively bind concept art URL to flow
            bound = cf.bind_concept_to_flow(concept_urls=["docs/design/concepts/pine_v1.png"], target_draft_id=did)
            self.assertTrue(bound["ok"])
            self.assertIn("docs/design/concepts/pine_v1.png", bound["flow"]["links"]["conceptUrls"])

    def test_agent_tool_creation_flow_action(self):
        self.assertIn("creation_flow_action", CREATOR_WORKBENCH_TOOL_NAMES)
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            cat = asyncio.run(
                execute_creator_workbench_tool("creation_flow_action", {"action": "catalog"}, data_dir=data_dir)
            )
            self.assertTrue(cat["ok"])
            self.assertEqual(len(cat["entryModes"]), 5)

            st = asyncio.run(
                execute_creator_workbench_tool(
                    "creation_flow_action",
                    {"action": "start_flow", "payload": {"entryMode": "direct_3d_map", "prompt": "直出森林营地"}},
                    data_dir=data_dir,
                )
            )
            self.assertTrue(st["ok"])
            self.assertEqual(st["flow"]["entryMode"], "direct_3d_map")


if __name__ == "__main__":
    unittest.main()
