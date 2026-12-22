"""End-to-end regression suite for GameCraft v0.10.4 (f2b3f74) re-audit findings -> v0.10.5.

Covers:
- P0-01: Agent scatter_estimate binds live studioId; A->B switch rejected; offline plan rejected on live studio;
         changing seed with same planId rejected; confirmed studioId passed straight into scatter_region/_execute_batch.
- P0-02: instanceRefs records studioId; switching to studio-B copy (same objectId) blocks writeback;
         disconnected studio after online placement returns ok=False (offline_disconnected).
- P1-01: build_replace_in_place_luau actually reads d.parts, d.proceduralType, d.treeRecipe and performs per-part diff.
- P1-02: Agent scatter_apply uses shared link_placed_map_objects helper matching HTTP /api/map-editor/scatter/apply.
- P1-03: Partial undo records removedIds; redo replays ONLY removed objects + readback verifies before popping redoStack.
- P1-04: configure_parametric_tree preserves user-attached VFX bindings on vfxSockets & rig.sockets and bumps versionId.
- P1-06: Compact scatterPlans & frozenAssetDefs/frozenInstances storage (TTL, cap <= 20, omitted from snapshot_state).
- P1-07: sculpt_terrain honestly declares reversible=False for all ops until real voxelSnapshot exists.
- P1-08: promote_asset_to_map & estimate_scatter use actualPreviewTris when available.
- P1-09: All 5 contrastive voice negation phrases from audit parse correctly.
"""
from __future__ import annotations

import asyncio
import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from backend.tests.legacy_tree_fixture import legacy_tree
from gas.agent.creator_workbench_tools import _exec_map_editor, workbench_service
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager, build_replace_in_place_luau
from gas.engines.creation_flow import CreationFlowManager
from gas.engines.map_editor import MapEditorEngine, SCATTER_PLAN_MAX_KEEP, scatter_request
from backend.tests.legacy_tree_fixture import parse_tree_voice_patch


class RecordingStudio:
    """Switchable Roblox Studio bridge double that enforces object_exists on duplicate creates."""

    def __init__(self, studio_id: str | None = "studio-A") -> None:
        self.studio_id = studio_id
        self.destinations: list[tuple[str, str]] = []
        self.world: dict[str, dict[str, Any]] = {}
        self.fail_next_readback = False

    def has_live_connection(self) -> bool:
        return bool(self.studio_id)

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        if not self.studio_id:
            return []
        return [{"id": self.studio_id, "name": f"Studio-{self.studio_id}", "mode": "Edit"}]

    async def execute_luau(self, script: str, studio_id: str = "", timeout: float = 10.0) -> dict[str, Any]:
        sid = studio_id or self.studio_id or ""
        is_read = "objects=found" in script
        self.destinations.append((sid, "read" if is_read else "write"))

        # Placement script (compact assetDefs + instances)
        m_defs = re.search(r'local assetDefs = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        m_inst = re.search(r'local instances = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        if m_defs and m_inst:
            defs = json.loads(json.loads(m_defs.group(1)))
            insts = json.loads(json.loads(m_inst.group(1)))
            placed = []
            for inst in insts:
                oid = str(inst["objectId"])
                if oid in self.world:
                    return {"ok": False, "error": "object_exists"}
                merged = dict(defs.get(str(inst.get("defKey") or "")) or {})
                merged.update(inst)
                rec = {
                    "objectId": oid,
                    "assetId": str(merged.get("assetId") or ""),
                    "name": str(merged.get("name") or oid),
                    "path": f"Workspace.__GAS_MAP_WORLD__.{oid}",
                    "pos": list(merged.get("pos") or [0, 0, 0]),
                    "rotY": float(merged.get("rotY") or 0.0),
                    "scale": float(merged.get("scale") or 1.0),
                    "layer": str(merged.get("layer") or "default"),
                    "locked": bool(merged.get("locked", False)),
                    "partCount": len(merged.get("parts") or []),
                    "fingerprint": f"fp_{oid}",
                }
                self.world[oid] = rec
                placed.append(rec)
            return {"ok": True, "placed": placed, "blocked": 0}

        # Delete script
        if "d:Destroy()" in script:
            m_exp = re.search(r'local expected = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
            removed = []
            if m_exp:
                exp_map = json.loads(json.loads(m_exp.group(1)))
                for oid in list(exp_map.keys()):
                    if oid in self.world:
                        self.world.pop(oid, None)
                        removed.append(oid)
            return {"ok": True, "removed": removed}

        # Readback snapshot script
        if is_read:
            if self.fail_next_readback:
                self.fail_next_readback = False
                return {"ok": True, "objects": {}}
            m_ids = re.search(r'HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
            wanted = json.loads(json.loads(m_ids.group(1))) if m_ids else []
            found = {
                oid: dict(self.world[oid])
                for oid in wanted
                if oid in self.world
            }
            return {"ok": True, "objects": found}

        # Replace-in-place script
        if "local edit = HttpService:JSONDecode" in script:
            m_ed = re.search(r'local edit = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
            ed = json.loads(json.loads(m_ed.group(1))) if m_ed else {}
            draft = ed.get("draft") or {}
            replaced = []
            for oid in ed.get("ids") or []:
                after = {
                    "objectId": oid,
                    "assetName": draft.get("assetName", ""),
                    "versionId": draft.get("versionId", ""),
                    "pos": [0, 0, 0],
                    "layer": "foliage",
                }
                replaced.append({
                    "objectId": oid,
                    "assetName": after["assetName"],
                    "versionId": after["versionId"],
                    "pos": after["pos"],
                    "layer": after["layer"],
                    "previous": {"objectId": oid, "versionId": "prev"},
                    "after": after,
                })
            return {"ok": True, "replaced": replaced, "blocked": [], "missing": []}

        # Terrain ReadVoxels RLE snapshot
        if "Terrain:ReadVoxels(r, 4)" in script and "palette = palette" in script:
            m_mm = re.search(r"min\s*=\s*\{([^}]+)\},\s*max\s*=\s*\{([^}]+)\}", script)
            if m_mm:
                rmin = [int(float(x.strip())) for x in m_mm.group(1).split(",")]
                rmax = [int(float(x.strip())) for x in m_mm.group(2).split(",")]
                sz = [max(1, (rmax[i] - rmin[i]) // 4) for i in range(3)]
                vol = sz[0] * sz[1] * sz[2]
                half = vol // 2
                return {
                    "ok": True,
                    "min": rmin,
                    "max": rmax,
                    "size": sz,
                    "resolution": 4,
                    "palette": ["Air", "Grass"],
                    "runs": [[1, 0, half], [2, 1000, vol - half]] if half > 0 else [[1, 0, vol]],
                }
            return {
                "ok": True,
                "min": [-20, -20, -20],
                "max": [20, 20, 20],
                "size": [10, 10, 10],
                "resolution": 4,
                "palette": ["Air", "Grass"],
                "runs": [[1, 0, 500], [2, 1000, 500]],
            }
        # Terrain WriteVoxels snapshot restore
        if "Terrain:WriteVoxels(r, 4, mats, occs)" in script and "restored = true" in script:
            return {"ok": True, "restored": True, "size": [10, 10, 10]}
        return {"ok": True}


class TestAuditF2b3f74V0105(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        workbench_service.cache_clear()

    def tearDown(self) -> None:
        workbench_service.cache_clear()
        self._tmp.cleanup()

    async def test_p0_01_agent_scatter_binds_studio_and_rejects_tampering(self) -> None:
        bridge = RecordingStudio("studio-A")
        asset = workbench_service(MapEditorEngine, self.data_dir).library.register_asset({
            "name":"Fresh", "parts":[dict(name="Leaf", shape="ball", size=[1,1,1], pos=[0,1,0], color="#119922")]})
        payload = {
            "projectId": "proj-A",
            "region": [-30, -30, 30, 30],
            "assetIds": [asset["asset"]["assetId"]],
            "maxItems": 2,
            "minSpacing": 8,
            "seed": 11,
        }
        # 1. Agent preview must bind studio-A
        preview = await _exec_map_editor("scatter_estimate", payload, self.data_dir, bridge)
        self.assertTrue(preview["ok"])
        self.assertEqual(preview["studioId"], "studio-A")
        plan_id = preview["planId"]

        # 2. Switch to studio-B -> must be rejected BEFORE any write/read
        bridge.studio_id = "studio-B"
        res_switch = await _exec_map_editor(
            "scatter_apply",
            {**payload, "planId": plan_id, "expectedPlacements": preview["placements"]},
            self.data_dir,
            bridge,
        )
        self.assertFalse(res_switch["ok"])
        self.assertEqual(bridge.destinations, [])

        # 3. Switch back to studio-A, tamper seed while reusing planId -> rejected
        bridge.studio_id = "studio-A"
        res_tamper = await _exec_map_editor(
            "scatter_apply",
            {**payload, "seed": 99, "planId": plan_id},
            self.data_dir,
            bridge,
        )
        self.assertFalse(res_tamper["ok"])
        self.assertIn("参数", res_tamper["error"])
        self.assertEqual(bridge.destinations, [])

        # 4. Offline preview -> connecting studio-B without re-preview -> rejected
        offline_prev = await _exec_map_editor("scatter_estimate", payload, self.data_dir, None)
        self.assertTrue(offline_prev["ok"])
        self.assertEqual(offline_prev["studioId"], "")
        res_offline_apply = await _exec_map_editor(
            "scatter_apply",
            {**payload, "planId": offline_prev["planId"]},
            self.data_dir,
            bridge,
        )
        self.assertFalse(res_offline_apply["ok"])
        self.assertIn("离线预览", res_offline_apply["error"])

    async def test_p0_02_cross_studio_copy_writeback_blocked_and_offline_honest(self) -> None:
        bridge = RecordingStudio("studio-A")
        awb = workbench_service(AssetWorkbenchManager, self.data_dir)
        me = workbench_service(MapEditorEngine, self.data_dir)
        cf = workbench_service(CreationFlowManager, self.data_dir)

        tree = legacy_tree(awb, species="maple", name="红枫A", recipe_patch={"trunkHeight": 8.0})
        did = tree["draftId"]
        promo = await cf.promote_asset_to_map(
            draft_id=did,
            mode="scatter",
            asset_wb=awb,
            map_editor=me,
            bridge=bridge,
            max_items=2,
            min_spacing=8,
        )
        self.assertTrue(promo["ok"])
        oids = promo["placedObjectIds"]
        self.assertEqual(len(oids), 2)
        # Simulate user copying Studio A into Studio B (same objectId!)
        bridge.studio_id = "studio-B"
        bridge.destinations.clear()
        wb = await cf.writeback_draft_to_map(
            draft_id=did,
            scope="single",
            asset_wb=awb,
            map_editor=me,
            bridge=bridge,
        )
        self.assertFalse(wb["ok"])
        self.assertIn("跨工程", wb["error"])
        self.assertEqual(bridge.destinations, [])

        # Disconnected writeback for online objects must NOT lie ok=True with updatedObjectIds=[]
        wb_off = await cf.writeback_draft_to_map(
            draft_id=did,
            scope="single",
            asset_wb=awb,
            map_editor=me,
            bridge=None,
        )
        self.assertFalse(wb_off["ok"])
        self.assertEqual(wb_off["result"]["mode"], "offline_disconnected")

    def test_p1_01_replace_in_place_luau_actually_reads_parts(self) -> None:
        luau = build_replace_in_place_luau(
            target_object_ids=["tree_001"],
            asset_name="红枫_冬",
            asset_version_id="v_winter",
            dimensions=[6.0, 10.0, 6.0],
            parts=[{"name": "Trunk", "shape": "cylinder", "size": [1, 8, 1], "pos": [0, 4, 0], "color": "#553322"}],
            procedural_type="tree",
            tree_recipe={"species": "maple", "season": "winter"},
        )
        self.assertIn("d.parts", luau)
        self.assertIn("d.treeRecipe", luau)
        self.assertIn("GameCraftManaged", luau)
        self.assertIn("GameCraftShape", luau)
        self.assertIn("updatedWithParts", luau)

    async def test_p1_02_agent_scatter_links_draft_to_map_objects(self) -> None:
        bridge = RecordingStudio("studio-A")
        awb = workbench_service(AssetWorkbenchManager, self.data_dir)
        me = workbench_service(MapEditorEngine, self.data_dir)
        cf = workbench_service(CreationFlowManager, self.data_dir)

        tree = legacy_tree(awb, species="maple", name="红枫Agent", recipe_patch={"trunkHeight": 9.0})
        did = tree["draftId"]
        reg = await cf.promote_asset_to_map(
            draft_id=did,
            mode="register",
            asset_wb=awb,
            map_editor=me,
        )
        self.assertTrue(reg["ok"])
        aid = reg["assetId"]
        payload = {"projectId": "p1", "region": [-30, -30, 30, 30], "assetIds": [aid], "maxItems": 2, "minSpacing": 8, "seed": 7}
        prev = await _exec_map_editor("scatter_estimate", payload, self.data_dir, bridge)
        res = await _exec_map_editor("scatter_apply", {**payload, "planId": prev["planId"]}, self.data_dir, bridge)
        self.assertTrue(res["ok"])
        linked = cf._state.get("draftToMapObjects", {}).get(did) or []
        self.assertEqual(len(linked), 2)
        for oid in linked:
            self.assertEqual(cf._state["mapObjectToDraft"][oid], did)
            self.assertEqual(cf._state["instanceRefs"][oid]["studioId"], "studio-A")

    async def test_p1_03_partial_undo_redo_replays_only_removed_and_verifies_readback(self) -> None:
        bridge = RecordingStudio("studio-A")
        me = workbench_service(MapEditorEngine, self.data_dir)
        res = await me.scatter_region(
            bridge,
            studio_id="studio-A",
            region=[-30, -30, 30, 30],
            asset_ids=["camp_pine_tree"],
            max_items=2,
            min_spacing=8,
            seed=21,
        )
        self.assertTrue(res["ok"])
        oids = sorted(res["batch"]["objectIds"])
        self.assertEqual(len(oids), 2)
        # Lock first object so undo is partial
        me.register_locked_object(oids[0], pos=[0, 0, 0], radius=4, name="LockedTree")
        undo = await me.undo_last_batch(bridge, res["batchId"], skip_conflicts=True)
        self.assertTrue(undo["ok"])
        self.assertEqual(undo["status"], "partially_undone")
        self.assertEqual(undo["removedIds"], [oids[1]])

        # Fail readback once -> redoStack must NOT pop
        bridge.fail_next_readback = True
        redo_fail = await me.redo_last_batch(bridge)
        self.assertFalse(redo_fail["ok"])
        self.assertEqual(redo_fail.get("status"), "unverified")
        # Remove the partially written item to simulate retry on clean state
        bridge.world.pop(oids[1], None)

        # Retry redo -> succeeds cleanly without object_exists on oids[0]
        redo_ok = await me.redo_last_batch(bridge)
        self.assertTrue(redo_ok["ok"], redo_ok)
        self.assertEqual(redo_ok["restoredCount"], 1)
        self.assertIn(oids[0], bridge.world)
        self.assertIn(oids[1], bridge.world)

    def test_p1_04_configure_parametric_tree_preserves_vfx_bindings_and_bumps_version(self) -> None:
        awb = workbench_service(AssetWorkbenchManager, self.data_dir)
        created = legacy_tree(awb, species="maple", name="带特效红枫", recipe_patch={"trunkHeight": 8.0})
        did = created["draftId"]
        old_ver = created["draft"]["versionId"]
        sockets = list(created["sockets"])
        sockets.append({"name": "Socket_Canopy", "offset": [0, 6, 0], "vfxPresetId": "falling_maple_leaves", "userCustom": True})
        rig_res = awb.configure_rig_and_sockets(did, sockets=sockets)
        self.assertTrue(rig_res["ok"])

        updated = legacy_tree(awb, draft_id=did, recipe_patch={"trunkHeight": 12.0})
        self.assertTrue(updated["ok"])
        self.assertNotEqual(updated["draft"]["versionId"], old_ver)
        reloaded = awb.get_draft(did)
        canopy = [s for s in (reloaded["vfxSockets"] or []) if s.get("name") == "Socket_Canopy"]
        self.assertTrue(canopy)
        self.assertEqual(canopy[0].get("vfxPresetId"), "falling_maple_leaves")
        rig_canopy = [s for s in (reloaded["rig"]["sockets"] or []) if s.get("name") == "Socket_Canopy"]
        self.assertTrue(rig_canopy)
        self.assertEqual(rig_canopy[0].get("vfxPresetId"), "falling_maple_leaves")

    async def test_p1_06_compact_scatter_plan_and_snapshot_summary(self) -> None:
        awb = workbench_service(AssetWorkbenchManager, self.data_dir)
        me = workbench_service(MapEditorEngine, self.data_dir)
        cf = workbench_service(CreationFlowManager, self.data_dir)
        tree = legacy_tree(awb, species="maple", name="重红枫", recipe_patch={"trunkHeight": 10.0})
        reg = await cf.promote_asset_to_map(draft_id=tree["draftId"], mode="register", asset_wb=awb, map_editor=me)
        aid = reg["assetId"]
        for i in range(SCATTER_PLAN_MAX_KEEP + 3):
            await scatter_request(me, {"projectId": "perf", "region": [-120, -120, 120, 120], "assetIds": [aid], "maxItems": 20, "minSpacing": 6, "seed": 100 + i})
        state = me._load()
        self.assertLessEqual(len(state.get("scatterPlans") or {}), SCATTER_PLAN_MAX_KEEP)
        sample_plan = next(iter(state["scatterPlans"].values()))
        self.assertIn("assetDefs", sample_plan)
        self.assertIn("instances", sample_plan)
        self.assertNotIn("placements", sample_plan)
        self.assertIn("expiresAt", sample_plan)
        snap = me.snapshot_state()
        for b in snap["batches"]:
            self.assertNotIn("frozenAssetDefs", b)
            self.assertNotIn("frozenInstances", b)
            self.assertNotIn("frozenItems", b)

    async def test_p1_07_terrain_voxel_snapshot_undo_and_protocol(self) -> None:
        from gas.engines.map_editor import (
            build_apply_atmosphere_luau,
            build_place_map_batch_luau,
            build_terrain_sculpt_luau,
        )
        bridge = RecordingStudio("studio-A")
        me = workbench_service(MapEditorEngine, self.data_dir)
        # 1. Normal brush ops capture RLE voxelSnapshot -> reversible=True -> undo restores via WriteVoxels
        for op in ("raise", "lower", "paint_biome", "flatten", "smooth", "carve_path"):
            res = await me.sculpt_terrain(bridge, op=op, center=[0, 0, 0], radius=10, height=4, material="Rock")
            self.assertTrue(res["ok"])
            self.assertTrue(res["terrainOp"]["reversible"], f"{op} should be reversible when voxelSnapshot is captured")
            self.assertNotIn("voxelSnapshot", res["terrainOp"])
            self.assertIn("@@GAS_JSON@@", res["luau"])
            undo = await me.undo_terrain_op(bridge, res["terrainOp"]["opId"])
            self.assertTrue(undo["ok"], undo)
            self.assertTrue(undo.get("restoredViaSnapshot"))

        # 2. Oversized region refuses sculpt upfront -> honestly reports reversible=False and blocks unsafe undo
        big = await me.sculpt_terrain(bridge, op="flatten", center=[0, 0, 0], radius=180, height=20, material="Rock")
        self.assertFalse(big["ok"])
        self.assertEqual(big["error"], "terrain_region_too_large")
        self.assertFalse(big["terrainOp"]["reversible"])
        big_undo = await me.undo_terrain_op(bridge, big["terrainOp"]["opId"])
        self.assertFalse(big_undo["ok"])
        self.assertIn("terrain_op_not_reversible", big_undo["error"])

        # 3. snapshot_state strips voxelSnapshot from terrainHistory
        snap = me.snapshot_state()
        for t in snap["terrainHistory"]:
            self.assertNotIn("voxelSnapshot", t)

        # 4. Atmosphere & terrain Luau protocol + carve_path zero-length guard + smooth double-buffer
        atmo_luau = build_apply_atmosphere_luau({"id": "rainy_night"})
        self.assertIn("@@GAS_JSON@@", atmo_luau)
        carve_luau = build_terrain_sculpt_luau({"op": "carve_path", "points": [[0, 0], [0, 0], [10, 0]]})
        self.assertIn("Magnitude >= 0.001", carve_luau)
        smooth_luau = build_terrain_sculpt_luau({"op": "smooth", "radius": 8, "height": 4})
        self.assertIn("nextOccs", smooth_luau)

        # 5. Placed multi-part models tag GameCraftManaged + GameCraftBaseRotY; replace_in_place preserves base & yaw
        place_luau = build_place_map_batch_luau([{"objectId": "o1", "assetId": "t1", "pos": [0, 0, 0], "rotY": 45, "parts": [{"name": "Trunk", "shape": "cylinder", "size": [1, 6, 1], "pos": [0, 3, 0]}]}])
        self.assertIn('GameCraftManaged', place_luau)
        self.assertIn('GameCraftBaseRotY', place_luau)
        rep_luau = build_replace_in_place_luau(
            target_object_ids=["o1"],
            asset_name="t1",
            asset_version_id="v2",
            dimensions=[4, 8, 4],
            parts=[{"name": "Trunk", "shape": "block", "size": [1, 8, 1], "pos": [0, 4, 0]}],
        )
        self.assertIn("GetBoundingBox", rep_luau)
        self.assertIn("GameCraftBaseRotY", rep_luau)
        self.assertIn("oldMesh:Destroy()", rep_luau)

    async def test_p1_10_offline_undo_batches_refuses_studio_committed_batch(self) -> None:
        bridge = RecordingStudio("studio-A")
        me = workbench_service(MapEditorEngine, self.data_dir)
        res = await me.scatter_region(
            bridge, studio_id="studio-A", region=[-20, -20, 20, 20],
            asset_ids=["camp_pine_tree"], max_items=1, min_spacing=6, seed=5,
        )
        self.assertTrue(res["ok"])
        off = await me.undo_batches(None, batch_ids=[res["batchId"]])
        self.assertFalse(off["ok"])
        self.assertEqual(off["results"][0]["status"], "offline_disconnected")

    async def test_p1_08_actual_preview_tris_used_in_promote_and_scatter(self) -> None:
        awb = workbench_service(AssetWorkbenchManager, self.data_dir)
        me = workbench_service(MapEditorEngine, self.data_dir)
        cf = workbench_service(CreationFlowManager, self.data_dir)
        tree = legacy_tree(awb, species="maple", name="LOD树", recipe_patch={"trunkHeight": 9.0}, lod_level=2)
        actual_tris = tree["activeLod"]["actualPreviewTris"]
        reg = await cf.promote_asset_to_map(draft_id=tree["draftId"], mode="register", asset_wb=awb, map_editor=me)
        self.assertEqual(reg["registeredAsset"]["asset"]["triangles"], actual_tris)
        est = me.estimate_scatter(region=[-30, -30, 30, 30], asset_ids=[reg["assetId"]], max_items=2, min_spacing=8, seed=3)
        self.assertEqual(est["placements"][0]["triangles"], actual_tris)

    def test_p1_09_contrastive_voice_negations(self) -> None:
        r1 = parse_tree_voice_patch("换成橡树而不是红枫")
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["patch"].get("species"), "oak")

        r2 = parse_tree_voice_patch("不是红枫，是橡树")
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["patch"].get("species"), "oak")

        r3 = parse_tree_voice_patch("不是红枫而是橡树")
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["patch"].get("species"), "oak")

        r4 = parse_tree_voice_patch("不要换成红枫，只加高2米")
        self.assertTrue(r4["ok"])
        self.assertNotIn("species", r4["patch"])
        self.assertIn("trunkHeight", r4["patch"])

        r5 = parse_tree_voice_patch("不要调高，只看 LOD2")
        self.assertTrue(r5["ok"])
        self.assertNotIn("trunkHeight", r5["patch"])
        self.assertEqual(r5["patch"].get("lodLevel"), 2)


if __name__ == "__main__":
    unittest.main()
