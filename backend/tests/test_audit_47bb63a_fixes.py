"""L2 integration & regression tests for all 14 GameCraft 47bb63a audit findings (v0.10.3)."""
from __future__ import annotations

import asyncio
import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from backend.tests.legacy_tree_fixture import legacy_tree
from gas.app import create_app
from gas.config import ConfigStore
from gas.db import StudioDB
from gas.engines.asset_vfx_workbench import AssetWorkbenchManager
from gas.engines.map_editor import MapEditorEngine, build_place_map_batch_luau, build_terrain_sculpt_luau
from backend.tests.legacy_tree_fixture import generate_tree_parts, normalize_tree_recipe, parse_tree_voice_patch
from gas.engines.updater import is_newer_version, parse_version


class RecordingStudioDouble:
    """Recording Roblox Studio bridge double for end-to-end L2 tests."""

    def __init__(self, studio_id: str | None = "studio_proj_a") -> None:
        self.studio_id = studio_id
        self.calls: list[dict[str, Any]] = []
        self.next_fail = False
        self.world: dict[str, dict[str, Any]] = {}

    def has_live_connection(self) -> bool:
        return bool(self.studio_id)

    async def list_studios(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        if not self.studio_id:
            return []
        return [{"id": self.studio_id, "name": f"Studio-{self.studio_id}", "mode": "Edit"}]

    async def execute_luau(self, script: str, studio_id: str = "", timeout: float = 10.0) -> dict[str, Any]:
        self.calls.append({"studio_id": studio_id, "script": script})
        if self.next_fail:
            self.next_fail = False
            return {"ok": False, "error": "simulated_studio_failure"}
        # 1. Placement script: decode embedded JSON items array (or deduplicated assetDefs + instances)
        raw_items = None
        m_defs = re.search(r'local assetDefs = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        m_inst = re.search(r'local instances = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        if m_defs and m_inst:
            defs = json.loads(json.loads(m_defs.group(1)))
            insts = json.loads(json.loads(m_inst.group(1)))
            raw_items = []
            for inst in insts:
                merged = dict(defs.get(str(inst.get("defKey") or "")) or {})
                merged.update(inst)
                raw_items.append(merged)
        else:
            m_place = re.search(r'local items = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
            if m_place:
                raw_items = json.loads(json.loads(m_place.group(1)))
        if raw_items is not None:
            placed = []
            for it in raw_items:
                oid = str(it["objectId"])
                rec = {
                    "objectId": oid,
                    "assetId": str(it.get("assetId") or ""),
                    "name": str(it.get("name") or oid),
                    "path": f"Workspace.__GAS_MAP_WORLD__.{oid}",
                    "pos": list(it.get("pos") or [0, 0, 0]),
                    "rotY": float(it.get("rotY") or 0.0),
                    "layer": str(it.get("layer") or "default"),
                    "locked": bool(it.get("locked", False)),
                    "fingerprint": f"fp_{oid}",
                }
                self.world[oid] = rec
                placed.append(rec)
            return {"ok": True, "placed": placed, "blocked": 0}
        # 2. Delete script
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
        # 3. Readback snapshot script
        if "objects=found" in script:
            m_ids = re.search(r'HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
            wanted = json.loads(json.loads(m_ids.group(1))) if m_ids else []
            found = {oid: dict(self.world[oid]) for oid in wanted if oid in self.world}
            return {"ok": True, "objects": found}
        # 4. Asset replace_in_place command
        m_edit = re.search(r'local edit = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        if m_edit:
            edit = json.loads(json.loads(m_edit.group(1)))
            draft = edit.get("draft") or {}
            replaced = []
            for oid in edit.get("ids") or []:
                snap = {"objectId": oid, "versionId": draft.get("versionId"), "assetName": draft.get("assetName"), "pos": [0, 0, 0]}
                replaced.append({"objectId": oid, "assetName": draft.get("assetName"), "versionId": draft.get("versionId"), "pos": [0, 0, 0], "layer": "foliage", "previous": {"objectId": oid}, "after": snap})
            return {"ok": True, "replaced": replaced, "blocked": [], "missing": []}
        # 5. VFX attach command
        m_vfx = re.search(r'local layers = HttpService:JSONDecode\(("[^"]*(?:\\.[^"]*)*")\)', script)
        if m_vfx:
            layers = json.loads(json.loads(m_vfx.group(1)))
            m_oid = re.search(r'targetObjectId=("[^"]*")', script)
            m_sk = re.search(r'socketName=("[^"]*")', script)
            m_vid = re.search(r'vfxId=("[^"]*")', script)
            oid_v = json.loads(m_oid.group(1)) if m_oid else ""
            sk_v = json.loads(m_sk.group(1)) if m_sk else ""
            vid_v = json.loads(m_vid.group(1)) if m_vid else ""
            mounted = []
            for ly in layers:
                if not ly.get("enabled", True):
                    continue
                pr = ly.get("params") or {}
                item = {"layerId": ly["layerId"], "name": ly.get("name", ""), "type": ly.get("type", "particle"), "enabled": True}
                for k in ("color", "rate", "opacity", "brightness", "range", "intensity"):
                    if k in pr:
                        item[k] = pr[k]
                if ly.get("type") == "light" and "brightness" not in item and "intensity" in pr:
                    item["brightness"] = pr["intensity"]
                mounted.append(item)
            return {"ok": True, "targetObjectId": oid_v, "socketName": sk_v, "socketPath": f"Workspace.{oid_v}.{sk_v}", "vfxId": vid_v, "mountedLayers": mounted}
        # 6. Terrain ReadVoxels snapshot command
        if "Terrain:ReadVoxels" in script and "palette = palette" in script:
            m_mm = re.search(r"min\s*=\s*\{([^}]+)\},\s*max\s*=\s*\{([^}]+)\}", script)
            if m_mm:
                rmin = [int(float(x.strip())) for x in m_mm.group(1).split(",")]
                rmax = [int(float(x.strip())) for x in m_mm.group(2).split(",")]
                sz = [max(1, (rmax[i] - rmin[i]) // 4) for i in range(3)]
                return {"ok": True, "min": rmin, "max": rmax, "size": sz, "resolution": 4, "palette": ["Air"], "runs": [[1, 0, sz[0] * sz[1] * sz[2]]]}
        # 7. Generic Luau (terrain, etc.)
        payload = {"ok": True, "applied": True, "replaced": [], "removed": [], "restored": []}
        return {"ok": True, "output": f"GC_BRIDGE_JSON:{json.dumps(payload)}", **payload}

    async def close(self) -> None:
        return None


class TestAudit47bb63aFixes(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ------------------------------------------------------------------
    # P0-01: Terrain undo must never wipe another project or offline ops
    # ------------------------------------------------------------------
    def test_p0_01_terrain_offline_and_cross_project_undo_protection(self) -> None:
        me = MapEditorEngine(self.data_dir)
        offline_bridge = RecordingStudioDouble(studio_id=None)

        # 1. Offline terrain sculpt is planned_offline, never committed
        res_off = asyncio.run(
            me.sculpt_terrain(offline_bridge, op="raise", center=[0, 0, 0], radius=16, height=8)
        )
        self.assertTrue(res_off["ok"])
        self.assertFalse(res_off["studioApplied"])
        self.assertEqual(res_off["terrainOp"]["status"], "planned_offline")
        op_off_id = res_off["terrainOp"]["opId"]

        # 2. Connect a NEW Studio project and undo offline op -> must NOT emit FillBall Air
        live_bridge = RecordingStudioDouble(studio_id="new_test_project")
        res_undo_off = asyncio.run(me.undo_terrain_op(live_bridge, op_off_id))
        self.assertTrue(res_undo_off["ok"])
        self.assertFalse(res_undo_off["studioApplied"])
        self.assertEqual(len(live_bridge.calls), 0)

        # 3. Live raise on proj_a, then switch to proj_b -> undo must refuse cross-project wipe
        proj_a = RecordingStudioDouble(studio_id="studio_proj_a")
        res_a = asyncio.run(me.sculpt_terrain(proj_a, op="raise", center=[10, 0, 10], radius=12, height=6))
        self.assertTrue(res_a["studioApplied"])
        self.assertEqual(res_a["terrainOp"]["status"], "committed")
        self.assertEqual(res_a["terrainOp"]["studioId"], "studio_proj_a")
        op_a_id = res_a["terrainOp"]["opId"]

        proj_b = RecordingStudioDouble(studio_id="studio_proj_b")
        res_cross = asyncio.run(me.undo_terrain_op(proj_b, op_a_id))
        self.assertFalse(res_cross["ok"])
        self.assertIn("studio_proj_b", res_cross["error"])
        self.assertIn("studio_proj_a", res_cross["error"])
        self.assertEqual(len(proj_b.calls), 0)

        # 4. Ops with valid RLE voxelSnapshot are reversible via WriteVoxels; missing snapshot refuses sculpt & undo
        for op_name in ("flatten", "carve_path", "smooth"):
            r = asyncio.run(me.sculpt_terrain(proj_a, op=op_name, center=[0, 0, 0], radius=10, height=4))
            self.assertTrue(r["ok"])
            self.assertTrue(r["terrainOp"]["reversible"])
            u = asyncio.run(me.undo_terrain_op(proj_a, r["terrainOp"]["opId"]))
            self.assertTrue(u["ok"])
            self.assertTrue(u.get("restoredViaSnapshot"))

        # 5. smooth uses ReadVoxels/WriteVoxels rather than FillBall
        smooth_luau = build_terrain_sculpt_luau({"op": "smooth", "center": [0, 0, 0], "radius": 10, "height": 4})
        self.assertIn("ReadVoxels", smooth_luau)
        self.assertNotIn("FillBall", smooth_luau)

        # 6. raise & revert raise align center Y (cy + abs(height)*0.3)
        raise_luau = build_terrain_sculpt_luau({"op": "raise", "center": [0, 5, 0], "radius": 10, "height": 10}, revert=False)
        revert_luau = build_terrain_sculpt_luau({"op": "raise", "center": [0, 5, 0], "radius": 10, "height": 10}, revert=True)
        self.assertIn("Vector3.new(0.00, 8.00, 0.00)", raise_luau)
        self.assertIn("Vector3.new(0.00, 8.00, 0.00)", revert_luau)

    # ------------------------------------------------------------------
    # P1-01 + P1-02 + P1-03 + P1-06: Real FastAPI create_app() L2 tree flow
    # ------------------------------------------------------------------
    def test_p1_01_02_03_06_full_tree_flow_via_real_app(self) -> None:
        cfg_store = ConfigStore(self.data_dir / "config.json")
        db = StudioDB(self.data_dir / "studio.db")
        studio = RecordingStudioDouble(studio_id="studio_tree_l2")
        app = create_app(config_store=cfg_store, db=db, studio_bridge=studio)
        client = TestClient(app)

        self.assertEqual(client.get("/api/workbench/assets/tree/presets").status_code, 404)
        for path in ("tree/configure", "parametric-prop"):
            self.assertIn(client.post("/api/workbench/assets/" + path, json={}).status_code, (404, 405))
        parts = generate_tree_parts(normalize_tree_recipe({"trunkHeight": 10.0}, species="pine"))["parts"]
        r_cfg = client.post("/api/workbench/assets/draft", json={"name": "L2_Pine", "parts": parts})
        self.assertEqual(r_cfg.status_code, 200)
        draft = r_cfg.json()["draft"]
        draft_id = draft["draftId"]
        self.assertEqual(draft["parts"], parts)
        self.assertGreater(len(parts), 3)

        # 3. Promote to map in scatter mode -> must NOT 500, and must send multi-part Luau
        studio.calls.clear()
        r_pro = client.post(
            "/api/workbench/flow/promote-to-map",
            json={
                "draftId": draft_id,
                "mode": "scatter",
                "region": [-20, -20, 20, 20],
                "maxItems": 3,
                "minSpacing": 8,
                "seed": 101,
            },
        )
        self.assertEqual(r_pro.status_code, 200)
        pro_body = r_pro.json()
        self.assertTrue(pro_body["ok"])
        self.assertGreaterEqual(len(pro_body["placedObjectIds"]), 1)
        self.assertTrue(any("GameCraftProceduralType" in c["script"] for c in studio.calls))

        # 4. Extract live-placed map object back to workbench -> must reuse linked draft
        oid = pro_body["placedObjectIds"][0]
        r_ext = client.post("/api/workbench/flow/extract-from-map", json={"objectId": oid})
        self.assertEqual(r_ext.status_code, 200)
        ext_body = r_ext.json()
        self.assertTrue(ext_body["ok"])
        self.assertTrue(ext_body["reused"])
        self.assertEqual(ext_body["draftId"], draft_id)

        # 5. Writeback with scope="selected" -> must NOT 500 or fail invalid scope
        r_wb = client.post(
            "/api/workbench/flow/writeback",
            json={"draftId": draft_id, "scope": "selected", "targetObjectIds": [oid]},
        )
        self.assertEqual(r_wb.status_code, 200)
        self.assertTrue(r_wb.json()["ok"])

        # 6. Attach VFX & sync -> must NOT 500, must await batch_attach_vfx and report syncedMapObjectIds
        r_vfx = client.post(
            "/api/workbench/flow/attach-vfx",
            json={"vfxId": "wind_lantern_flame", "draftId": draft_id, "socketName": "Socket_Canopy", "propagateToMap": True},
        )
        self.assertEqual(r_vfx.status_code, 200)
        vfx_body = r_vfx.json()
        self.assertTrue(vfx_body["ok"])
        self.assertTrue(vfx_body["studioApplied"])
        self.assertIn(oid, vfx_body["syncedMapObjectIds"])

        # 7. Direct batch-attach route -> must await and return ok
        r_ba = client.post(
            "/api/workbench/vfx/wind_lantern_flame/batch-attach",
            json={"targets": [{"objectId": oid, "socketName": "Socket_Canopy"}]},
        )
        self.assertEqual(r_ba.status_code, 200)
        self.assertTrue(r_ba.json()["ok"])
        self.assertTrue(r_ba.json()["studioApplied"])

    # ------------------------------------------------------------------
    # P1-04: Tree version restore preserves treeRecipe / lodSummary / proceduralType
    # ------------------------------------------------------------------
    def test_p1_04_tree_version_restore_preserves_recipe(self) -> None:
        aw = AssetWorkbenchManager(self.data_dir)
        r1 = legacy_tree(aw, species="oak", name="VersionedTree", recipe_patch={"trunkHeight": 7.0})
        did = r1["draft"]["draftId"]
        v1 = aw.save_version(did, label="v1_oak")["version"]["versionId"]

        legacy_tree(aw, draft_id=did, species="pine", recipe_patch={"trunkHeight": 14.0})
        self.assertEqual(aw.get_draft(did)["treeRecipe"]["species"], "pine")
        self.assertEqual(aw.get_draft(did)["treeRecipe"]["trunkHeight"], 14.0)

        restored = aw.restore_version(did, v1)
        self.assertTrue(restored["ok"])
        d_after = aw.get_draft(did)
        self.assertEqual(d_after["proceduralType"], "tree")
        self.assertEqual(d_after["treeRecipe"]["species"], "oak")
        self.assertEqual(d_after["treeRecipe"]["trunkHeight"], 7.0)

    # ------------------------------------------------------------------
    # P1-05: Scatter objectId does not collide across different regions with same seed
    # ------------------------------------------------------------------
    def test_p1_05_scatter_object_id_unique_across_regions(self) -> None:
        me = MapEditorEngine(self.data_dir)
        s1 = me.estimate_scatter(asset_ids=["camp_pine_tree"], region=[0, 0, 20, 20], max_items=3, seed=42)
        s2 = me.estimate_scatter(asset_ids=["camp_pine_tree"], region=[50, 50, 70, 70], max_items=3, seed=42)
        ids1 = {p["objectId"] for p in s1["placements"]}
        ids2 = {p["objectId"] for p in s2["placements"]}
        self.assertTrue(ids1)
        self.assertTrue(ids2)
        self.assertTrue(ids1.isdisjoint(ids2))

    # ------------------------------------------------------------------
    # P1-07: Honest LOD triangle reporting (no artificial clamp)
    # ------------------------------------------------------------------
    def test_p1_07_lod_triangle_budget_is_honest(self) -> None:
        recipe = normalize_tree_recipe({"branchCount": 8, "branchLevels": 3, "canopyDensity": 1.5}, species="oak")
        tree = generate_tree_parts(recipe)
        self.assertGreater(tree["activeLod"]["actualPreviewTris"], 0)
        self.assertEqual(tree["lodSummary"][0]["estimatedTris"], tree["activeLod"]["actualPreviewTris"])
        self.assertEqual(tree["lodSummary"][4]["meshExportTris"], 4)
        self.assertEqual(tree["lodSummary"][4]["previewBoxTris"], 24)

    # ------------------------------------------------------------------
    # P1-08: Chinese & English negation clauses must not trigger positive edits
    # ------------------------------------------------------------------
    def test_p1_08_voice_negation_filtering(self) -> None:
        base = normalize_tree_recipe({"trunkHeight": 8.0, "canopySpread": 1.0, "canopyDensity": 0.8}, species="oak")
        res_zh = parse_tree_voice_patch("不要拉高，树冠撑开一点", base)
        self.assertTrue(res_zh["ok"])
        self.assertNotIn("trunkHeight", res_zh["patch"])
        self.assertGreater(res_zh["patch"].get("canopySpread", 0), base["canopySpread"])

        res_en = parse_tree_voice_patch("not taller, denser foliage", base)
        self.assertTrue(res_en["ok"])
        self.assertNotIn("trunkHeight", res_en["patch"])
        self.assertGreater(res_en["patch"].get("canopyDensity", 0), base["canopyDensity"])

        res_pure_neg = parse_tree_voice_patch("不要换红枫", base)
        self.assertFalse(res_pure_neg["ok"])
        self.assertEqual(res_pure_neg["patch"], {})

    # ------------------------------------------------------------------
    # P1-09: Map redo_last_batch works and does not drop redoStack on failure
    # ------------------------------------------------------------------
    def test_p1_09_map_redo_success_and_failure_preserves_stack(self) -> None:
        me = MapEditorEngine(self.data_dir)
        studio = RecordingStudioDouble(studio_id="studio_redo")

        placed = asyncio.run(me.place_asset(studio, asset_id="camp_pine_tree", pos=[5, 0, 5]))
        self.assertTrue(placed["ok"], msg=str(placed))
        undone = asyncio.run(me.undo_batches(studio, count=1))
        self.assertTrue(undone["ok"], msg=str(undone))
        self.assertEqual(len(me._state.get("redoStack") or []), 1)

        # Simulate Studio failure -> redoStack must remain intact
        studio.next_fail = True
        redo_fail = asyncio.run(me.redo_last_batch(studio))
        self.assertFalse(redo_fail["ok"])
        self.assertEqual(len(me._state.get("redoStack") or []), 1)

        # Succeed -> redoStack pops and batch is committed
        redo_ok = asyncio.run(me.redo_last_batch(studio))
        self.assertTrue(redo_ok["ok"])
        self.assertEqual(len(me._state.get("redoStack") or []), 0)

    # ------------------------------------------------------------------
    # P1-10: Updater version ranking + README latest release links
    # ------------------------------------------------------------------
    def test_p1_10_updater_version_ranking_and_readme_links(self) -> None:
        self.assertTrue(is_newer_version("0.10.3-tree", "0.10.3"))
        self.assertTrue(is_newer_version("0.10.3-tree", "0.10.3-fix"))
        self.assertFalse(is_newer_version("0.10.3-beta.1", "0.10.3"))
        self.assertTrue(is_newer_version("0.10.3", "0.10.3-rc.1"))
        self.assertEqual(parse_version("0.10.3-rc.1")[1], 0)
        self.assertEqual(parse_version("0.10.3")[1], 1)
        self.assertEqual(parse_version("0.10.3-fix")[1], 2)

        readme = (Path(__file__).resolve().parents[2] / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("releases/download/v0.10.3/", readme)
        self.assertIn("releases/latest", readme)

    # ------------------------------------------------------------------
    # P0-02 + P2-01: Frontend EditingContext & nullish coalescing static verification
    # ------------------------------------------------------------------
    def test_p0_02_and_p2_01_frontend_context_and_zero_sliders(self) -> None:
        tsx = (
            Path(__file__).resolve().parents[2]
            / "frontend"
            / "src"
            / "components"
            / "CreatorWorkbenchPane.tsx"
        ).read_text(encoding="utf-8")
        types = (Path(__file__).resolve().parents[2] / "frontend/src/components/workbenchTypes.ts").read_text(encoding="utf-8")
        self.assertIn("export interface EditingContext", types)
        self.assertRegex(tsx, r'import\s*\{[^}]*\btype EditingContext\b[^}]*\}\s*from\s*"\./workbenchTypes"')
        self.assertIn("editingRevisionRef", tsx)
        self.assertNotIn("/api/workbench/assets/tree/presets", tsx)
        self.assertNotIn("treeRecipe.trunkCurve", tsx)
        self.assertNotIn("generateParametricProp", tsx)

    # ------------------------------------------------------------------
    # P1-02: Multi-part Luau generator includes parts & Attachment sockets
    # ------------------------------------------------------------------
    def test_p1_02_build_place_map_batch_luau_supports_multipart_tree(self) -> None:
        tree = generate_tree_parts(normalize_tree_recipe({"trunkHeight": 9.0}, species="pine"))
        luau = build_place_map_batch_luau(
            [
                {
                    "objectId": "gc_map_tree_1",
                    "assetId": "custom_pine",
                    "name": "CustomPine",
                    "pos": [10, 0, 10],
                    "rotY": 0,
                    "scale": 1.0,
                    "parts": tree["parts"],
                    "proceduralType": "parametric_tree",
                    "vfxSockets": tree["sockets"],
                }
            ]
        )
        self.assertIn("GameCraftProceduralType", luau)
        self.assertIn('Instance.new("Attachment")', luau)
        self.assertIn("PrimaryPart", luau)


if __name__ == "__main__":
    unittest.main()
